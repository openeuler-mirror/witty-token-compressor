# Copyright (c) KylinSoft Co., Ltd. 2026.All rights reserved.
# sweval is licensed under MIT LICENSE.
# See LICENSE file for more details.

# -*- coding: utf-8 -*-
"""agent 轮运行环境：轮准备 + 子进程 env 注入（E-plan §4.4/§4.5）。

数据来源：activate 写入会话元数据 tasks.json 每任务的 `env` 字段
（status=ok 时含 root/env_name/conda_root/pristine_tar 等）。

职责边界：
- prepare_arm_env：每轮（base轮/插件轮）开头（restore 之后、
  reset_counters 之前）执行
  重置（pristine tar 重解）→ editable 指针重指 → 导入烟测（多候选
  逐个实跑）。失败抛 EnvPrepError，由 run 层交互处置（4.7-(4)：回退
  纯代码/warn 带环境继续/跳过/中止），【禁止】本地静默回退；其中
  烟测未通过抛子类 EnvSmokeError（携带 rt_env，供 warn 档继续）。
- runtime_env：构造注入 agent 子进程的中性基础设施 env（PATH/CONDA_*/
  进程级 git safe.directory），两轮同注入，不破坏对照公平性。

重指策略（2026-11 远端实测后修正）：不重跑 `pip install -e .`——镜像
构建期 pip 走默认构建隔离，构建依赖（如 astropy 的 extension_helpers）
只存在于临时构建环境、用完即弃，site-packages 里没有，离线重装必败。
改为直接改写 site-packages 里的 editable 指针（__editable__*.pth /
finder MAPPING / *.egg-link / direct_url.json）把容器内路径换成宿主机
workdir：零构建依赖、纯离线、秒级完成。导入烟测失败时才降级尝试离线
`pip install -e .` 兜底。

构建产物 overlay（2026-11 二次实测修正）：镜像内 `pip install -e .`
的编译产物（.so/_version.py 等）是 git 未跟踪文件，bundle testbed 是
纯跟踪状态、restore 的 clean -fdx 也会清掉——activate 时一并从镜像
导出为 envs/<testbed_dir>.build-overlay.tar，轮准备与每次 restore 后
由 replay_build_overlay 重放到 workdir（见 dockerctl.export_testbed_overlay）。

零第三方依赖：全部走 subproc（argv 列表）与标准库文件操作（含 ast
解析 finder 的 MAPPING 常量）。
"""
import ast
import json
import os
import re
import shutil
import stat
import tempfile
from pathlib import Path
from typing import Any, Dict, List, Optional
from urllib.parse import unquote

from ..core import subproc
from ..taskset import envfix

# 重置：本地 tar 解 1~3GB（分钟级 IO）
_TAR_TIMEOUT_S = 1800
# 导入烟测：重包（torch 类）导入可达数十秒
_IMPORT_SMOKE_TIMEOUT_S = 180
# 弱烟测（无被测包线索时）：python -c 本体
_SMOKE_TIMEOUT_S = 60
# pip 兜底：纯本地构建安装（带构建依赖的项目大概率失败，属预期兜底）
_PIP_TIMEOUT_S = 600
# direct_url 探测排除的压缩包/ wheel 安装后缀（文件安装非目录安装）
_ARCHIVE_SUFFIXES = (".whl", ".tar.gz", ".zip", ".tar.bz2", ".tgz")


class EnvPrepError(RuntimeError):
    """轮环境准备失败（重置/重指/导入烟测/pip 兜底/pristine 缺失）。

    run 层捕获后交互处置（4.7-(4)：回退纯代码/警告继续/跳过/中止）；
    EnvPrepAbort 是中止决策的载体（on_env_fail 返回 "abort" 时由
    run 层抛出，不走本类）。
    """


class EnvSmokeError(EnvPrepError):
    """导入烟测未通过——环境本体可能仍可用（验收关卡失败 ≠ 环境失败）。

    烟测是 sweval 自设的关卡：环境被搬出镜像后要验证 editable 指针
    是否真的生效。它抓的是真故障（指针漏改/编译产物缺失/src 布局改写
    目标错），但也会假阳性（导入名推断失误、顶层名与发行名本就不同、
    任务根本不需要 import 顶层包）。

    因此本类携带已构造好的 rt_env：run 层 --env-fallback=warn 时可
    带着它继续跑（记 WARNING + run.json env_warned 留痕，该任务证据
    强度降级），其余处置档语义与 EnvPrepError 完全一致。
    """

    def __init__(self, message: str, rt_env: Dict[str, str]):
        EnvPrepError.__init__(self, message)
        self.rt_env = rt_env


