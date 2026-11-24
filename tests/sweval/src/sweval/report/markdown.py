# Copyright (c) KylinSoft Co., Ltd. 2026.All rights reserved.
# sweval is licensed under MIT LICENSE.
# See LICENSE file for more details.

# -*- coding: utf-8 -*-
"""M6 §6 summary.md 渲染：单文件、无外部依赖，固定小节。

渲染层不做任何计算（验收 §7）：数字全部原样取自 summary.json——
md 中每个数字都能在 summary.json 里找到同值字段。具体约定：
- 比例（rate/success_rate）展示为百分数、保留两位小数（数据层仍为
  小数原值，展示换算 ×100 与终端 console 口径一致）
- None / 缺键渲染为 null；注列表的序号是枚举序号非数据数字
- 门槛行的判定取 summary.gate.reasons 的原因码（查表，非重算）

口径命名（与终端统一总结块一致）：「Agent框架数据」（原框架实测）、
「组件数据」（原面板折算，全文节省率并入其表）、「差值」（原
节省）；base/plugin 一律带「轮」（旧 bandit 术语已废弃）；不出现
①②③ 等特殊字符；
不渲染 warnings（用户要求，sanity 校验仍存 metrics.json）。

小节顺序（§6 + 需求二期问题二）：结论一行 → 门槛表 → Agent框架数据
→ 组件数据 → 注 → 能力与步数表 →
cost_per_resolved → 状态分布 → 分任务明细 → 指纹摘要 → repeat 说明。

多轮实验（repeat>1，模板经需求方审核）：能力与步数表补每轮差值
均值/方差行，分任务明细换「逐轮明细 + 分任务聚合」两表，repeat
说明补 mean/variance；其余小节照旧。n==1 亦走本口径（用户确认，
不再维持旧版逐字不变约束）。
"""
from typing import Any, Dict, List

from ..runner.state import ALL_STATES
from . import console as console_mod

_ARMS = ("base", "plugin")
_ARM_LABELS = {"base": "base轮", "plugin": "插件轮"}


def _fmt(value: Any) -> str:
    """None → null；其余 str() 原样（数字不做任何换算）。"""
    return "null" if value is None else str(value)


def _pct(value: Any) -> str:
    """比例 → 百分数（两位小数），口径同终端 console._pct。"""
    return console_mod._pct(value)


def _is_multi(summary: Dict[str, Any]) -> bool:
    """repeat.n > 1 → 多轮模板（repeat 段缺失/非法按单轮）。"""
    repeat = summary.get("repeat") \
        if isinstance(summary.get("repeat"), dict) else {}
    n = repeat.get("n")
    return isinstance(n, int) and not isinstance(n, bool) and n > 1


def render(summary: Dict[str, Any]) -> str:
    """summary dict → summary.md 全文（str，行结尾统一 \\n）。

    多轮分流：_is_multi 决定能力/任务两节走多轮模板，其余小节共用。
    """
    multi = _is_multi(summary)
    lines: List[str] = []
    _title(summary, lines)
    _gate_section(summary, lines)
    _agent_data_section(summary, lines)
    _component_section(summary, lines)
    _notes_section(summary, lines)
    _arms_section(summary, lines)
    _cost_section(summary, lines)
    _states_section(summary, lines)
    if multi:
        _tasks_rounds_section(summary, lines)
        _tasks_agg_section(summary, lines)
    else:
        _tasks_section(summary, lines)
    _fingerprint_section(summary, lines)
    _repeat_section(summary, lines)
    return "\n".join(lines) + "\n"


def _title(summary: Dict[str, Any], lines: List[str]) -> None:
    gate = summary.get("gate") if isinstance(summary.get("gate"), dict) else {}
    lines.append("# sweval run 报告：%s" % _fmt(summary.get("run_id")))
    lines.append("")
    lines.append("Agent框架：%s" % _fmt(summary.get("agent")))
    lines.append("")
    if gate.get("passed"):
        lines.append("结论：门槛通过（3 否决项均未命中）。")
    else:
        lines.append("结论：门槛未通过，原因码：%s。"
                     % "、".join(gate.get("reasons") or []))
    lines.append("")


