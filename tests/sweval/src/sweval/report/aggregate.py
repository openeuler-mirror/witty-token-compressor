# Copyright (c) KylinSoft Co., Ltd. 2026.All rights reserved.
# sweval is licensed under MIT LICENSE.
# See LICENSE file for more details.

# -*- coding: utf-8 -*-
"""M6 §2 汇总：metrics.json + run.json → summary.json / summary.md。

摘要层完整自包含（analyze 只读摘要层的前提）：summary.json 内嵌
合并后的完整指纹 = run.json 环境采集段 + 三项收尾补进——
- schema_version：plugin 轮 token-compressor-summary.json 顶层字段
  （token-compressor CLI 输出自带，任务收尾才落盘，M6 §0）
- started_at / finished_at：run.json 既有字段（比对用，指纹身份项）

samples 口径（§5「参与统计的任务数」）：unique instance_id 数，任一
轮 resolved 为 True/False 即计入该任务——「任务数」字面语义，与
条目数（base轮/插件轮各一条）区分。

组装幂等（对齐 metrics 决策 7）：resume / refresh 重拼自动覆盖旧
summary.json / summary.md。build_summary 失败上抛异常由调用方
（run._finalize / _refresh_metrics）兜 WARN，不影响 run rc。

多轮实验（repeat N）：tasks 按 (instance_id, round) 展开条目（带
round 键）、per_task 为分任务跨轮聚合（均值口径）、repeat 带
mean/variance（每轮差值）。数据层统一填（n==1 也带新键）；报告层
（console/markdown/analyze）按 repeat.n 分流呈现（n==1 亦走新口径，
用户确认）。summary 不再落 warnings 键（用户要求报告不输出警告，
sanity 校验仍存 metrics.json）。
"""
import json
import logging
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from ..core import atomic, paths, schema
from ..runner.state import ALL_STATES
from . import fingerprint as fingerprint_mod
from . import gate as gate_mod
from . import markdown as markdown_mod

_ARMS = ("base", "plugin")
_SUMMARY_NAME = "summary.json"
_MARKDOWN_NAME = "summary.md"
_COMPONENT_SUMMARY = "token-compressor-summary.json"


def _warn(logger: Optional[logging.Logger], msg: str, *args: Any) -> None:
    if logger is not None:
        logger.warning(msg, *args)


def _num(value: Any) -> int:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return 0
    return int(value)


def _num_float(value: Any) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return 0.0
    return float(value)


def _load_json(path: Path) -> Optional[Dict[str, Any]]:
    if not path.is_file():
        return None
    try:
        with open(str(path), encoding="utf-8") as fh:
            data = json.load(fh)
    except (OSError, ValueError):
        return None
    return data if isinstance(data, dict) else None


# ---------------------------------------------------------------------------
# 组装入口
# ---------------------------------------------------------------------------

def build_summary(run_doc: Dict[str, Any],
                  metrics: Dict[str, Any],
                  logger: Optional[logging.Logger] = None
                  ) -> Dict[str, Any]:
    """组装并落盘 summary.json + summary.md，返回 summary dict。

    输入：run_doc（run.json 内存态，需已含 valid / finished_at 终态）
    + metrics（build_metrics 的返回值）。落盘走 atomic，幂等可重入。
    """
    run_id = str(run_doc.get("run_id") or "")
    rows = _rows(metrics)

    fingerprint = _summary_fingerprint(run_doc, run_id, rows, logger)
    missing_codes = fingerprint_mod.missing(fingerprint)

    config = run_doc.get("config")
    summary: Dict[str, Any] = {
        "run_id": run_id,
        "valid": run_doc.get("valid"),
        "agent": config.get("agent") if isinstance(config, dict) else None,
        "fingerprint": fingerprint,
        "fingerprint_ok": not missing_codes,
        "fingerprint_missing": missing_codes,
        "arms": {arm: _arm_summary(rows, arm) for arm in _ARMS},
        "states": {arm: _state_counts(rows, arm) for arm in _ARMS},
        "savings": _savings(metrics),
        "cost_per_resolved": metrics.get("cost_per_resolved"),
        "samples": _samples(rows),
        "tasks": _task_details(rows),
        "per_task": _per_task(rows),
        "repeat": _repeat(run_doc, rows),
    }
    summary["gate"] = gate_mod.evaluate(summary)

    schema.stamp(summary)
    rd = paths.run_dir(run_id)
    atomic.write_json(rd / _SUMMARY_NAME, summary)
    atomic.write_text(rd / _MARKDOWN_NAME, markdown_mod.render(summary))
    return summary