def prepare_arm_env(env_meta: Optional[Dict[str, Any]],
                    workdir: Path, env_reset: str = "local",
                    logger: Optional[Any] = None) -> Dict[str, str]:
    """轮准备三步（E-plan §4.4）+ 构造 runtime env；失败抛 EnvPrepError。

    - env_meta：tasks.json 任务条目的 env 字段（status=ok）；
      None 或 status 非 ok 直接抛 EnvPrepError（run 层启动前决策漏网兜底）。
    - env_reset：local=pristine 重解（两轮起点一致）；off=直接复用
      （逃生阀，磁盘/时长紧张时两轮共用）。
    - workdir：宿主机 testbed 代码树（editable 指针重指的目标）。

    步骤：构建产物 overlay 重放（restore 清掉的 .so 等产物回 workdir）
    → 重置 → editable 指针重指 → 被测包导入烟测（多候选逐个实跑，
    editable 时校验导入位置必须落在 workdir；全部失败先离线 pip
    兜底再逐个复测）→ PATH 解析验证（裸 python 须命中 env，见
    _verify_path_resolution）。
    """
    if not isinstance(env_meta, dict) or env_meta.get("status") != "ok":
        status = (env_meta or {}).get("status") if isinstance(
            env_meta, dict) else "missing"
        reason = (env_meta or {}).get("reason", "env 元数据缺失") if isinstance(
            env_meta, dict) else "env 元数据缺失"
        raise EnvPrepError("环境元数据 status=%s：%s" % (status, reason))

    env_root = Path(str(env_meta["root"]))
    env_name = str(env_meta.get("env_name", "testbed"))
    conda_root = str(env_meta.get("conda_root") or "/opt/miniconda3")
    pristine_tar = env_meta.get("pristine_tar")

    if not env_root.is_dir():
        raise EnvPrepError("环境目录不存在：%s（可能被误删）" % env_root)

    # 构建 overlay 重放：bundle testbed 是纯 git 跟踪状态（产物不在），
    # 且步骤 1 的 restore（clean -fdx）会清掉上一次重放——每轮必做。
    # overlay_tar 缺失（旧会话元数据/导出降级）→ 跳过，由烟测兜底
    replay_build_overlay(env_meta, workdir, logger)

    if env_reset == "local":
        _reset_from_pristine(env_root, Path(str(pristine_tar))
                             if pristine_tar else None, conda_root, logger)

    py = _env_python(env_root, env_name)
    if not py.is_file():
        raise EnvPrepError("环境 python 缺失：%s" % py)

    # editable 指针重指：镜像内指针指向容器路径（如 /testbed），搬出即断；
    # 改写为宿主机 workdir（零构建依赖，见模块 docstring）
    try:
        rep = _repoint_editable(env_root, env_name, workdir, logger)
    except OSError as e:
        raise EnvPrepError("editable 指针重写失败：%s" % e)

    rt_env = runtime_env(env_root, env_name, workdir)
    packages = rep.get("packages") or []
    if packages:
        try:
            _import_smoke(py, packages, workdir,
                          bool(rep.get("editable")), logger)
        except EnvPrepError as e:
            # 烟测是 sweval 自设的验收关卡，不是环境本体：升级为
            # EnvSmokeError 并带上 rt_env，让 --env-fallback=warn 能
            # 带环境继续（其余处置档语义不变，见类 docstring）
            raise EnvSmokeError(str(e), rt_env)
    else:
        # 无被测包线索（非 editable、非本地目录安装）：退化为本体烟测，
        # site-packages 安装对路径搬迁不敏感
        res = subproc.run([str(py), "-c", "import sys; print(sys.executable)"],
                          timeout=_SMOKE_TIMEOUT_S, logger=logger)
        if res.rc != 0 or res.timed_out or not res.stdout.strip():
            raise EnvPrepError(
                "烟测失败 rc=%d timed_out=%s: %s"
                % (res.rc, res.timed_out, res.stderr[:300]))

    if logger is not None:
        logger.info("[env] 轮环境准备完成：%s（reset=%s python=%s）",
                    env_root, env_reset, py)
    _verify_path_resolution(rt_env, env_root, workdir, logger)
    return rt_env


def _verify_path_resolution(rt_env: Dict[str, str], env_root: Path,
                            workdir: Path, logger: Optional[Any]) -> None:
    """PATH 解析验证：裸 `python` 必须命中提取环境（否则抛 EnvPrepError）。

    导入烟测走的是 env python 绝对路径，证明不了 agent 侧的可用性——
    agent 的 shell 命令按 PATH 解析 `python`/`pytest`，PATH 前置失效
    （如 bin 目录缺 python、被 shell 配置重置）时 agent 会静默跑宿主机
    python，表现为「env 提取成功但任务质量无提升」。这里用与 agent
    完全相同的方式（cwd=workdir + 注入 env + 裸命令名）复核一次。
    """
    res = subproc.run(["python", "-c", "import sys; print(sys.executable)"],
                      cwd=str(workdir), env=rt_env,
                      timeout=_SMOKE_TIMEOUT_S, logger=logger)
    loc = _last_line(res.stdout)
    prefix = str(env_root)
    if res.rc != 0 or res.timed_out or not loc.startswith(prefix):
        raise EnvPrepError(
            "PATH 解析验证失败：注入 PATH 后裸 python 未命中提取环境"
            "（解析到=%s，期望前缀=%s，rc=%d timed_out=%s）%s"
            % (loc or "空", prefix, res.rc, res.timed_out,
               _clip(res.stderr)))
    if logger is not None:
        logger.info("[env] PATH 解析验证通过：裸 python → %s", loc)