def _gate_section(summary: Dict[str, Any], lines: List[str]) -> None:
    gate = summary.get("gate") if isinstance(summary.get("gate"), dict) else {}
    arms = summary.get("arms") if isinstance(summary.get("arms"), dict) else {}
    base = arms.get("base") if isinstance(arms.get("base"), dict) else {}
    plugin = arms.get("plugin") if isinstance(arms.get("plugin"), dict) else {}
    reasons = set(gate.get("reasons") or [])
    base_r = _fmt(base.get("resolved"))
    plugin_r = _fmt(plugin.get("resolved"))
    if "plugin_resolved_lt_base" in reasons:
        cap = "否决（plugin resolved=%s < base resolved=%s）" % (plugin_r, base_r)
    else:
        cap = "通过（plugin resolved=%s >= base resolved=%s）" % (plugin_r, base_r)
    if "run_invalid" in reasons:
        run_row = "否决（valid=%s）" % _fmt(summary.get("valid"))
    else:
        run_row = "通过（valid=%s）" % _fmt(summary.get("valid"))
    missing = summary.get("fingerprint_missing") or []
    if missing:
        fp_row = "否决（缺项清单见指纹摘要）"
    else:
        fp_row = "通过（无缺项）"
    lines.append("## 门槛判定")
    lines.append("")
    lines.append("| 门槛 | 结果 |")
    lines.append("|---|---|")
    lines.append("| 能力不退化 | %s |" % cap)
    lines.append("| run 有效 | %s |" % run_row)
    lines.append("| 指纹完整 | %s |" % fp_row)
    lines.append("")


def _agent_data_section(summary: Dict[str, Any], lines: List[str]) -> None:
    """Agent框架数据（原「框架实测」）：token 消耗与差值/差值比例。"""
    savings = summary.get("savings") if isinstance(
        summary.get("savings"), dict) else {}
    fr = savings.get("framework_real") if isinstance(
        savings.get("framework_real"), dict) else {}
    lines.append("## Agent框架数据（token 消耗，单位：tokens）")
    lines.append("")
    lines.append("| 项目 | 值 |")
    lines.append("|---|---|")
    lines.append("| base轮token消耗 | %s |" % _fmt(fr.get("base_tokens")))
    lines.append("| plugin轮token消耗 | %s |" % _fmt(fr.get("plugin_tokens")))
    lines.append("| 差值(base轮-plugin轮) | %s |" % _fmt(fr.get("saved_tokens")))
    lines.append("| 差值比例(差值/base轮) | %s |" % _pct(fr.get("rate")))
    lines.append("")


def _component_section(summary: Dict[str, Any], lines: List[str]) -> None:
    """组件数据（原「面板折算」，全文节省率并入本表）。"""
    savings = summary.get("savings") if isinstance(
        summary.get("savings"), dict) else {}
    tp = savings.get("token-compressor_panel") if isinstance(
        savings.get("token-compressor_panel"), dict) else {}
    ft = savings.get("full_text") if isinstance(
        savings.get("full_text"), dict) else {}
    lines.append("## 组件数据（单位：tokens）")
    lines.append("")
    lines.append("| 项目 | 值 |")
    lines.append("|---|---|")
    lines.append("| 压缩前tokens(before) | %s |" % _fmt(tp.get("before_tokens")))
    lines.append("| 压缩后tokens(after) | %s |" % _fmt(tp.get("after_tokens")))
    lines.append("| 差值(before-after) | %s |" % _fmt(tp.get("saved_tokens")))
    lines.append("| 差值比例(差值/before) | %s |" % _pct(tp.get("rate")))
    lines.append("| 全文节省率(差值/plugin轮实际消耗) | %s |"
                 % _pct(ft.get("rate")))
    lines.append("")


