# Copyright (c) KylinSoft Co., Ltd. 2026.All rights reserved.
# sweval is licensed under MIT LICENSE.
# See LICENSE file for more details.

# -*- coding: utf-8 -*-
"""TaskContainer：任务容器生命周期与 exec 通道（容器执行后端，T2）。

设计依据：docs/rebuild/容器执行后端改造设计稿.md §2.1
实证依据：docs/rebuild/容器内执行远端PoC清单.md

一任务一轮一容器：docker run -d 常驻（sleep infinity）+ docker exec
跑 agent 命令。等路径挂载铁律（D3）：-v <宿主路径>:<同路径>，容器内
路径与宿主一致——压缩组件隔离键、组件 sqlite 落点（arm_dir 挂载）、
指纹宿主探测全部零改动，宿主与容器读写同一批文件。

职责边界（高内聚）：本模块 owns docker run/exec/rm 的 argv 拼装（全部
经 core.subproc.run，argv 列表禁 shell）、容器名规范与清洗、挂载聚合
去重、容器内 conda 探测（→ inject_env 缓存）、bare venv 预建（注入表
改写 + pip 本体离线对齐 base 同款）、exec 时 env 合成、宿主网络环境
同步（--network=host 配套三件套：resolv.conf/pip.conf 基础挂载 + 网
络环境变量白名单透传——容器与宿主同 netns 但 DNS/pip 源/代理配置是
文件系统与环境变量层，不同步则容器内 pip 装依赖不可达）；不
owns 挂载清单内容（三方声明：opencode 5 项 / token-compressor 4 项 /
编排层 arm_dir——「谁依赖谁声明」）、生命周期节奏（task_loop/warmup 决定何
时建/收，谁建谁收 try-finally）、agent 语义（argv、patch 排除集、事
件解析——适配器 owns）、产物落盘路径（exec stdout 由 docker 转发回
宿主进程直接写 arm_dir 文件）。

docker 知识只出现在 agent/ 包（D2）：编排层经 adapter.attach 绑定后
由适配器走 exec，自身不拼 docker argv。
"""
import os
import re
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Sequence, Tuple

from ..core import subproc

# 挂载声明单元：(宿主绝对路径, rw)。等路径挂载下宿主路径即容器内路径。
MountSpec = Tuple[Path, bool]

# docker 容器名合法字符集（[a-zA-Z0-9][a-zA-Z0-9_.-]*）。instance_id
# 常见形如 "org__repo-14995" 本身合法，但防数据集出现 / 等异常字符，
# 非法字符统一清洗为下划线（名字仅日志/清理用，可读即可）。
_NAME_UNSAFE = re.compile(r"[^a-zA-Z0-9_.-]")

# SWE-bench 官方镜像 conda 布局两候选 root（探测顺序=优先级）
_CONDA_ROOTS = ("/opt/miniconda3", "/opt/conda")

# 探活/探测类小命令统一超时：属启动路径，卡死即环境故障（走决策链）
_PROBE_TIMEOUT_S = 60.0

# 容器删除超时：rm -f 发 SIGKILL 后镜像层清理可达数十秒
_TEARDOWN_TIMEOUT_S = 120.0

# bare 模式 venv 预建超时：python3 -m venv 本体秒级，但含 pip ensurepip
# 与镜像文件系统冷读，留足余量；超时即环境故障（走决策链）
_VENV_TIMEOUT_S = 120.0

# 宿主网络环境同步（exec 环境变量白名单）：--network=host 共享 netns
# 但环境变量不随网络栈走——宿主 shell 的 pip 源（PIP_* 形态）与代理
# 变量若不透传，容器内 pip 落回默认 pypi.org，内网机即网络不可达
# （等价现状宿主模式子进程继承 shell 环境的网络语义，D10 配套）。
# 白名单收口：只透网络语义键，宿主 PATH/HOME 等仍按后端规则合成。
_NET_ENV_KEYS = (
    "PIP_INDEX_URL", "PIP_EXTRA_INDEX_URL", "PIP_TRUSTED_HOSTS",
    "PIP_CONFIG_FILE", "PIP_PROXY", "PIP_NO_PROXY",
    "http_proxy", "https_proxy", "no_proxy", "all_proxy",
    "HTTP_PROXY", "HTTPS_PROXY", "NO_PROXY", "ALL_PROXY",
)