def runtime_env(env_root: Path, env_name: str,
                workdir: Path) -> Dict[str, str]:
    """agent 子进程注入 env（E-plan §4.5，两轮一致的中性基础设施）。

    - PATH 前置 env bin：agent 的 python/pytest/pip 命中提取环境；
    - CONDA_*：conda activate testbed 类命令可用；
    - GIT_CONFIG_COUNT/KEY/VALUE：safe.directory 进程级传参，绝不写
      宿主机 ~/.gitconfig，进程退出即失效（零残留）。
    """
    env_bin = env_root / "envs" / env_name / "bin"
    base_bin = env_root / "bin"
    prefix = env_root / "envs" / env_name
    return {
        "PATH": "%s:%s:%s" % (env_bin, base_bin,
                              os.environ.get("PATH", "")),
        "CONDA_EXE": str(base_bin / "conda"),
        "CONDA_PREFIX": str(prefix),
        "CONDA_DEFAULT_ENV": env_name,
        "GIT_CONFIG_COUNT": "1",
        "GIT_CONFIG_KEY_0": "safe.directory",
        "GIT_CONFIG_VALUE_0": str(workdir),
    }


# ---------------------------------------------------------------- overlay 重放

def replay_build_overlay(env_meta: Dict[str, Any], workdir: Path,
                         logger: Optional[Any] = None) -> bool:
    """解 build overlay 到 workdir（git clean 后恢复编译产物）。

    调用时机：prepare_arm_env 开头（轮首，restore 之后）与 task_loop
    重试 restore 之后（产物会被 clean -fdx 清掉，须逐次重放）。
    末次收尾 restore 后【不】重放——eval 在容器内用镜像自己的产物，
    宿主机 workdir 只需已收集的 patch.diff。

    - overlay_tar 缺失（旧会话元数据/activate 导出降级）→ 跳过返回
      False（不报错，导入烟测兜底暴露后果）；
    - tar 存在但解压失败 → EnvPrepError（轮首走 §4.7-(4) 交互处置，
      重试路径由 task_loop 捕获转 WARNING）；
    - 空 tar（镜像 /testbed 本就无未跟踪文件）→ 解压无操作，正常返回。
    """
    overlay = env_meta.get("overlay_tar") if isinstance(env_meta, dict) else None
    if not overlay:
        return False
    tar_path = Path(str(overlay))
    if not tar_path.is_file():
        return False
    res = subproc.run(["tar", "-xf", str(tar_path), "-C", str(workdir)],
                      timeout=_TAR_TIMEOUT_S, logger=logger)
    if res.rc != 0 or res.timed_out:
        raise EnvPrepError(
            "构建产物 overlay 解压失败 rc=%d timed_out=%s: %s"
            % (res.rc, res.timed_out, (res.stderr or "")[:300]))
    if logger is not None:
        logger.info("[env] 构建产物 overlay 已重放：%s", tar_path)
    return True


# ---------------------------------------------------------------- 重指实现

