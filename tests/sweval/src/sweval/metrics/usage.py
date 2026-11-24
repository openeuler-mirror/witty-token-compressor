# Copyright (c) KylinSoft Co., Ltd. 2026.All rights reserved.
# sweval is licensed under MIT LICENSE.
# See LICENSE file for more details.

# -*- coding: utf-8 -*-
"""agent 事件流 → agent 组数据（M5 设计 §1/§4）。

口径：usage 数据从 arm_dir/agent.jsonl 事件流独立解析，经
AgentAdapter.read_events_usage 抽象面（框架私有格式知识归
sweval.agent 各实现文件，metrics 不直接 import 任何解析函数），
不读 result.json 的 usage 字段——两者同源（read_usage 也是解析
同一事件流），但事件流还能拿到 session_id（result.json 无此
字段），且 read_usage 失败时事件流可能仍可读。

事件流缺失/不可读（env_error 早退等）→ 全 0 兜底 + warning，
由 build.py 转入 sanity.warnings。

run 级聚合（§4 决策 1/3）：
- Agent框架数据的分子分母 = 两轮 total_tokens（input+output）跨任务
  求和，唯一计算点在 savings.py（run 级）；任务级只放绝对量不算率。
- agent 组顶层 llm_steps/tool_steps/parse_errors 为两轮合计，
  分轮数字在 usage.base / usage.plugin。
"""
import logging
from pathlib import Path
from typing import Any, Dict, List, Optional

from ..agent.base import AgentAdapter, AgentError

# Usage 的数值字段（usage 组数据全集；cost 事件流不暴露，不设）
_FIELDS = (
    "llm_steps",
    "tool_steps",
    "input_tokens",
    "output_tokens",
    "reasoning_tokens",
    "cache_read_tokens",
    "cache_write_tokens",
    "total_tokens",
    "parse_errors",
)


def arm_usage(adapter: AgentAdapter, arm_dir: Path,
              logger: Optional[logging.Logger] = None) -> Dict[str, Any]:
    """读 <arm_dir>/agent.jsonl → 任务级 agent 组原始数据行。

    adapter 为该 run 的 agent 框架实例（build.py 从 run_doc config
    取，口径与 run.py resume 一致）；事件流解析经
    adapter.read_events_usage。框架未实现该方法时基类抛
    AgentError，与文件不可读走同一 warning + 全 0 降级。

    返回 dict：session_id / warning（事件流不可读时非 None）/
    _FIELDS 全部整数字段（不可读时全 0）。
    """
    row: Dict[str, Any] = {
        "session_id": None,
        "warning": None,
    }
    for name in _FIELDS:
        row[name] = 0
    try:
        session_id, usage = adapter.read_events_usage(arm_dir / "agent.jsonl",
                                                      logger)
    except AgentError as e:
        row["warning"] = "agent.jsonl 不可读: %s" % e
        return row
    row["session_id"] = session_id
    for name in _FIELDS:
        row[name] = int(getattr(usage, name))
    return row


def _sum_arm(task_rows: List[Dict[str, Any]], arm: str) -> Dict[str, int]:
    """单轮数值求和（arm 为数据层字段名，展示名为轮；usage 组 6 字段，
    total = input+output 已由事件流保证）。"""
    acc = {
        "total_tokens": 0,
        "input_tokens": 0,
        "output_tokens": 0,
        "reasoning_tokens": 0,
        "cache_read_tokens": 0,
        "cache_write_tokens": 0,
    }
    for row in task_rows:
        if row.get("arm") != arm:
            continue
        for key in acc:
            acc[key] += int(row.get(key, 0))
    return acc


def run_agent_group(task_rows: List[Dict[str, Any]]) -> Dict[str, Any]:
    """任务级行 → run 级 agent 组（骨架 §6 顶层 agent 段）。"""
    base = _sum_arm(task_rows, "base")
    plugin = _sum_arm(task_rows, "plugin")
    total = {
        "llm_steps": 0,
        "tool_steps": 0,
        "parse_errors": 0,
    }
    for row in task_rows:
        total["llm_steps"] += int(row.get("llm_steps", 0))
        total["tool_steps"] += int(row.get("tool_steps", 0))
        total["parse_errors"] += int(row.get("parse_errors", 0))
    return {
        "llm_steps": total["llm_steps"],
        "tool_steps": total["tool_steps"],
        "parse_errors": total["parse_errors"],
        "usage": {"base": base, "plugin": plugin},
    }