def _notes_section(summary: Dict[str, Any], lines: List[str]) -> None:
    """口径注（与终端统一总结块同源 console.build_notes，普通数字编号）。"""
    lines.append("## 注")
    lines.append("")
    for idx, note in enumerate(console_mod.build_notes(summary), 1):
        lines.append("%d. %s" % (idx, note))
    lines.append("")


def _arms_section(summary: Dict[str, Any], lines: List[str]) -> None:
    """能力与步数（n==1 与多轮同构：均值口径，n==1 即单次原值）。

    数字全部取自 summary.json arms 段（含 runs/success_rate/avg_* 与
    总量字段），渲染层不做计算；多轮额外补「每轮差值」均值/方差行
    （repeat 段，n==1 无该数据 → 不输出）。
    """
    arms = summary.get("arms") if isinstance(summary.get("arms"), dict) else {}
    repeat = summary.get("repeat") \
        if isinstance(summary.get("repeat"), dict) else {}
    rows = (
        ("tasks", "任务数（unique 任务）", None),
        ("runs", "执行次数（runs）", None),
        ("resolved", "resolved", None),
        ("unresolved", "unresolved", None),
        ("success_rate", "成功率（resolved/runs）", _pct),
        ("total_tokens", "总 tokens", None),
        ("avg_tokens_per_run", "平均 tokens/次", None),
        ("llm_steps", "总 llm_steps", None),
        ("avg_llm_steps", "平均 llm_steps/次", None),
        ("tool_steps", "总 tool_steps", None),
        ("avg_tool_steps", "平均 tool_steps/次", None),
        ("wall_duration_s", "总耗时（秒）", None),
        ("avg_wall_duration_s", "平均耗时/次（秒）", None),
        ("cost_per_resolved", "cost_per_resolved（轮消耗/resolved 数）", None),
    )
    lines.append("## 能力与步数（base轮 / 插件轮，repeat=%s）"
                 % _fmt(repeat.get("n")))
    lines.append("")
    lines.append("| 指标 | base轮 | 插件轮 |")
    lines.append("|---|---|---|")
    for key, label, fmt in rows:
        render = fmt if fmt else _fmt
        values = []
        for arm in _ARMS:
            sub = arms.get(arm) if isinstance(arms.get(arm), dict) else {}
            values.append(render(sub.get(key)))
        lines.append("| %s | %s | %s |" % (label, values[0], values[1]))
    lines.append("")
    if _is_multi(summary):
        lines.append("每轮差值（Agent框架数据口径）：mean=%s、variance=%s"
                     "（每轮差值=Σ任务 base轮−plugin轮 tokens，口径见 "
                     "repeat 说明）"
                     % (_fmt(repeat.get("mean")), _fmt(repeat.get("variance"))))
        lines.append("")


def _cost_section(summary: Dict[str, Any], lines: List[str]) -> None:
    lines.append("## cost_per_resolved（run 级，两轮合计口径）")
    lines.append("")
    lines.append("cost_per_resolved = %s"
                 % _fmt(summary.get("cost_per_resolved")))
    lines.append("")


def _states_section(summary: Dict[str, Any], lines: List[str]) -> None:
    """状态分布：base轮/插件轮 + 两轮合计行（合计为展示层求和）。"""
    states = summary.get("states") if isinstance(
        summary.get("states"), dict) else {}
    subs = {}
    for arm in _ARMS:
        value = states.get(arm)
        subs[arm] = value if isinstance(value, dict) else {}
    keys = list(ALL_STATES)
    for arm in _ARMS:
        for key in subs[arm]:
            if key not in keys:
                keys.append(key)
    lines.append("## 状态分布（两轮）")
    lines.append("")
    lines.append("| 轮 | %s |" % " | ".join(keys))
    lines.append("|---%s|" % ("|---" * len(keys)))
    for arm in _ARMS:
        lines.append("| %s | %s |" % (
            _ARM_LABELS.get(arm, arm),
            " | ".join(_fmt(subs[arm].get(key)) for key in keys)))
    lines.append("| 两轮合计 | %s |" % " | ".join(
        _sum_states(subs, key) for key in keys))
    lines.append("")


