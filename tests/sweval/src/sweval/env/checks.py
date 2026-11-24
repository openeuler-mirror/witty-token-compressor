# Copyright (c) KylinSoft Co., Ltd. 2026.All rights reserved.
# sweval is licensed under MIT LICENSE.
# See LICENSE file for more details.

"""sweval checkout 环境检查项：通用项 1~5、13、16~18 在本文件；
产品项 #19~#24 自 P2.1 起归两适配器（agent/opencode 的 #19 +
component/token_compressor 的 #20~#24），编号由适配器自带、本层只聚合。

只检测 + 给修复指引，不擅自改系统（唯一例外：#5 建数据根目录，幂等无害）。
检查以库函数形式可调用：task activate 预检（B2）直接调 run_checks，
不 fork 子进程。

级别：1~5、13、16~18 FAIL；19~24 WARN（缺组件时 checkout 仍 rc=0，
sweval run 启动时会把 19~24 升为 FAIL 强制复查）。
"""
import json
import logging
import os
import platform
import re
import shutil
from pathlib import Path
from typing import TYPE_CHECKING, List, Optional, Sequence

from ..agent.registry import default_adapter
from ..component import registry as component_registry
from ..core import paths, schema, subproc
from ..core.checks import (
    CheckResult,
    LEVEL_FAIL,
    LEVEL_OK,
    LEVEL_SKIP,
    LEVEL_WARN,
)

if TYPE_CHECKING:
    # 仅类型注解用（run_checks 的 adapter 参数），避免运行时环
    from ..agent.base import AgentAdapter

_CMD_TIMEOUT_S = 15


def _first_line(text: str) -> str:
    for line in text.splitlines():
        line = line.strip()
        if line:
            return line
    return ""


def _last_line(text: str) -> str:
    """最后一个非空行（Python traceback 的实际错误行在末尾）。"""
    last = ""
    for line in text.splitlines():
        line = line.strip()
        if line:
            last = line
    return last


def _plain_version(out: str) -> str:
    """'Docker version 24.0.7, build ...' → '24.0.7'。"""
    m = re.search(r"(\d+(?:\.\d+)+)", out)
    return m.group(1) if m else out.strip()


# ---------- 每项一函数（E-1 判据，编号全局稳定） ----------

def _check_docker_cli(logger) -> CheckResult:
    if shutil.which("docker") is None:
        return CheckResult(1, "docker_cli", LEVEL_FAIL,
                           "未找到 docker 命令", "离线安装 docker CLI")
    res = subproc.run(["docker", "--version"], timeout=_CMD_TIMEOUT_S,
                      logger=logger)
    if res.rc != 0:
        return CheckResult(1, "docker_cli", LEVEL_FAIL,
                           "docker --version 失败：%s" % _first_line(res.stderr),
                           "检查 docker 安装是否完整")
    return CheckResult(1, "docker_cli", LEVEL_OK, _plain_version(res.stdout))


def _check_docker_daemon(docker_cli_ok: bool, logger) -> CheckResult:
    if not docker_cli_ok:
        return CheckResult(2, "docker_daemon", LEVEL_SKIP,
                           "docker CLI 不可用，跳过")
    res = subproc.run(["docker", "info"], timeout=30, logger=logger)
    if res.rc == 0:
        return CheckResult(2, "docker_daemon", LEVEL_OK, "守护进程运行中")
    return CheckResult(
        2, "docker_daemon", LEVEL_FAIL,
        "无法连接守护进程：%s" % _first_line(res.stderr),
        "systemctl start docker")


def _check_docker_group(logger) -> CheckResult:
    # root 对 docker socket 天然有权限（#2 daemon 已验证连通），
    # 组成员判定只对普通用户有意义。
    if os.geteuid() == 0:
        return CheckResult(3, "docker_group", LEVEL_OK,
                           "以 root 运行，docker 权限天然满足")
    res = subproc.run(["id", "-nG"], timeout=10, logger=logger)
    if res.rc != 0:
        return CheckResult(3, "docker_group", LEVEL_FAIL,
                           "id -nG 失败：%s" % _first_line(res.stderr))
    groups = res.stdout.split()
    if "docker" in groups:
        return CheckResult(3, "docker_group", LEVEL_OK,
                           "当前用户已在 docker 组")
    return CheckResult(
        3, "docker_group", LEVEL_FAIL,
        "当前用户不在 docker 组（组：%s）" % " ".join(groups),
        "sudo usermod -aG docker $USER 后重新登录")


def _check_disk(min_disk_gib: int) -> CheckResult:
    root = paths.data_root()
    probe = root
    while not probe.exists() and probe.parent != probe:
        probe = probe.parent
    try:
        st = os.statvfs(str(probe))
    except OSError as e:
        return CheckResult(4, "disk_free", LEVEL_FAIL,
                           "statvfs(%s) 失败：%s" % (probe, e),
                           "检查数据根所在磁盘")
    free_gib = st.f_bavail * st.f_frsize / (1 << 30)
    if free_gib >= min_disk_gib:
        return CheckResult(4, "disk_free", LEVEL_OK,
                           "数据根所在分区可用 %.1f GiB（阈值 %d GiB）"
                           % (free_gib, min_disk_gib))
    return CheckResult(
        4, "disk_free", LEVEL_FAIL,
        "磁盘余量 %.1f GiB，低于阈值 %d GiB（缺口 %.1f GiB）"
        % (free_gib, min_disk_gib, min_disk_gib - free_gib),
        "清理磁盘或 checkout --min-disk 调整阈值（安装期峰值约 27.7G）")