def _net_mounts() -> List[MountSpec]:
    """宿主网络环境同步的基础挂载（--network=host 配套，后端职责，
    非组件声明——不进三方声明链）：

    - /etc/resolv.conf（ro）：host 网络共享 netns 但 resolv.conf 是
      文件系统层——docker host 模式不自动同步（容器用镜像自带内容，
      构建环境的 DNS 与宿主可能不同），显式挂载保证 DNS 解析行为与
      宿主一致。host 网络下其中 nameserver（含 127.0.0.53 stub）均
      与宿主同栈可达。
    - /etc/pip.conf（ro）：全局 pip 源配置，D10 home 两候选位之外的
      第三位，三候选位齐全容器内 pip 源选择才与宿主一致。

    存在性过滤（「谁声明谁过滤」同样适用于后端自身声明）：docker -v
    对不存在的宿主路径会自动建空目录造成假挂载。
    """
    out: List[MountSpec] = []
    for path in ("/etc/resolv.conf", "/etc/pip.conf"):
        if Path(path).is_file():
            out.append((Path(path), False))
    return out


class ContainerError(Exception):
    """容器启动/探活失败。调用方（task_loop）按轮内 on_env_fail 决策
    链处置；reason 值如实反映故障源（「容器启动失败」「探活失败」等，
    D9），不静默吞错。"""


def _env_flags(env: Dict[str, str]) -> List[str]:
    """docker exec 的 -e 注入段（键排序稳定，日志可复现）。"""
    out: List[str] = []
    for key in sorted(env):
        out += ["-e", "%s=%s" % (key, env[key])]
    return out


def container_name(run_id: str, arm: str, instance_id: str,
                   round_no: Optional[int] = None) -> str:
    """容器名规范（设计稿 §2.1）：sweval-<run>-<arm>-<iid>[-r<N>]，
    多轮布局加轮号后缀（轮级唯一），旧平铺轮 round 省略。各段做
    docker 命名字符清洗。"""
    parts = ["sweval", run_id, arm, instance_id]
    if round_no is not None:
        parts.append("r%d" % round_no)
    return "-".join(_NAME_UNSAFE.sub("_", str(p)) for p in parts)


def warmup_container_name(run_id: str) -> str:
    """warmup 临时容器名（设计稿 §2.5）：sweval-warmup-<run>。跑完
    即删（谁建谁收），不复用不进任务链。"""
    return "sweval-warmup-" + _NAME_UNSAFE.sub("_", str(run_id))


def aggregate_mounts(mounts: Iterable[MountSpec]) -> List[MountSpec]:
    """挂载声明聚合去重（D3）。

    收三方声明（agent.container_mounts / 组件 container_mounts_all /
    编排层 arm_dir）拼成的扁平列表。同宿主路径冲突时 rw 优先：声明 rw
    的一方必须能写（ro 胜出即破坏其功能），声明 ro 的一方在 rw 挂载下
    仍可读——现实三方声明无路径冲突，此规则只兜底。

    存在性过滤由各声明方负责（「谁依赖谁声明」）：docker -v 对不存在
    的宿主路径会自动建空目录造成假挂载，后端不重复查存在性。
    """
    out: Dict[str, MountSpec] = {}
    for host, rw in mounts:
        key = str(host)
        prev = out.get(key)
        if prev is None or (rw and not prev[1]):
            out[key] = (Path(key), bool(rw))
    return list(out.values())