def _sum_states(subs: Dict[str, Any], key: str) -> str:
    """两轮合计单元格：两轮均无该状态 → null（与上两行 null 口径一致）。"""
    values = [subs[arm].get(key) for arm in _ARMS]
    if all(v is None for v in values):
        return "null"
    return str(sum(int(v or 0) for v in values))


def _tasks_section(summary: Dict[str, Any], lines: List[str]) -> None:
    """分任务明细（需求二期问题二：任务级只放绝对量，不算率）。"""
    tasks = summary.get("tasks")
    lines.append("## 分任务明细")
    lines.append("")
    if not isinstance(tasks, list) or not tasks:
        lines.append("无")
        lines.append("")
        return
    lines.append("| 任务 | 轮 | state | resolved | tokens | llm | tool | "
                 "耗时(s) | patch | panel_saved | panel_records |")
    lines.append("|---|---|---|---|---|---|---|---|---|---|---|")
    for task in tasks:
        if not isinstance(task, dict):
            continue
        iid = _fmt(task.get("instance_id"))
        for arm in _ARMS:
            sub = task.get(arm)
            sub = sub if isinstance(sub, dict) else {}
            panel_saved = _fmt(sub.get("panel_saved_tokens")) \
                if arm == "plugin" else "-"
            panel_records = _fmt(sub.get("panel_records")) \
                if arm == "plugin" else "-"
            lines.append(
                "| %s | %s | %s | %s | %s | %s | %s | %s | %s | %s | %s |" % (
                    iid, _ARM_LABELS.get(arm, arm),
                    _fmt(sub.get("state")), _fmt(sub.get("resolved")),
                    _fmt(sub.get("total_tokens")), _fmt(sub.get("llm_steps")),
                    _fmt(sub.get("tool_steps")),
                    _fmt(sub.get("wall_duration_s")),
                    _fmt(sub.get("has_patch")),
                    panel_saved, panel_records))
    lines.append("")


def _tasks_rounds_section(summary: Dict[str, Any],
                          lines: List[str]) -> None:
    """分任务逐轮明细（多轮模板）：每任务每轮 base/plugin 两行。

    列沿用单轮分任务明细（绝对量口径），加「轮次」列区分第几轮；
    组件压缩即 plugin 行的 panel_saved / panel_records。
    """
    tasks = summary.get("tasks")
    lines.append("## 分任务逐轮明细")
    lines.append("")
    if not isinstance(tasks, list) or not tasks:
        lines.append("无")
        lines.append("")
        return
    lines.append("| 任务 | 轮次 | 轮 | state | resolved | tokens | llm | "
                 "tool | 耗时(s) | patch | panel_saved | panel_records |")
    lines.append("|---|---|---|---|---|---|---|---|---|---|---|---|")
    for task in tasks:
        if not isinstance(task, dict):
            continue
        iid = _fmt(task.get("instance_id"))
        round_no = _fmt(task.get("round"))
        for arm in _ARMS:
            sub = task.get(arm)
            sub = sub if isinstance(sub, dict) else {}
            panel_saved = _fmt(sub.get("panel_saved_tokens")) \
                if arm == "plugin" else "-"
            panel_records = _fmt(sub.get("panel_records")) \
                if arm == "plugin" else "-"
            lines.append(
                "| %s | %s | %s | %s | %s | %s | %s | %s | %s | %s | "
                "%s | %s |" % (
                    iid, round_no, _ARM_LABELS.get(arm, arm),
                    _fmt(sub.get("state")), _fmt(sub.get("resolved")),
                    _fmt(sub.get("total_tokens")), _fmt(sub.get("llm_steps")),
                    _fmt(sub.get("tool_steps")),
                    _fmt(sub.get("wall_duration_s")),
                    _fmt(sub.get("has_patch")),
                    panel_saved, panel_records))
    lines.append("")


