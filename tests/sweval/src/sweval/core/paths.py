# Copyright (c) KylinSoft Co., Ltd. 2026.All rights reserved.
# sweval is licensed under MIT LICENSE.
# See LICENSE file for more details.

"""数据目录定位。所有路径一律经本模块派生，任何模块禁止自行拼
~/.local/share/sweval。"""
import os
from pathlib import Path

_VALID_ARMS = ("base", "plugin")


def data_root() -> Path:
    """数据根：$SWEVAL_DATA_DIR 覆盖，默认 ~/.local/share/sweval。

    取 XDG 数据目录（永久数据语义）而非 ~/.cache：bundle、run 归档与
    报告都是不可重生的评测证据，不应被缓存清理策略回收。
    """
    override = os.environ.get("SWEVAL_DATA_DIR")
    if override:
        return Path(os.path.expanduser(override)).resolve()
    return Path.home() / ".local" / "share" / "sweval"


def index_file() -> Path:
    return data_root() / "index.json"


def tasks_dir() -> Path:
    return data_root() / "tasks"          # 常驻 bundle


def image_pool_dir() -> Path:
    """镜像交付池：任务镜像 tar 的统一落点（下载与手动导入共用）。"""
    return data_root() / "task-img"


def work_dir(session_id: str) -> Path:
    return data_root() / "work" / session_id   # 会话期临时


def runs_dir() -> Path:
    return data_root() / "runs"


def run_dir(run_id: str) -> Path:
    return runs_dir() / run_id


def arm_dir(run_id: str, arm: str, instance_id: str, round_no=None) -> Path:
    """单轮产物目录。round_no 为 int 时落轮次目录（round-N/），None 保持旧平铺布局（兼容历史 run 只读）。"""
    if arm not in _VALID_ARMS:
        raise ValueError("arm 只允许 base/plugin，收到: %r" % (arm,))
    base = run_dir(run_id) / arm / instance_id
    if round_no is None:
        return base
    if isinstance(round_no, bool) or not isinstance(round_no, int) or round_no < 1:
        raise ValueError("round_no 必须是 >=1 的整数，收到: %r" % (round_no,))
    return base / ("round-%d" % round_no)


def logs_dir() -> Path:
    return data_root() / "logs"


def ensure(p: Path) -> Path:
    """mkdir -p 并返回原路径。"""
    p.mkdir(parents=True, exist_ok=True)
    return p