def _repoint_editable(env_root: Path, env_name: str, workdir: Path,
                      logger: Optional[Any]) -> Dict[str, Any]:
    """改写 site-packages 中 editable 指针：容器内路径 → workdir。

    覆盖 pip/setuptools 各代 editable 形态：
    - `__editable__*.pth` 纯路径行（静态/compat 模式）；
    - `__editable___*_finder.py` 的 MAPPING（PEP 660 finder 模式）；
    - `*.egg-link` 首行（setuptools develop 老安装）+ easy-install.pth；
    - `*.dist-info/direct_url.json` 的 file:// url（顺带保持 pip 元数据
      一致，非导入必需）。

    改写目标按 old_root 在容器内的语义层级选取（target）：
    - 平铺布局：pth/egg-link 行即仓库根，target = work；
    - src 布局静态 pth：行是 src 目录（被测包直接父目录），target =
      work/src——若一律替换为 work 会丢 src 层，import 必
      ModuleNotFoundError，每轮都要走一次 pip 兜底（20261112
      pytest-dev__pytest-6116 两轮实测：old_root=/testbed/src，包在
      work/src/ 下）；
    - finder 模式：old_root 本就是仓库根（MAPPING 值剥包路径得来），
      target = work，不受影响。

    返回 {"old_root", "editable", "package", "packages", "rewrote"}；
    packages 是按可信度排序的导入名候选（烟测逐个实跑），package
    为首选候选（供 src 布局判定与日志）。未发现任何 editable/本地
    目录安装痕迹时 editable=False、package=None、packages=[]（调用方
    退化为弱烟测）。
    """
    sp = _site_packages(env_root, env_name)
    if sp is None:
        return {"editable": False, "package": None, "packages": [],
                "rewrote": []}
    info = _scan_editable(sp, workdir)
    if info is None:
        if logger is not None:
            logger.info("[env] 未发现 editable/本地目录安装，跳过重指：%s",
                        sp)
        return {"editable": False, "package": None, "packages": [],
                "rewrote": []}

    old_root = str(info["old_root"])
    work = str(workdir)
    packages = _pkg_candidates(sp, workdir, info.get("dist"),
                               info.get("package"))
    result = {"old_root": old_root, "editable": bool(info.get("editable")),
              "package": packages[0] if packages else None,
              "packages": packages, "rewrote": []}
    if old_root == work:
        # 路径本就一致（理论上不会发生），无需改写
        return result

    # src 布局判定：old_root 以 /src 结尾且被测包不在 work 平铺目录下
    # 而在 work/src 下——此时改写目标应为 work/src（保留 src 层）。
    target = work
    if old_root.rstrip("/").endswith("/src"):
        rels = [c.replace(".", "/") for c in packages]
        if (not any((workdir / r).is_dir() for r in rels)
                and any((workdir / "src" / r).is_dir() for r in rels)):
            target = work + "/src"

    rewrote = []  # type: List[str]
    pth_targets = sorted(sp.glob("__editable__*.pth"))
    easy = sp / "easy-install.pth"
    if easy.is_file():
        pth_targets.append(easy)
    for pth in pth_targets:
        if _rewrite_pth_lines(pth, old_root, target):
            rewrote.append(pth.name)
    for finder in sorted(sp.glob("__editable___*_finder.py")):
        if _rewrite_finder(finder, old_root, target):
            rewrote.append(finder.name)
    for egg in sorted(sp.glob("*.egg-link")):
        if _rewrite_egg_link(egg, old_root, target):
            rewrote.append(egg.name)
    for dj in sorted(sp.glob("*.dist-info/direct_url.json")):
        if _rewrite_direct_url(dj, old_root, target):
            rewrote.append(str(dj.relative_to(sp)))
    result["rewrote"] = rewrote
    if logger is not None:
        logger.info("[env] editable 指针已重指：%s → %s（改写 %d 个文件，"
                    "被测包候选 %s）", old_root, target, len(rewrote),
                    "、".join(packages) or "无")
    return result


def _site_packages(env_root: Path, env_name: str) -> Optional[Path]:
    """定位 <root>/envs/<name>/lib/python*/site-packages。"""
    lib = env_root / "envs" / env_name / "lib"
    if not lib.is_dir():
        return None
    for sp in sorted(lib.glob("python*/site-packages")):
        if sp.is_dir():
            return sp
    return None


def _scan_editable(sp: Path, workdir: Path) -> Optional[Dict[str, Any]]:
    """识别被测包的容器内 repo 根路径（old_root）与导入名。

    探测优先级（任一命中即返回）：
    ① finder MAPPING：导入名最可信，根路径由「值 = 根 + 导入路径」且
       workdir 下对应目录存在推得（src 布局同样覆盖）；
    ② `__editable__*.pth` 纯路径行；
    ③ `*.egg-link` 首行（develop 安装）；
    ④ `*.dist-info/direct_url.json` 的 file:// url（本地目录安装必写，
       editable 与否都写；wheel/压缩包文件安装同样写 file:// url，按
       后缀排除；多条命中时 editable 条目优先）。非 editable 时
       site-packages 拷贝自给自足，仅重写 url 保持元数据一致。

    ②③④ 拿到的是 PyPI 发行名，须过 _import_name 纠正为导入名
    （Django→django），否则烟测必失败。返回值同时带 dist（原始发行名，
    ① finder 路径为 None），供 _pkg_candidates 扩展候选。
    """
    finder_pkg = None
    for f in sorted(sp.glob("__editable___*_finder.py")):
        mapping = _finder_mapping(f)
        if not mapping:
            continue
        # 顶层导入名：取最浅最短键（字母序会取错 {"pkg","helpers"} → helpers）
        finder_pkg = min(mapping,
                         key=lambda k: (k.count("."), len(k))).split(".")[0]
        root = _root_from_mapping(mapping, workdir)
        if root:
            return {"old_root": root, "editable": True,
                    "package": finder_pkg, "dist": None}
        break
    for pth in sorted(sp.glob("__editable__*.pth")):
        for line in _read_lines(pth):
            if line.startswith("/") and " " not in line:
                dist = _pkg_from_pth_name(pth.stem)
                return {"old_root": line, "editable": True, "dist": dist,
                        "package": finder_pkg
                        or _import_name(sp, dist, workdir)}
    for egg in sorted(sp.glob("*.egg-link")):
        lines = _read_lines(egg)
        if lines and lines[0].startswith("/") and " " not in lines[0]:
            # egg-link 文件名是 project_name 本身（不含版本、保留连字符），
            # 一律 split("-")[0] 会把 scikit-learn 砍成 scikit；只剥
            # 「以数字开头的尾段」才安全（20261117 scikit-learn 实测）。
            dist = _strip_version_suffix(
                egg.name[:-len(".egg-link")]).replace("-", "_")
            return {"old_root": lines[0], "editable": True, "dist": dist,
                    "package": finder_pkg or _import_name(sp, dist, workdir)}
    # ④ direct_url：目录安装（editable 优先，非 editable 兜底元数据改写）
    candidates = []  # type: List[Dict[str, Any]]
    for dj in sorted(sp.glob("*.dist-info/direct_url.json")):
        data = _load_json(dj)
        if not isinstance(data, dict):
            continue
        url = str(data.get("url") or "")
        if not url.startswith("file:///"):
            continue
        root = unquote(url[len("file://"):])
        if (not root.startswith("/") or root.lower().endswith(
                _ARCHIVE_SUFFIXES)):
            continue
        editable = bool((data.get("dir_info") or {}).get("editable"))
        # dist-info 目录名按 wheel 规范已把连字符归一化为下划线，
        # split("-")[0] 剥版本段在此是安全的
        dist = (dj.parent.name[:-len(".dist-info")].split("-")[0]
                .replace("-", "_"))
        candidates.append({"old_root": root, "editable": editable,
                           "dist": dist,
                           "package": finder_pkg
                           or _import_name(sp, dist, workdir)})
    for cand in candidates:
        if cand["editable"]:
            return cand
    if candidates:
        return candidates[0]
    return None