def _rows(metrics: Dict[str, Any]) -> List[Dict[str, Any]]:
    rows = metrics.get("tasks") if isinstance(metrics, dict) else None
    if not isinstance(rows, list):
        return []
    return [r for r in rows if isinstance(r, dict)]


# ---------------------------------------------------------------------------
# 指纹合并（M6 §0：三项收尾补进）
# ---------------------------------------------------------------------------

def _summary_fingerprint(run_doc: Dict[str, Any], run_id: str,
                         rows: List[Dict[str, Any]],
                         logger: Optional[logging.Logger]
                         ) -> Dict[str, Any]:
    """run.json 采集段浅拷贝 + schema_version/起止时间 → summary 级指纹。

    浅拷贝顶层（只加三个键，不改动 run.json 原段内容）；旧 run
    无指纹段 → 空 dict → missing() 逐项报缺（预期行为）。
    """
    raw = run_doc.get("fingerprint")
    fp = dict(raw) if isinstance(raw, dict) else {}
    fp["schema_version"] = _plugin_schema_version(run_id, rows, logger)
    fp["started_at"] = run_doc.get("started_at")
    fp["finished_at"] = run_doc.get("finished_at")
    return fp


def _plugin_schema_version(run_id: str, rows: List[Dict[str, Any]],
                           logger: Optional[logging.Logger]) -> Optional[str]:
    """token-compressor-summary.json 顶层 schema_version（CLI 自带）。

    取 plugin 轮（instance_id+轮次排序）首个可读且带该字段的任务；全部
    不可读 → None（missing() 报 schema_version 缺项）。多轮布局按行
    round 取轮目录；老 run 无 round 键 → 平铺路径（只读兼容）。
    """
    keys: List[Tuple[str, Optional[int]]] = []
    for r in rows:
        if r.get("arm") != "plugin":
            continue
        iid = str(r.get("instance_id") or "")
        round_no = r.get("round")
        if isinstance(round_no, bool) or not isinstance(round_no, int):
            round_no = None
        keys.append((iid, round_no))
    keys.sort(key=lambda k: (k[0], k[1] is None, k[1] or 0))
    for iid, round_no in keys:
        data = _load_json(
            paths.arm_dir(run_id, "plugin", iid, round_no)
            / _COMPONENT_SUMMARY)
        if isinstance(data, dict) and data.get("schema_version"):
            return str(data["schema_version"])
    _warn(logger, "指纹子项 schema_version：plugin 轮无可读的 "
                  "token-compressor-summary.json 顶层字段（记 None，"
                  "gate 将否决）")
    return None


# ---------------------------------------------------------------------------
# 轮聚合 / 状态 / 样本
# ---------------------------------------------------------------------------

def _arm_summary(rows: List[Dict[str, Any]], arm: str) -> Dict[str, Any]:
    """轮级聚合（arm 键 base/plugin 为数据层字段名，展示名为轮）。

    多轮扩展（数据层统一填，n==1 亦填）：tasks=unique 任务数、
    runs=执行次数（n==1 正常数据下两者相等）；success_rate / avg_*
    为按 runs 的均值口径（resolved 占比与「每次平均消耗」，n==1
    即单次原值）。
    """
    arm_rows = [r for r in rows if r.get("arm") == arm]
    agents = [r.get("agent") or {} for r in arm_rows]
    resolved = sum(1 for a in agents if a.get("resolved") is True)
    unresolved = sum(1 for a in agents if a.get("resolved") is False)
    total_tokens = sum(_num(a.get("total_tokens")) for a in agents)
    llm_steps = sum(_num(a.get("llm_steps")) for a in agents)
    tool_steps = sum(_num(a.get("tool_steps")) for a in agents)
    wall_total = sum(_num_float(a.get("wall_duration_s")) for a in agents)
    runs = len(agents)

    def _avg(value: float) -> float:
        return round(value / runs, 3) if runs else 0.0

    return {
        "tasks": len({str(r.get("instance_id") or "") for r in arm_rows}),
        "runs": runs,
        "resolved": resolved,
        "unresolved": unresolved,
        "success_rate": round(resolved / runs, 4) if runs else None,
        "total_tokens": total_tokens,
        "avg_tokens_per_run": _avg(float(total_tokens)),
        "llm_steps": llm_steps,
        "tool_steps": tool_steps,
        "avg_llm_steps": _avg(float(llm_steps)),
        "avg_tool_steps": _avg(float(tool_steps)),
        "wall_duration_s": round(wall_total, 3),
        "avg_wall_duration_s": _avg(wall_total),
        "cost_per_resolved": (round(total_tokens / resolved, 3)
                              if resolved > 0 else None),
    }


