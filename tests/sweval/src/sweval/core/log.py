# Copyright (c) KylinSoft Co., Ltd. 2026.All rights reserved.
# sweval is licensed under MIT LICENSE.
# See LICENSE file for more details.

"""分层日志：平台 logs/sweval.log（所有模块）+ 调用方指定的审计文件。

约束：
- 绝不 logging.basicConfig，stdout 只归命令渲染（--json 不被日志污染）。
- 平台 handler 创建失败（如数据根不可写）时降级 StreamHandler(stderr)。
- agent.jsonl 是原始事件流，不走 logging，由 M3 直接二进制追加。
"""
import logging
import sys
from datetime import datetime
from pathlib import Path
from typing import Optional, Set

from . import paths

_FORMAT = "%(asctime)s %(levelname)s %(name)s %(message)s"


class _ISO8601Formatter(logging.Formatter):
    """asctime 用 ISO8601 带时区。"""

    def formatTime(self, record, datefmt=None):  # type: ignore[override]
        return datetime.now().astimezone().isoformat(timespec="seconds")


def file_handler(path: Path) -> logging.Handler:
    path.parent.mkdir(parents=True, exist_ok=True)
    return logging.FileHandler(str(path), mode="a", encoding="utf-8")


_platform_handler = None  # type: Optional[logging.Handler]
_configured = set()  # type: Set[str]


def _get_platform_handler() -> logging.Handler:
    global _platform_handler
    if _platform_handler is None:
        try:
            handler = file_handler(paths.logs_dir() / "sweval.log")
        except OSError:
            handler = logging.StreamHandler(sys.stderr)
        handler.setFormatter(_ISO8601Formatter(_FORMAT))
        _platform_handler = handler
    return _platform_handler


def get_logger(name: str, audit_path: Optional[Path] = None) -> logging.Logger:
    """取挂平台 handler 的 logger；audit_path 再追加一个文件 handler。"""
    logger = logging.getLogger(name)
    if name not in _configured:
        logger.setLevel(logging.INFO)
        logger.propagate = False
        logger.addHandler(_get_platform_handler())
        _configured.add(name)
    if audit_path is not None:
        want = str(audit_path)
        if not any(getattr(h, "baseFilename", None) == want
                   for h in logger.handlers):
            try:
                handler = file_handler(audit_path)
            except OSError:
                handler = logging.StreamHandler(sys.stderr)
            handler.setFormatter(_ISO8601Formatter(_FORMAT))
            logger.addHandler(handler)
    return logger


_console_handler = None  # type: Optional[logging.Handler]


def attach_console(logger: logging.Logger) -> None:
    """给 logger 追加 stderr 进度 handler（幂等，进程级单例）。

    run/resume 长流程专用：sweval 里程碑（agent 尝试 / eval / restore /
    收尾）实时上终端，全量细节仍走平台/审计文件；命令渲染走 stdout
    不受影响。agent 框架内部事件流不经 logging（agent.jsonl）。
    """
    global _console_handler
    if _console_handler is None:
        _console_handler = logging.StreamHandler(sys.stderr)
        _console_handler.setFormatter(
            logging.Formatter("%(asctime)s %(message)s", datefmt="%H:%M:%S"))
    if _console_handler not in logger.handlers:
        logger.addHandler(_console_handler)