def _pkg_from_pth_name(stem: str) -> Optional[str]:
    """`__editable__.astropy-5.2.dev0-py3.9` → astropy（兼容模式包名）。"""
    name = stem
    if name.startswith("__editable__."):
        name = name[len("__editable__."):]
    elif name.startswith("__editable__"):
        name = name[len("__editable__"):]
    name = name.split("-")[0]
    return name.replace("-", "_") or None


# 发行名归一化（PEP 503）：Django / django / Django-3.1 可比
_DIST_NORMALIZE_RE = re.compile(r"[-_.]+")
# 版本尾段：仅剥「以数字开头的最后一个连字符段」，不误伤带连字符的
# 发行名（scikit-learn → scikit-learn；astropy-5.2.dev0 → astropy；
# scikit-learn-0.20.dev0 → scikit-learn）
_VERSION_SUFFIX_RE = re.compile(r"-\d[^-]*$")

# repo 内的构建元数据位置：setuptools develop 安装（egg-link）把
# top_level.txt 写在 repo 而非 site-packages，是导入名的权威声明
_REPO_META_GLOBS = ("*.egg-info", "*.dist-info",
                    "src/*.egg-info", "src/*.dist-info")


def _strip_version_suffix(name: str) -> str:
    """剥掉发行名尾部的版本段（无以数字开头的尾段时原样返回）。"""
    return _VERSION_SUFFIX_RE.sub("", name) or name


def _pkg_candidates(sp: Optional[Path], workdir: Path,
                    dist: Optional[str],
                    resolved: Optional[str]) -> List[str]:
    """被测包导入名候选（按可信度降序，保序去重）。

    单一推断值不可靠：发行名与顶层导入名本就常不一致（scikit-learn →
    sklearn、Pillow → PIL），且不同安装形态给出发行名的口径不同。
    因此把各条线索全部展开成候选，交由烟测逐个实跑（20261117
    scikit-learn__scikit-learn-10297 远端实测：egg-link 名被 split("-")
    砍成 scikit，环境实际健康却判死）。

    候选来源顺序：
    1. resolved：_import_name 的纠正结果（或 finder MAPPING 键）；
    2. site-packages 内同发行名元数据的 top_level.txt；
    3. repo 内同发行名 egg-info/dist-info 的 top_level.txt（develop 安装）；
    4. 发行名的常见导入名变体；
    5. repo 内任意元数据的 top_level.txt（无发行名线索时的兜底）。
    """
    out = []  # type: List[str]
    groups = [[resolved] if resolved else []]
    if dist:
        if sp is not None:
            groups.append(_top_level_names(sp, dist))
        groups.append(_repo_top_level_names(workdir, dist))
        groups.append(_name_variants(dist))
    groups.append(_repo_top_level_names(workdir, None))
    for group in groups:
        for cand in group:
            if cand and cand not in out:
                out.append(cand)
    return out


def _repo_top_level_names(workdir: Path,
                          dist: Optional[str]) -> List[str]:
    """读 repo 内构建元数据的 top_level.txt。

    dist 为空时不筛选（收全部），仅作最末位兜底候选。
    """
    want = _normalize_dist(dist) if dist else None
    metas = []  # type: List[Path]
    for pattern in _REPO_META_GLOBS:
        metas.extend(sorted(workdir.glob(pattern)))
    out = []  # type: List[str]
    for meta in metas:
        if not meta.is_dir():
            continue
        base = _meta_base(meta.name)
        if want is not None and want not in (
                _normalize_dist(base), _normalize_dist(base.split("-")[0])):
            continue
        for name in _read_top_level(meta):
            if name not in out:
                out.append(name)
    return out