def _check_data_root(logger) -> CheckResult:
    root = paths.data_root()
    created = not root.exists()
    try:
        root.mkdir(parents=True, exist_ok=True)
    except OSError as e:
        return CheckResult(5, "data_root_writable", LEVEL_FAIL,
                           "无法创建数据根 %s：%s" % (root, e),
                           "检查父目录权限或设置 SWEVAL_DATA_DIR")
    probe = root / ".sweval_write_probe"
    try:
        with open(str(probe), "w", encoding="utf-8") as f:
            f.write("")
        probe.unlink()
    except OSError as e:
        return CheckResult(5, "data_root_writable", LEVEL_FAIL,
                           "数据根不可写：%s" % e,
                           "修正 %s 权限或改用 SWEVAL_DATA_DIR" % root)
    index = paths.index_file()
    if not index.exists():
        detail = "空数据根（%s），index.json 不存在视为空态" % root
        if created:
            detail = "本次已创建数据根 %s；index.json 不存在视为空态" % root
        return CheckResult(5, "data_root_writable", LEVEL_OK, detail)
    try:
        with open(str(index), encoding="utf-8") as f:
            obj = json.load(f)
        schema.check(obj, "index.json")
    except (OSError, ValueError, schema.SchemaError) as e:
        return CheckResult(
            5, "data_root_writable", LEVEL_FAIL,
            "index.json 无法解析：%s" % e,
            "修复 index.json，或删除后从介质重新 task import")
    return CheckResult(5, "data_root_writable", LEVEL_OK,
                       "数据根可写，index.json 正常")


def _check_swebench(logger) -> CheckResult:
    res = subproc.run(["python3", "-c", "import swebench"], timeout=60,
                      logger=logger)
    if res.rc == 0:
        return CheckResult(13, "swebench_importable", LEVEL_OK,
                           "python3 可导入 swebench")
    return CheckResult(
        13, "swebench_importable", LEVEL_FAIL,
        "python3 -c 'import swebench' 失败：%s" % _last_line(res.stderr),
        "按内网流程离线安装 swebench")


def _check_arch() -> CheckResult:
    machine = platform.machine()
    if machine == "x86_64":
        return CheckResult(16, "arch", LEVEL_OK, machine)
    return CheckResult(
        16, "arch", LEVEL_FAIL,
        "当前架构 %s，评测镜像是 linux/amd64" % machine,
        "在 x86_64 服务器上运行")


def _check_python3(logger) -> CheckResult:
    res = subproc.run(["python3", "-V"], timeout=_CMD_TIMEOUT_S, logger=logger)
    out = (res.stdout + "\n" + res.stderr).strip()
    m = re.match(r"Python (\d+)\.(\d+)", out)
    if res.rc != 0 or not m:
        return CheckResult(17, "python3_version", LEVEL_FAIL,
                           "无法确定 python3 版本：%r" % out,
                           "确认 python3 可用且 ≥ 3.9")
    major, minor = int(m.group(1)), int(m.group(2))
    if (major, minor) >= (3, 9):
        return CheckResult(17, "python3_version", LEVEL_OK, out)
    return CheckResult(17, "python3_version", LEVEL_FAIL,
                       "python3 %d.%d 低于 3.9" % (major, minor),
                       "升级目标机 python3 至 3.9+")


def _check_tool(cmd_id: int, name: str, logger,
                fix: str) -> CheckResult:
    if shutil.which(name) is None:
        return CheckResult(cmd_id, name, LEVEL_WARN, "未找到可执行文件", fix)
    res = subproc.run([name, "--version"], timeout=_CMD_TIMEOUT_S, logger=logger)
    if res.rc != 0:
        return CheckResult(cmd_id, name, LEVEL_WARN,
                           "%s --version 失败：%s" % (name, _first_line(res.stderr)), fix)
    return CheckResult(cmd_id, name, LEVEL_OK, _first_line(res.stdout))


# ---------- 聚合入口 ----------

def run_checks(min_disk_gib: int = 40, deep: bool = False,
               logger: Optional[logging.Logger] = None,
               only: Optional[Sequence[int]] = None,
               adapter: Optional["AgentAdapter"] = None) -> List[CheckResult]:
    """执行环境检查，返回按编号升序的结果列表。

    only：只返回指定编号的检查项（activate B2 预检传 (1, 2, 3, 4, 5, 13)，
    复用同一套判据，不 fork 子进程）。

    adapter：run 进程注入按 --agent 选择的实例（P3）；None 时取默认
    （default_adapter）——checkout 等不感知框架选择的调用方走默认。

    通用项在本地；产品项经两适配器聚合（P2.1）：agent 的 #19 +
    组件的 #20~#24，编号由适配器自带、本层不改号。与旧行为一致：
    无条件全构造（含 deep 真跑）后再按 only 过滤。
    """
    r1 = _check_docker_cli(logger)
    results = [
        r1,
        _check_docker_daemon(r1.level == LEVEL_OK, logger),
        _check_docker_group(logger),
        _check_disk(min_disk_gib),
        _check_data_root(logger),
        _check_swebench(logger),
        _check_arch(),
        _check_python3(logger),
        _check_tool(18, "git", logger, "离线安装 git"),
    ]
    if adapter is None:
        adapter = default_adapter()
    results.extend(adapter.env_check(deep, logger))
    results.extend(component_registry.env_check_all(deep, adapter, logger))
    if only is not None:
        allowed = set(only)
        results = [r for r in results if r.id in allowed]
    results.sort(key=lambda r: r.id)
    return results
