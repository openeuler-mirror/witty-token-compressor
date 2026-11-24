# Copyright (c) KylinSoft Co., Ltd. 2026.All rights reserved.
# sweval is licensed under MIT LICENSE.
# See LICENSE file for more details.

# -*- coding: utf-8 -*-
"""metrics.json 组装 + run.json 摘要镜像（M5 设计 §6 决策 5/7）。

_finalize 一次性批量组装：从 run_doc.results + 各 arm_dir 落盘产物
（agent.jsonl / token-compressor-summary.json / patch.diff）
重拼整份 metrics.json。resume 补跑后收尾再次调用 → 新数据自动并入、
被补跑任务的旧条目自动覆盖（组装幂等，机制上杜绝旧状态残留）。

run.json 摘要段 = comparison 整段镜像（决策 5）：本函数返回 metrics
dict，由 run.py 取 metrics["comparison"] 塞进 run_doc["metrics"]。

任务级不算 comparison（Agent框架数据是跨任务聚合口径，唯一计算点
在 run 级）。
"""
import datetime
import logging
from pathlib import Path
from typing import Any, Dict, List, Optional

from ..agent import registry as agent_registry
from ..core import atomic, paths, schema
from ..component import registry as component_registry
from . import sanity as sanity_mod
from . import savings as savings_mod
from . import usage as usage_mod


def _utc_now() -> str:
    return datetime.datetime.utcnow().strftime("%Y-%m-%dT%H:%M:%SZ")


def build_metrics(run_doc: Dict[str, Any],
                  logger: Optional[logging.Logger] = None
                  ) -> Dict[str, Any]:
    """组装并落盘 metrics.json（run 目录根），返回 metrics dict。

    组装失败上抛异常由调用方（run._finalize）兜 WARN，不影响 run rc。
    """
    run_id = str(run_doc["run_id"])
    events_warnings: List[str] = []

    # 该 run 的 agent 框架实例：经注册表按 run.json config.agent 取
    # （老 run 无该键 → 默认 opencode；不提供覆盖，与 run.py resume
    # 口径一致——防换框架误读旧产物）。metrics 的 usage 采集经
    # adapter 抽象面，不 import 框架私有解析函数。
    agent_name = str((run_doc.get("config") or {}).get("agent")
                     or "opencode")
    adapter = agent_registry.get_adapter(agent_name)

    task_rows: List[Dict[str, Any]] = []
    for result in run_doc.get("results", []):
        if not isinstance(result, dict):
            continue
        task_rows.append(_task_row(run_id, result, adapter,
                                   events_warnings, logger))

    metrics: Dict[str, Any] = {
        "run_id": run_id,
        "generated_at": _utc_now(),
        "agent": usage_mod.run_agent_group(task_rows),
        # 采集器三入口直连组件注册表（P3 弃 metrics.plugins 转发壳；
        # 分组名保持 plugins.<名字>，与 metrics.json 既有格式一致）
        "plugins": component_registry.merge_all(
            [row["plugins"] for row in task_rows]),
        "comparison": {
            "framework_real": savings_mod.framework_real(task_rows),
            "token-compressor_panel": savings_mod.component_panel(task_rows),
            "full_text": savings_mod.full_text_savings(task_rows),
        },
        "cost_per_resolved": savings_mod.cost_per_resolved(task_rows),
        "tasks": [_task_output(row) for row in task_rows],
        "sanity": {
            "warnings": [],
            "notes": list(savings_mod.FOOTNOTES),
        },
    }
    warnings = sanity_mod.check(metrics)
    warnings.extend(events_warnings)
    metrics["sanity"]["warnings"] = warnings

    schema.stamp(metrics)
    atomic.write_json(paths.run_dir(run_id) / "metrics.json", metrics)
    return metrics


# ---------------------------------------------------------------------------
# 任务级行
# ---------------------------------------------------------------------------

def _task_row(run_id: str, result: Dict[str, Any], adapter: Any,
              events_warnings: List[str],
              logger: Optional[logging.Logger]) -> Dict[str, Any]:
    """单条 result → 组装中间行（agent 字段 + plugins 子段）。

    adapter 为该 run 的 AgentAdapter 实例（agent 事件流解析经其
    read_events_usage 抽象面）。
    """
    arm = str(result.get("arm") or "")
    instance_id = str(result.get("instance_id") or "")
    # 多轮实验：result 带 round 键 → 轮目录（round-N）；老 result 无键
    # 或类型非法 → None → 旧平铺布局（只读兼容）。normalize 防 paths
    # 校验抛错（metrics 组装对脏数据只 WARN 不炸）
    round_no = result.get("round")
    if isinstance(round_no, bool) or not isinstance(round_no, int):
        round_no = None
    arm_dir = paths.arm_dir(run_id, arm, instance_id, round_no)

    usage_row = usage_mod.arm_usage(adapter, arm_dir, logger)
    if usage_row.get("warning"):
        events_warnings.append("%s/%s: %s" % (arm, instance_id,
                                              usage_row["warning"]))

    eval_info = result.get("eval") or {}
    if not isinstance(eval_info, dict):
        eval_info = {}
    patch_chars = int(result.get("patch_chars") or 0)

    row: Dict[str, Any] = {
        "instance_id": instance_id,
        "arm": arm,
        # 轮号（多轮实验）：normalize 后的 round（老 run 无键 → None）。
        # 数据层统一带出（n==1 也为 None/1），报告层按 repeat.n 分流
        "round": round_no,
        "state": result.get("state"),
        "session_id": usage_row.get("session_id"),
        "agent_duration_s": _num_float(result.get("agent_duration_s")),
        "eval_duration_s": _num_float(eval_info.get("duration_s")),
        "wall_duration_s": _num_float(result.get("wall_duration_s")),
        "resolved": eval_info.get("resolved"),
        "has_patch": patch_chars > 0,
        "patch_lines": _patch_lines(arm_dir),
        "plugins": component_registry.assemble_all(arm_dir, logger),
    }
    for name in ("llm_steps", "tool_steps", "parse_errors",
                 "input_tokens", "output_tokens", "reasoning_tokens",
                 "cache_read_tokens", "cache_write_tokens",
                 "total_tokens"):
        row[name] = int(usage_row.get(name, 0))
    return row


def _task_output(row: Dict[str, Any]) -> Dict[str, Any]:
    """中间行 → metrics.json 的 tasks[] 条目（§6 任务级同构分组）。"""
    return {
        "instance_id": row["instance_id"],
        "arm": row["arm"],
        "round": row.get("round"),
        "session_id": row["session_id"],
        "state": row["state"],
        "agent": {
            "llm_steps": row["llm_steps"],
            "tool_steps": row["tool_steps"],
            "parse_errors": row["parse_errors"],
            "total_tokens": row["total_tokens"],
            "cache_read_tokens": row["cache_read_tokens"],
            "agent_duration_s": row["agent_duration_s"],
            "eval_duration_s": row["eval_duration_s"],
            "wall_duration_s": row["wall_duration_s"],
            "resolved": row["resolved"],
            "has_patch": row["has_patch"],
            "patch_lines": row["patch_lines"],
        },
        "plugins": row["plugins"],
    }


def _patch_lines(arm_dir: Path) -> int:
    """patch.diff 换行计数（diff 行数；缺失/不可读记 0）。"""
    path = arm_dir / "patch.diff"
    if not path.is_file():
        return 0
    try:
        text = path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return 0
    return text.count("\n")


def _num_float(value: Any) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return 0.0
    return float(value)