def _meta_base(meta_name: str) -> str:
    for suffix in (".egg-info", ".dist-info"):
        if meta_name.endswith(suffix):
            return meta_name[:-len(suffix)]
    return meta_name


def _read_top_level(meta: Path) -> List[str]:
    """读元数据目录的 top_level.txt（缺失/为空则空列表）。"""
    out = []  # type: List[str]
    for line in _read_lines(meta / "top_level.txt"):
        name = line.strip()
        if name and not name.startswith("#") and name not in out:
            out.append(name)
    return out


def _import_name(sp: Path, dist: Optional[str],
                 workdir: Path) -> Optional[str]:
    """发行名 → 导入名（Django→django）。

    ②③④ 号探测源（pth 文件名 / egg-link 文件名 / dist-info 目录名）
    给出的都是 PyPI 发行名；发行名与导入名不一致时，烟测
    `import_module(发行名)` 必 ModuleNotFoundError，与 env 本体无关
    （20261110 django__django-12708 远端实测：dist=Django / import=django）。
    ① 号 finder MAPPING 键本就是导入名，不经此函数。

    两级纠正，都以 workdir 目录存在性背书（平铺与 src 布局均覆盖）：
    - top_level.txt：同发行名的 *.egg-info / *.dist-info 里 setuptools
      声明的顶层导入名，最权威（多名时取有背书者）；
    - 发行名变体：原样 / 小写 / 连字符转下划线。
    两级都不中时回退 top_level 首名，再回退发行名原值（交由导入烟测
    与 pip 兜底暴露，不静默猜测）。本函数只产出首选候选，完整候选列表
    见 _pkg_candidates（烟测逐个实跑，推断失误不致命）。
    """
    if not dist:
        return dist
    names = _top_level_names(sp, dist)
    for cand in names + _name_variants(dist):
        if _backed_by_workdir(cand, workdir):
            return cand
    return names[0] if names else dist


def _top_level_names(sp: Path, dist: str) -> List[str]:
    """读同发行名元数据目录的 top_level.txt（无则空列表）。"""
    want = _normalize_dist(dist)
    metas = sorted(sp.glob("*.egg-info")) + sorted(sp.glob("*.dist-info"))
    for meta in metas:
        if not meta.is_dir():
            continue  # 老式 egg-info 可能是单文件
        base = _meta_base(meta.name)
        if want not in (_normalize_dist(base),
                        _normalize_dist(base.split("-")[0])):
            continue
        out = _read_top_level(meta)
        if out:
            return out
    return []


def _name_variants(dist: str) -> List[str]:
    """发行名的常见导入名变体（保序去重）。"""
    out = []
    for cand in (dist, dist.lower(), dist.replace("-", "_"),
                 dist.lower().replace("-", "_")):
        if cand and cand not in out:
            out.append(cand)
    return out


def _backed_by_workdir(name: str, workdir: Path) -> bool:
    """workdir（或 workdir/src）下存在该导入名对应目录 → 背书成立。"""
    rel = name.replace(".", "/")
    return ((workdir / rel).is_dir()
            or (workdir / "src" / rel).is_dir())


def _normalize_dist(name: str) -> str:
    return _DIST_NORMALIZE_RE.sub("-", name).lower()


def _finder_mapping(path: Path) -> Dict[str, str]:
    """解析 finder 模块的 MAPPING = {导入名: 容器内绝对路径}（ast）。"""
    try:
        tree = ast.parse(path.read_text(encoding="utf-8"))
    except (OSError, SyntaxError, UnicodeDecodeError, ValueError):
        return {}
    for node in ast.walk(tree):
        if (isinstance(node, ast.Assign)
                and any(isinstance(t, ast.Name) and t.id == "MAPPING"
                        for t in node.targets)
                and isinstance(node.value, ast.Dict)):
            mapping = {}
            for k, v in zip(node.value.keys, node.value.values):
                if (isinstance(k, ast.Constant) and isinstance(k.value, str)
                        and isinstance(v, ast.Constant)
                        and isinstance(v.value, str)):
                    mapping[k.value] = v.value
            return mapping
    return {}


def _root_from_mapping(mapping: Dict[str, str],
                       workdir: Path) -> Optional[str]:
    """从 MAPPING 推 repo 根：候选须「workdir 下对应目录存在」背书。

    平铺布局：值 == 根/导入路径；src 布局：值 == 根/src/导入路径。
    多条目投票取多数；全部无法背书时退 commonprefix（宁深勿漏，
    错了也会被导入烟测抓住并走 pip 兜底）。
    """
    counts = {}  # type: Dict[str, int]
    for key, val in sorted(mapping.items()):
        if not isinstance(val, str) or not val.startswith("/"):
            continue
        rel = key.replace(".", "/")
        for rel_cand in (rel, "src/" + rel):
            if (val.endswith("/" + rel_cand)
                    and (workdir / rel_cand).is_dir()):
                base = val[:len(val) - len(rel_cand) - 1]
                counts[base] = counts.get(base, 0) + 1
                break
    if counts:
        return sorted(counts.items(),
                      key=lambda kv: (-kv[1], len(kv[0])))[0][0]
    vals = [v for v in mapping.values()
            if isinstance(v, str) and v.startswith("/")]
    if not vals:
        return None
    return os.path.commonprefix(vals).rstrip("/") or None