class TaskContainer:
    """一任务一轮一容器的生命周期句柄。

    D11（容器持有模式）：编排层建容器 + adapter.attach(container) 绑
    定，谁建谁收（try-finally）；适配器 owns 执行方式（attach 后
    start_run/collect_diff 走 exec）。构造只存参数不碰 docker。
    """

    # D4：容器内 testbed 路径（SWE-bench 官方镜像约定），后端 owns、
    # 适配器消费 container.task_dir
    task_dir = "/testbed"

    def __init__(self, image: str, name: str,
                 mounts: Iterable[MountSpec],
                 logger: Any = None) -> None:
        self.image = str(image)
        self.name = str(name)
        self.mounts = list(mounts)
        self._logger = logger
        self._inject_env: Dict[str, str] = {}

    # ---- 属性 ----------------------------------------------------------

    @property
    def inject_env(self) -> Dict[str, str]:
        """start() 探测产物（D6）：conda testbed 命中时为 PATH（testbed
        bin 优先）/CONDA_PREFIX/CONDA_DEFAULT_ENV/CONDA_EXE；裸 python
        容器为空表（容器默认 PATH 直接用）。bare 模式经
        prepare_bare_venv() 改写为 VIRTUAL_ENV/PATH（venv bin 优先）。
        exec 时与调用方 env 合并、后端键覆盖——等价现状 env_ctx 最高
        优先级。"""
        return dict(self._inject_env)

    # ---- 生命周期 ------------------------------------------------------

    def start(self) -> None:
        """起容器：docker run -d 常驻 → 探活 → conda 探测。

        惯用法（PoC 实证）：--network=host（agent 与宿主同网络栈，LLM
        API / 内网源直通）、--user uid:gid（挂载的宿主文件属主即容器
        内有效身份）、--entrypoint /bin/sh -c "sleep infinity"（覆盖
        镜像入口常驻）。此处 sh -c 是起容器的固定形态，非 agent 执行
        链路，无 dash 复合命令纪律问题。

        任一步失败抛 ContainerError；失败路径同步 teardown 防残容器
        （幂等无害，含名字冲突等 run 即失败场景）。
        """
        argv: List[str] = ["docker", "run", "-d",
                           "--name", self.name,
                           "--network=host",
                           "--user", "%d:%d" % (os.getuid(), os.getgid())]
        # 组件/编排三方声明 + 后端基础挂载（网络同步），聚合去重
        # （同路径 rw 优先，基础挂载恒 ro 不会覆盖组件 rw 声明）
        for host, rw in aggregate_mounts(
                list(self.mounts) + _net_mounts()):
            mode = "rw" if rw else "ro"
            argv += ["-v", "%s:%s:%s" % (host, host, mode)]
        argv += ["--entrypoint", "/bin/sh", self.image,
                 "-c", "sleep infinity"]
        res = subproc.run(argv, logger=self._logger)
        if res.rc != 0:
            self.teardown()
            raise ContainerError(
                "容器启动失败：docker run rc=%d %s"
                % (res.rc, res.stderr.strip()[:300]))
        try:
            self._probe_alive()
            self._probe_env()
        except ContainerError:
            self.teardown()
            raise

    def rebuild(self) -> None:
        """重试链用：teardown + start。新容器=fresh 镜像态（含烘焙产
        物），上一轮 overlay 重放自然退役（设计稿 §2.4 行 3）；探测
        重跑（秒级）。"""
        self.teardown()
        self.start()

    def teardown(self) -> None:
        """删除容器（幂等，不抛异常）：收尾清理不能推翻任务结果。

        docker rm -f 对已删容器，旧版报 "No such container" 属正常；
        其他失败仅 WARN——残留容器由外层（docker ps 清理纪律）兜底。
        """
        res = subproc.run(["docker", "rm", "-f", self.name],
                          timeout=_TEARDOWN_TIMEOUT_S, logger=self._logger)
        if res.rc != 0 and "No such container" not in res.stderr:
            if self._logger is not None:
                self._logger.warning(
                    "docker rm -f %s 失败（仅 WARN，不影响任务结果）：%s",
                    self.name, res.stderr.strip()[:300])

    # ---- bare 准备（设计稿 §2.4-1.5）----------------------------------

    def prepare_bare_venv(self) -> None:
        """bare 模式准备（D6）：容器内预建空 venv 并改写注入表。

        python3 -m venv /testbed/.venv——镜像内 conda testbed 只提供
        建 venv 的 python3 本体（start() 探测的 PATH 使其可用），空
        venv 的 site-packages 独立于 conda 环境，agent 自装依赖压缩
        实验素材（语义与现状宿主 bare venv 一致）。

        venv 建成后 pip 本体离线对齐 base 同款（_align_venv_pip）：
        ensurepip 捆绑 pip 与 base pip 栈不同（urllib3 分代），对齐
        后 venv 内 pip 与宿主实证可通版本同款（「与 pip 有关的一切
        用宿主机同款」）；best-effort 不阻断。

        成功后注入表改写为 VIRTUAL_ENV + PATH（venv bin 优先 + 容器
        默认 PATH）：exec 合成时后端键覆盖、PATH 特例使 venv 自动最
        高优先级（等价现状 env_ctx 注入语义），调用方无需另传 env。

        venv 落在 /testbed/.venv，基线快照与 collect_diff 的
        _diff_excludes 均排除 .venv，patch 不受污染。

        失败抛 ContainerError（D9 如实反映故障源 bare venv）。须在
        start_run 之前调用（venv 先于基线快照存在）；重试链 rebuild
        后须重调（新容器 fresh 态无 venv）。
        """
        venv_dir = "%s/.venv" % self.task_dir
        res = self.exec(["python3", "-m", "venv", venv_dir],
                        cwd=self.task_dir, timeout=_VENV_TIMEOUT_S)
        if res.rc != 0:
            raise ContainerError(
                "bare venv 预建失败：python3 -m venv %s rc=%d %s"
                % (venv_dir, res.rc, res.stderr.strip()[:300]))
        self._align_venv_pip(venv_dir)
        path = "%s/bin" % venv_dir
        default = self._default_path()
        if default:
            path = "%s:%s" % (path, default)
        self._inject_env = {"VIRTUAL_ENV": venv_dir, "PATH": path}

    def _align_venv_pip(self, venv_dir: str) -> None:
        """venv pip 本体离线对齐 base 同款（bare 准备子步，best-effort）。

        venv 自带 pip 是 ensurepip 捆绑版（实测 23.0.1，py3.9，
        vendored urllib3 1.26.x——run 实测容器内网络挂起分代），base
        pip 是镜像 miniconda 自带版（实测 23.3.1，py3.11，vendored
        urllib3 2.x）。pip 是纯 Python 包（跨 3.9/3.11 可用），把
        base 的 pip 目录与 dist-info 拷入 venv site-packages 即完
        成程序栈对齐——venv 隔离语义不变，只换 pip 本体，排除「pip
        分代差异」这一嫌疑变量。

        全程离线（容器内文件拷贝，不依赖网络——网络问题正是要修
        的对象，修复步本身不得引入网络依赖）。best-effort：失败仅
        WARN 不抛（回退捆绑版，不劣于现状；版本对齐问题不该阻断
        整轮任务，D9 故障源仍如实留给网络层判定）。
        """
        # sh -c 一次往返完成「找 base site-packages → 清 venv 旧 pip
        # → 拷 base pip + dist-info」；两 conda root 候选齐试，glob
        # 由容器 dash 展开（ls 对不存在候选报错已吞，head 取首个命中）
        align = (
            'B=$(ls -d /opt/miniconda3/lib/python3*/site-packages '
            '/opt/conda/lib/python3*/site-packages 2>/dev/null | head -1); '
            'V=$(ls -d %s/lib/python3*/site-packages 2>/dev/null | head -1); '
            '[ -n "$B" ] && [ -n "$V" ] '
            '&& rm -rf "$V/pip" "$V"/pip-*.dist-info '
            '&& cp -r "$B/pip" "$V/" && cp -r "$B"/pip-*.dist-info "$V/"'
        ) % venv_dir
        res = self.exec(["/bin/sh", "-c", align],
                        cwd=self.task_dir, timeout=_VENV_TIMEOUT_S)
        if res.rc != 0:
            if self._logger is not None:
                self._logger.warning(
                    "bare venv pip 对齐失败（仅 WARN，回退 ensurepip 捆绑版）：%s",
                    res.stderr.strip()[:300])
            return
        ver = self.exec(["%s/bin/pip" % venv_dir, "--version"],
                        cwd=self.task_dir, timeout=_PROBE_TIMEOUT_S)
        if self._logger is not None:
            self._logger.info(
                "bare venv pip 对齐完成：%s",
                (ver.stdout or ver.stderr).strip()[:80])

    # ---- 命令通道 ------------------------------------------------------

    def exec(self, argv: Sequence[str],
             env: Optional[Dict[str, str]] = None,
             cwd: Optional[str] = None,
             stdin_text: Optional[str] = None,
             stdout_file: Any = None,
             stderr_file: Any = None,
             timeout: Optional[float] = None) -> "subproc.ProcResult":
        """容器内执行（唯一命令通道），透传 subproc.run 全部语义。

        argv 前置 ``docker exec -i [-w cwd] [-e K=V …] <容器名>``；
        agent 命令在容器内跑，stdout/stderr 经 docker 转发回宿主进程
        照常直落 arm_dir 文件（PoC 实证形态）。-w 指定容器内 cwd（比
        sh -c 'cd … && …' 干净，且规避 dash 复合命令纪律）。

        env 合成（优先级从低到高）：
        0. 宿主网络环境白名单透传（_NET_ENV_KEYS：PIP_* 源/代理键）——
           host 网络同 netns 但环境变量不随网络栈走，不透传则容器内
           pip 落回默认源（等价现状宿主模式 shell 继承的网络语义）；
        1. 容器内基础 env（镜像 ENV + docker 默认）——不透传，天然在；
        2. 调用方 env 逐键 -e 注入；
        3. 后端注入键（HOME + inject_env）覆盖——等价现状 env_ctx 最
           高优先级。HOME 注入宿主值：等路径挂载下容器内该路径有效，
           agent 据此找到 ~/.config/opencode 等挂载目录。
        PATH 特例：未探测到注入 PATH 时丢弃调用方 PATH——宿主 PATH 段
        会把容器内命令解析到宿主二进制（等路径挂载下同路径存在，错而
        不报错，最危险），丢弃后容器默认 PATH 生效。

        超时孤儿契约：timeout kill 的是宿主 docker exec 客户端，容器
        内 agent 进程仍在跑——exec 超时后容器状态不可信，调用方必须
        将本轮判失败并 teardown（孤儿进程随容器消亡），不得复用该容
        器跑后续命令。
        """
        merged: Dict[str, str] = {}
        for key in _NET_ENV_KEYS:
            val = os.environ.get(key)
            if val:
                merged[key] = val
        if env:
            for key, value in env.items():
                merged[str(key)] = str(value)
        merged.update(self._inject_env)
        merged["HOME"] = str(Path.home())
        if "PATH" not in self._inject_env:
            merged.pop("PATH", None)
        out: List[str] = ["docker", "exec", "-i"]
        if cwd is not None:
            out += ["-w", str(cwd)]
        out += _env_flags(merged)
        out.append(self.name)
        out.extend(str(a) for a in argv)
        return subproc.run(out, stdin_text=stdin_text,
                           stdout_file=stdout_file, stderr_file=stderr_file,
                           timeout=timeout, logger=self._logger)

    # ---- 探测（start 内部；失败属预期路径，不传 logger 免 ERROR 噪声，
    # 故障信息已进 ContainerError 文本）-------------------------------

    def _probe_alive(self) -> None:
        res = subproc.run(["docker", "exec", self.name, "/bin/true"],
                          timeout=_PROBE_TIMEOUT_S)
        if res.rc != 0:
            raise ContainerError(
                "容器探活失败：exec /bin/true rc=%d %s"
                % (res.rc, res.stderr.strip()[:300]))

    def _probe_env(self) -> None:
        """conda 布局探测（D6，PoC 实证命令）。

        两候选 root 的 envs/testbed 命中即生成注入表，并以 python3
        sys.prefix 断言真在 testbed 环境（防镜像布局漂移时静默跑错
        环境——错环境比失败更糟）；两 root 均未命中时退化裸 python
        （注入表空、容器默认 PATH），python3 不可用才算探活失败。
        """
        for root in _CONDA_ROOTS:
            env_bin = "%s/envs/testbed" % root
            hit = subproc.run(
                ["docker", "exec", self.name, "test", "-d", env_bin],
                timeout=_PROBE_TIMEOUT_S)
            if hit.rc != 0:
                continue
            path = "%s/bin:%s/bin" % (env_bin, root)
            default = self._default_path()
            if default:
                path = "%s:%s" % (path, default)
            inject: Dict[str, str] = {
                "PATH": path,
                "CONDA_PREFIX": env_bin,
                "CONDA_DEFAULT_ENV": "testbed",
                "CONDA_EXE": "%s/bin/conda" % root,
            }
            check = subproc.run(
                ["docker", "exec"] + _env_flags(inject)
                + [self.name, "python3", "-c",
                   "import sys; print(sys.prefix)"],
                timeout=_PROBE_TIMEOUT_S)
            if check.rc != 0 or "testbed" not in check.stdout:
                raise ContainerError(
                    "conda testbed 断言失败：python3 sys.prefix=%r rc=%d"
                    % (check.stdout.strip()[:200], check.rc))
            self._inject_env = inject
            return
        bare = subproc.run(
            ["docker", "exec", self.name, "python3", "--version"],
            timeout=_PROBE_TIMEOUT_S)
        if bare.rc != 0:
            raise ContainerError(
                "容器内无 conda testbed 且 python3 不可用（探活失败）：%s"
                % bare.stderr.strip()[:300])
        self._inject_env = {}

    def _default_path(self) -> str:
        """容器默认 PATH（镜像 ENV 口径）：printenv 单命令无副作用。"""
        res = subproc.run(["docker", "exec", self.name, "printenv", "PATH"],
                          timeout=_PROBE_TIMEOUT_S)
        if res.rc != 0:
            return ""
        return res.stdout.strip()