def _state_counts(rows: List[Dict[str, Any]], arm: str) -> Dict[str, int]:
    counts: Dict[str, int] = dict((s, 0) for s in ALL_STATES)
    for r in rows:
        if r.get("arm") == arm:
            state = r.get("state")
            counts[state] = counts.get(state, 0) + 1
    return counts


def _samples(rows: List[Dict[str, Any]]) -> int:
    """unique instance_id 数（任一轮 resolved 为 True/False 计入）。"""
    judged = set()
    for r in rows:
        resolved = (r.get("agent") or {}).get("resolved")
        if resolved is True or resolved is False:
            judged.add(str(r.get("instance_id") or ""))
    return len(judged)


def _task_details(rows: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """分任务明细（需求二期问题二：总体 + 分任务报告）。

    按 (instance_id, round) 分组（多轮：同任务每轮一条、条目带 round
    键；n==1 时每任务仍一条，markdown 旧模板不读 round → 输出不变），
    升序（round 为 None 的老 run 条目排同 iid 末位）；任务级只放绝对
    量不算率（M5 §4 决策：避免「比率的平均 ≠ 平均的比率」）；plugin
    子记录附面板 saved / records 绝对量。
    """
    grouped: Dict[Tuple[str, Optional[int]], Dict[str, Any]] = {}
    for r in rows:
        iid = str(r.get("instance_id") or "")
        arm = str(r.get("arm") or "")
        if arm not in _ARMS:
            continue
        round_no = r.get("round")
        if isinstance(round_no, bool) or not isinstance(round_no, int):
            round_no = None
        agent = r.get("agent") if isinstance(r.get("agent"), dict) else {}
        sub: Dict[str, Any] = {
            "state": r.get("state"),
            "resolved": agent.get("resolved"),
            "total_tokens": _num(agent.get("total_tokens")),
            "llm_steps": _num(agent.get("llm_steps")),
            "tool_steps": _num(agent.get("tool_steps")),
            "wall_duration_s": round(
                _num_float(agent.get("wall_duration_s")), 3),
            "has_patch": agent.get("has_patch"),
        }
        if arm == "plugin":
            plugins = r.get("plugins") if isinstance(r.get("plugins"), dict) \
                else {}
            component = plugins.get("token-compressor") \
                if isinstance(plugins.get("token-compressor"), dict) else {}
            panel = component.get("panel") \
                if isinstance(component.get("panel"), dict) else {}
            sub["panel_saved_tokens"] = _num(panel.get("tokens_saved"))
            sub["panel_records"] = _num(panel.get("records"))
        key = (iid, round_no)
        task = grouped.setdefault(
            key, {"instance_id": iid, "round": round_no})
        task[arm] = sub
    return [grouped[k] for k in sorted(
        grouped, key=lambda k: (k[0], k[1] is None, k[1] or 0))]


def _per_task(rows: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """分任务聚合（多轮实验）：每任务跨轮汇总 base轮/插件轮。

    每任务各轮：runs（= 轮数）/ resolved / success_rate / 总量字段的
    按轮均值（avg_*）；plugin 轮另附面板 saved / records 均值。n==1
    时 runs=1、均值即单轮原值（数据层统一填，报告层按 repeat.n 分流：
    n>1 呈现本段聚合表、n==1 呈现逐任务明细表）。
    与 _task_details 分工：明细给绝对量（逐轮）、聚合给均值（跨轮）。
    """
    grouped: Dict[str, Dict[str, List[Any]]] = {}
    for r in rows:
        iid = str(r.get("instance_id") or "")
        arm = str(r.get("arm") or "")
        if arm not in _ARMS:
            continue
        agent = r.get("agent") if isinstance(r.get("agent"), dict) else {}
        panel: Dict[str, Any] = {}
        if arm == "plugin":
            plugins = r.get("plugins") if isinstance(r.get("plugins"), dict) \
                else {}
            component = plugins.get("token-compressor") \
                if isinstance(plugins.get("token-compressor"), dict) else {}
            panel = component.get("panel") \
                if isinstance(component.get("panel"), dict) else {}
        entry = grouped.setdefault(iid, {"instance_id": iid})
        entry.setdefault(arm, []).append((agent, panel))
    out: List[Dict[str, Any]] = []
    for iid in sorted(grouped):
        entry = grouped[iid]
        item: Dict[str, Any] = {"instance_id": iid}
        for arm in _ARMS:
            item[arm] = _per_task_arm(arm, entry.get(arm) or [])
        out.append(item)
    return out


def _per_task_arm(arm: str, pairs: List[Any]) -> Dict[str, Any]:
    """_per_task 单轮聚合（pairs 为 (agent, panel) 对；base 的 panel 空）。"""
    agents = [a for a, _ in pairs]
    runs = len(agents)
    resolved = sum(1 for a in agents if a.get("resolved") is True)

    def _avg(value: float) -> float:
        return round(value / runs, 3) if runs else 0.0

    sub: Dict[str, Any] = {
        "runs": runs,
        "resolved": resolved,
        "success_rate": round(resolved / runs, 4) if runs else None,
        "avg_total_tokens": _avg(float(sum(
            _num(a.get("total_tokens")) for a in agents))),
        "avg_llm_steps": _avg(float(sum(
            _num(a.get("llm_steps")) for a in agents))),
        "avg_tool_steps": _avg(float(sum(
            _num(a.get("tool_steps")) for a in agents))),
        "avg_wall_duration_s": _avg(sum(
            _num_float(a.get("wall_duration_s")) for a in agents)),
    }
    if arm == "plugin":
        panels = [p for _, p in pairs]
        sub["avg_panel_saved_tokens"] = _avg(float(sum(
            _num(p.get("tokens_saved")) for p in panels)))
        sub["avg_panel_records"] = _avg(float(sum(
            _num(p.get("records")) for p in panels)))
    return sub


# ---------------------------------------------------------------------------
# 透传段（savings）
# ---------------------------------------------------------------------------

def _savings(metrics: Dict[str, Any]) -> Dict[str, Any]:
    comparison = metrics.get("comparison")
    comparison = comparison if isinstance(comparison, dict) else {}
    sanity = metrics.get("sanity")
    notes = sanity.get("notes") if isinstance(sanity, dict) else None
    return {
        "framework_real": comparison.get("framework_real"),
        "token-compressor_panel": comparison.get("token-compressor_panel"),
        "full_text": comparison.get("full_text"),
        "notes": list(notes or []),
    }


def _repeat(run_doc: Dict[str, Any],
            rows: List[Dict[str, Any]]) -> Dict[str, Any]:
    """n 从 run.json config 透传；n>1 时补每轮差值的均值/总体方差。

    n<=1 无均值/方差数据（单次运行）。n>1 口径：每轮差值 =
    Σ任务(base轮 total_tokens − plugin轮 total_tokens)（Agent框架
    数据口径的任务级差值）；mean 为 N 轮均值、variance 为总体方差
    （除 N）。
    """
    config = run_doc.get("config")
    n = config.get("repeat") if isinstance(config, dict) else None
    # 非 int（含旧 run 无 repeat 键的 None）原值透传回填，与旧版单轮
    # 行为对齐——老 run 经 resume/refresh 重渲染时 repeat 段不变形
    if not isinstance(n, int) or isinstance(n, bool) or n <= 1:
        return {"n": n, "variance": None, "note": "单次运行、无方差数据"}
    by_round: Dict[Optional[int], Dict[str, int]] = {}
    for r in rows:
        arm = str(r.get("arm") or "")
        if arm not in _ARMS:
            continue
        round_no = r.get("round")
        if isinstance(round_no, bool) or not isinstance(round_no, int):
            round_no = None
        agent = r.get("agent") if isinstance(r.get("agent"), dict) else {}
        per = by_round.setdefault(round_no, {"base": 0, "plugin": 0})
        per[arm] += _num(agent.get("total_tokens"))
    values = [v["base"] - v["plugin"] for v in by_round.values()]
    if not values:
        return {"n": n, "variance": None,
                "note": "多轮运行、无可用轮数据"}
    mean = sum(values) / float(len(values))
    variance = sum((x - mean) ** 2 for x in values) / len(values)
    return {
        "n": n,
        "mean": round(mean, 3),
        "variance": round(variance, 3),
        "note": "多轮运行：每轮差值=Σ任务(base轮tokens−plugin轮tokens)"
                "（Agent框架数据口径），mean 为 N 轮均值、variance 为"
                "总体方差",
    }
