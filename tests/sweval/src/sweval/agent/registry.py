# Copyright (c) KylinSoft Co., Ltd. 2026.All rights reserved.
# sweval is licensed under MIT LICENSE.
# See LICENSE file for more details.

# -*- coding: utf-8 -*-
"""AgentAdapter 注册表与工厂（解耦改造 P0.3）。

runner 侧不得直接 import 具体实现类实例化——一律经 get_adapter(name)
取实例。新增 agent = 新实现模块 + 本表一行，runner/report 零改动。
"""
from typing import Dict, List

from .base import AgentAdapter
from .opencode import OpencodeAdapter

# name → 实例（全部无参构造，进程内可共享：OpencodeAdapter 持有的
# 只有 logger，无每轮状态）
_REGISTRY = {
    "opencode": OpencodeAdapter,
}  # type: Dict[str, type]


def get_adapter(name: str = "opencode") -> AgentAdapter:
    """按名取 adapter 实例（未知名字即报错，不静默回退默认）。"""
    cls = _REGISTRY.get(name)
    if cls is None:
        raise ValueError(
            "未知 agent %r（可选：%s）" % (name, ", ".join(known_agents())))
    return cls()


_DEFAULT_AGENT = "opencode"


def default_adapter() -> AgentAdapter:
    """默认 agent 实例（P2.1）。

    run_checks 等不感知框架选择的调用方经此取默认，env/checks
    不出现框架字面量；P3 接 CLI --agent 后改由调用方注入。
    """
    return get_adapter(_DEFAULT_AGENT)


def known_agents() -> List[str]:
    """已注册 agent 名列表（CLI 帮助 / 错误信息用）。"""
    return sorted(_REGISTRY)