def _rewrite_pth_lines(path: Path, old_root: str, work: str) -> bool:
    """pth 按行改写（整行等于/前缀匹配 old_root），防子串误伤。"""
    try:
        text = path.read_text(encoding="utf-8", errors="surrogateescape")
    except OSError:
        return False
    out = []
    changed = False
    for line in text.splitlines(True):
        body = line.rstrip("\r\n")
        tail = line[len(body):]
        if body == old_root:
            out.append(work + tail)
            changed = True
        elif body.startswith(old_root + "/"):
            out.append(work + body[len(old_root):] + tail)
            changed = True
        else:
            out.append(line)
    if changed:
        _atomic_write_bytes(path, "".join(out).encode("utf-8"))
    return changed


def _rewrite_finder(path: Path, old_root: str, work: str) -> bool:
    """finder 改写：ast 提取命中 old_root 的字符串常量，整串精确替换。

    长串先替换（排序降序），避免 '/testbed/a' 先换掉 '/testbed/a/b'
    的前缀造成嵌套错位。
    """
    try:
        src = path.read_bytes()
        tree = ast.parse(src.decode("utf-8"))
    except (OSError, SyntaxError, UnicodeDecodeError, ValueError):
        return False
    consts = set()
    for node in ast.walk(tree):
        if (isinstance(node, ast.Constant) and isinstance(node.value, str)
                and (node.value == old_root
                     or node.value.startswith(old_root + "/"))):
            consts.add(node.value)
    if not consts:
        return False
    data = src
    for old in sorted(consts, key=len, reverse=True):
        new = work + old[len(old_root):]
        data = data.replace(old.encode("utf-8"), new.encode("utf-8"))
    _atomic_write_bytes(path, data)
    return True


def _rewrite_egg_link(path: Path, old_root: str, work: str) -> bool:
    """egg-link 仅改首行（repo 根）；第二行 site-packages 路径不动。"""
    try:
        text = path.read_text(encoding="utf-8", errors="surrogateescape")
    except OSError:
        return False
    lines = text.splitlines(True)
    if not lines:
        return False
    body = lines[0].rstrip("\r\n")
    if body != old_root and not body.startswith(old_root + "/"):
        return False
    lines[0] = work + body[len(old_root):] + lines[0][len(body):]
    _atomic_write_bytes(path, "".join(lines).encode("utf-8"))
    return True


def _rewrite_direct_url(path: Path, old_root: str, work: str) -> bool:
    data = _load_json(path)
    if not isinstance(data, dict):
        return False
    url = str(data.get("url") or "")
    prefix = "file://" + old_root
    if not url.startswith(prefix):
        return False
    data["url"] = "file://" + work + url[len(prefix):]
    payload = (json.dumps(data, ensure_ascii=False, indent=2) + "\n")
    _atomic_write_bytes(path, payload.encode("utf-8"))
    return True


# ---------------------------------------------------------------- 烟测/兜底

def _import_smoke(py: Path, packages: List[str], workdir: Path, strict: bool,
                  logger: Optional[Any]) -> None:
    """被测包导入烟测：多候选逐个实跑，首个通过者胜出。

    packages 为 _pkg_candidates 产出的导入名候选（发行名与顶层导入名
    常不一致，单值推断不可靠）。全部失败先离线 pip 兜底，再逐个复测；
    仍全败抛 EnvPrepError（错误文本列出候选与末次失败详情）。

    strict（editable 重指后）：导入位置必须落在 workdir 下，证明指针
    生效；非 strict（site-packages 本地安装）：仅要求导入成功。
    """
    prefix = str(workdir) if strict else None

    pkg, loc, last = _try_imports(py, packages, prefix, logger)
    if pkg:
        if logger is not None:
            logger.info("[env] 被测包导入烟测通过：%s → %s", pkg, loc)
        return
    if logger is not None:
        logger.warning("[env] 被测包导入烟测候选全失败（候选 %s；末次 %s），"
                       "尝试离线 pip 兜底", "、".join(packages), last)

    _pip_fallback(py, workdir, logger)
    pkg, loc, last = _try_imports(py, packages, prefix, logger)
    if pkg:
        if logger is not None:
            logger.info("[env] pip 兜底后导入烟测通过：%s → %s", pkg, loc)
        return
    raise EnvPrepError(
        "被测包导入失败（pip 兜底后仍失败）：候选 %s（期望前缀=%s）；"
        "末次：%s" % ("、".join(packages), prefix, last))