def _tasks_agg_section(summary: Dict[str, Any],
                       lines: List[str]) -> None:
    """分任务聚合（多轮模板）：每任务跨轮成功率与均值（per_task 段）。

    与逐轮明细分工：明细给绝对量、聚合给率与均值；panel 均值列仅
    plugin 行有值（base 行记 -）。
    """
    per_task = summary.get("per_task")
    lines.append("## 分任务聚合")
    lines.append("")
    if not isinstance(per_task, list) or not per_task:
        lines.append("无")
        lines.append("")
        return
    lines.append("| 任务 | 轮 | runs | resolved | 成功率 | 平均 tokens | "
                 "平均 llm | 平均 tool | 平均耗时(s) | 平均 panel_saved | "
                 "平均 panel_records |")
    lines.append("|---|---|---|---|---|---|---|---|---|---|---|")
    for item in per_task:
        if not isinstance(item, dict):
            continue
        iid = _fmt(item.get("instance_id"))
        for arm in _ARMS:
            sub = item.get(arm)
            sub = sub if isinstance(sub, dict) else {}
            panel_saved = _fmt(sub.get("avg_panel_saved_tokens")) \
                if arm == "plugin" else "-"
            panel_records = _fmt(sub.get("avg_panel_records")) \
                if arm == "plugin" else "-"
            lines.append(
                "| %s | %s | %s | %s | %s | %s | %s | %s | %s | %s | "
                "%s |" % (
                    iid, _ARM_LABELS.get(arm, arm),
                    _fmt(sub.get("runs")), _fmt(sub.get("resolved")),
                    _pct(sub.get("success_rate")),
                    _fmt(sub.get("avg_total_tokens")),
                    _fmt(sub.get("avg_llm_steps")),
                    _fmt(sub.get("avg_tool_steps")),
                    _fmt(sub.get("avg_wall_duration_s")),
                    panel_saved, panel_records))
    lines.append("")


def _fingerprint_section(summary: Dict[str, Any], lines: List[str]) -> None:
    fp = summary.get("fingerprint") if isinstance(
        summary.get("fingerprint"), dict) else {}

    def pick(*keys: str) -> Any:
        value: Any = fp
        for key in keys:
            value = value.get(key) if isinstance(value, dict) else None
        return value

    rows = (
        ("model", ("model",)),
        ("opencode.version_output", ("opencode", "version_output")),
        ("opencode.package_version", ("opencode", "package_version")),
        ("token-compressor.version_output",
         ("token-compressor", "version_output")),
        ("rtk.version_output", ("rtk", "version_output")),
        ("schema_version", ("schema_version",)),
        ("taskset_hash", ("taskset_hash",)),
        ("started_at", ("started_at",)),
        ("finished_at", ("finished_at",)),
    )
    lines.append("## 指纹摘要（完整指纹见 summary.json fingerprint 段）")
    lines.append("")
    lines.append("| 项 | 值 |")
    lines.append("|---|---|")
    for label, keys in rows:
        lines.append("| %s | %s |" % (label, _fmt(pick(*keys))))
    missing = summary.get("fingerprint_missing") or []
    lines.append("")
    lines.append("缺项（fingerprint_missing）：%s"
                 % ("、".join(missing) if missing else "无"))
    lines.append("")


def _repeat_section(summary: Dict[str, Any], lines: List[str]) -> None:
    repeat = summary.get("repeat") if isinstance(
        summary.get("repeat"), dict) else {}
    lines.append("## repeat")
    lines.append("")
    lines.append("n = %s（%s）" % (_fmt(repeat.get("n")),
                                  _fmt(repeat.get("note"))))
    # 多轮：补每轮差值均值/总体方差（n==1 无该两键 → 不输出）
    if repeat.get("mean") is not None or repeat.get("variance") is not None:
        lines.append("mean = %s（每轮差值均值，Agent框架数据口径）"
                     % _fmt(repeat.get("mean")))
        lines.append("variance = %s（每轮差值总体方差）"
                     % _fmt(repeat.get("variance")))
    lines.append("")