def _try_imports(py: Path, packages: List[str], prefix: Optional[str],
                 logger: Optional[Any]):
    """逐个候选实跑导入；返回 (命中名, 导入位置, 末次失败描述)。

    未命中时命中名为 None、导入位置为空串。
    """
    last = ""
    for pkg in packages:
        code = ("import importlib; m = importlib.import_module(%r); "
                "print(m.__file__ or '')" % pkg)
        res = _run_import(py, code, logger)
        loc = _last_line(res.stdout)
        if _import_ok(res, loc, prefix):
            return pkg, loc, last
        last = ("import %s rc=%d timed_out=%s%s（导入位置=%s）"
                % (pkg, res.rc, res.timed_out, _clip(res.stderr), loc))
    return None, "", last


def _run_import(py: Path, code: str,
                logger: Optional[Any]) -> Any:
    return subproc.run([str(py), "-c", code],
                       timeout=_IMPORT_SMOKE_TIMEOUT_S, logger=logger)


def _import_ok(res: Any, loc: str, prefix: Optional[str]) -> bool:
    if res.rc != 0 or res.timed_out or not loc:
        return False
    if prefix is not None and not loc.startswith(prefix):
        return False
    return True


def _pip_fallback(py: Path, workdir: Path, logger: Optional[Any]) -> None:
    """离线 pip install -e . 兜底（eval_script 同款命令）。

    镜像构建期走构建隔离的项目（构建依赖不在 site-packages）会失败，
    这正是主路径改为指针改写的原因；此兜底只为覆盖「代码树缺编译
    产物、恰好无构建依赖」的小众情形。
    """
    res = subproc.run(
        [str(py), "-m", "pip", "install", "-e", ".",
         "--no-deps", "--no-build-isolation", "--no-index"],
        cwd=str(workdir), timeout=_PIP_TIMEOUT_S, logger=logger)
    if res.rc != 0 or res.timed_out:
        raise EnvPrepError(
            "离线 pip install -e . 失败 rc=%d timed_out=%s%s"
            % (res.rc, res.timed_out, _clip(res.stderr)))


# ---------------------------------------------------------------- 小工具

def _env_python(env_root: Path, env_name: str) -> Path:
    """环境 python 路径（<root>/envs/<name>/bin/python）。"""
    return env_root / "envs" / env_name / "bin" / "python"


def _last_line(text: str) -> str:
    s = (text or "").strip()
    if not s:
        return ""
    return s.splitlines()[-1].strip()


def _clip(text: str, limit: int = 300) -> str:
    s = (text or "").strip()
    if not s:
        return ""
    return "\n" + (s[-limit:] if len(s) > limit else s)


def _read_lines(path: Path) -> List[str]:
    try:
        text = path.read_text(encoding="utf-8", errors="surrogateescape")
    except OSError:
        return []
    return [ln.rstrip("\r\n") for ln in text.splitlines()]


def _load_json(path: Path) -> Any:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def _atomic_write_bytes(path: Path, data: bytes) -> None:
    """同目录 mkstemp + os.replace 原子写，保留原 mode。"""
    mode = stat.S_IMODE(os.stat(str(path)).st_mode)
    fd, tmp = tempfile.mkstemp(dir=str(path.parent),
                               prefix=path.name + ".", suffix=".tmp")
    try:
        with os.fdopen(fd, "wb") as fh:
            fh.write(data)
        os.chmod(tmp, mode)
        os.replace(tmp, str(path))
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


# ---------------------------------------------------------------- 重置

def _reset_from_pristine(env_root: Path, pristine_tar: Optional[Path],
                         conda_root: str,
                         logger: Optional[Any]) -> None:
    """重置：rm -rf 环境树 + pristine.tar 重解 + shebang 再修正。

    pristine 缺失 → EnvPrepError（4.7：属轮准备失败，走中途交互）。
    """
    if pristine_tar is None or not pristine_tar.is_file():
        raise EnvPrepError(
            "pristine.tar 缺失：%s（无法重置环境）" % pristine_tar)
    task_env_dir = env_root.parent
    try:
        shutil.rmtree(str(env_root))
    except OSError as e:
        raise EnvPrepError("重置删除 %s 失败：%s" % (env_root, e))
    res = subproc.run(["tar", "-xf", str(pristine_tar), "-C", str(task_env_dir)],
                      timeout=_TAR_TIMEOUT_S, logger=logger)
    if res.rc != 0 or res.timed_out:
        raise EnvPrepError(
            "pristine 重解失败 rc=%d timed_out=%s: %s"
            % (res.rc, res.timed_out, res.stderr[:300]))
    if not env_root.is_dir():
        raise EnvPrepError("pristine 重解后缺目录：%s" % env_root)
    fixed, fix_failures = envfix.fix_shebangs(env_root, conda_root)
    if fix_failures:
        raise EnvPrepError(
            "重置后 shebang 修正失败 %d 个文件：%s"
            % (len(fix_failures), "；".join(fix_failures[:5])))
    if logger is not None:
        logger.info("[env] 环境已从 pristine 重置：%s（shebang 修正 %d 个）",
                    env_root, fixed)
