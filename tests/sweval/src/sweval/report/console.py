# Copyright (c) KylinSoft Co., Ltd. 2026.All rights reserved.
# sweval is licensed under MIT LICENSE.
# See LICENSE file for more details.

# -*- coding: utf-8 -*-
"""终端统一总结渲染（run 结束自动输出 与 analyze 单 run 共用）。

两处输出口径完全一致（用户要求）：本模块只读 summary.json 摘要层
dict，渲染层不做计算——差值/差值比例等直接取 savings 段既有字段，
仅改展示名与格式：
- 比例一律百分数、保留两位小数（如 12.34%；数据层 rate 为小数）
- 「框架实测」→「Agent框架数据」，「面板折算」→「组件数据」，
  「全文节省率」并入组件数据表；「节省」→「差值」；
  base/plugin → base轮/插件轮（旧 bandit 术语已废弃）
- 表格用 + - | 字符绘制，按显示宽度补空格对齐（CJK 全角算 2 列，
  unicodedata.east_asian_width），不用 tab（tab 按 8 列跳位，中英
  混排必错位）
- 表下「注」用普通数字编号（无 ①②③ 等特殊字符），解释 Agent框架
  与全部二次计算口径；固定 6 条（用户要求删去比例显示说明与
  metrics.json sanity.notes 透传条目，数据层仍落盘；分任务表
  panel 列口径为用户要求补注）
- 不输出 warnings（用户要求去掉警告）
"""
import json
import unicodedata
from typing import Any, Dict, List, Sequence

from ..core import paths
from ..runner.state import ALL_STATES

_ARMS = ("base", "plugin")
_ARM_LABELS = {"base": "base轮", "plugin": "插件轮"}
_RUN_NAME = "run.json"


# ---------------------------------------------------------------------------
# 格式化 / 字符表 helper
# ---------------------------------------------------------------------------

def _fmt(value: Any) -> str:
    return "null" if value is None else str(value)


def _pct(value: Any) -> str:
    """比例 → 百分数字符串（两位小数，如 12.34%）。

    数据层 rate/success_rate 为 0~1 小数（负值照实）；None/非数值 →
    null。渲染层只做展示换算（×100），不改数据口径。
    """
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return "null"
    return "%.2f%%" % (value * 100.0)


def _width(text: str) -> int:
    """终端显示宽度：East Asian 全角/宽字符算 2 列，其余算 1 列。"""
    return sum(2 if unicodedata.east_asian_width(ch) in ("F", "W") else 1
               for ch in text)


def _pad(text: str, width: int) -> str:
    return text + " " * max(0, width - _width(text))


def render_table(headers: Sequence[Any],
                 rows: Sequence[Sequence[Any]]) -> List[str]:
    """字符表渲染：返回行文本列表（调用方逐行 print，便于测试）。

    列宽 = 该列各单元格显示宽度最大值；单元格左右各留 1 空格。
    """
    table = [[_fmt(c) for c in headers]]
    table += [[_fmt(c) for c in row] for row in rows]
    ncols = len(table[0])
    widths = [max(_width(r[i]) for r in table) for i in range(ncols)]
    border = "+" + "+".join("-" * (w + 2) for w in widths) + "+"
    out = [border,
           "| " + " | ".join(_pad(table[0][i], widths[i])
                             for i in range(ncols)) + " |",
           border]
    for r in table[1:]:
        out.append("| " + " | ".join(_pad(r[i], widths[i])
                                     for i in range(ncols)) + " |")
    out.append(border)
    return out


def _print_table(headers: Sequence[Any],
                 rows: Sequence[Sequence[Any]]) -> None:
    for line in render_table(headers, rows):
        print(line)


# ---------------------------------------------------------------------------
# summary.json 载入辅助（run 端内存态 / analyze 端文件共用）
# ---------------------------------------------------------------------------

def invalid_reason(run_id: str) -> str:
    """valid=false 的原因（run.json invalid_reason，不可读 → unknown）。"""
    try:
        with open(str(paths.run_dir(run_id) / _RUN_NAME),
                  encoding="utf-8") as fh:
            run_doc = json.load(fh)
    except (OSError, ValueError):
        return "unknown（run.json 不可读）"
    if not isinstance(run_doc, dict):
        return "unknown（run.json 不可读）"
    reason = run_doc.get("invalid_reason")
    return str(reason) if reason else "unknown（invalid_reason 缺失）"


def _sub(doc: Any, key: str) -> Dict[str, Any]:
    value = doc.get(key) if isinstance(doc, dict) else None
    return value if isinstance(value, dict) else {}


# ---------------------------------------------------------------------------
# 统一总结块
# ---------------------------------------------------------------------------

def render_summary(run_id: str, summary: Dict[str, Any]) -> None:
    """run 结束自动输出 与 analyze 单 run 的统一总结（逐字一致）。"""
    multi = _is_multi(summary)
    _print_header(run_id, summary, multi)
    print("")
    _print_token_section(summary)
    if multi:
        print("")
        _print_repeat_line(summary)
    print("")
    _print_arms_section(summary)
    print("")
    _print_states_section(summary)
    print("")
    _print_cost_per_resolved(summary)
    print("")
    if multi:
        _print_per_task(summary)
    else:
        _print_tasks(summary)
    print("")
    _print_fingerprint(summary)
    print("")
    _print_notes(summary)
    print("")
    print("报告: %s" % (paths.run_dir(run_id) / "summary.md"))


def _is_multi(summary: Dict[str, Any]) -> bool:
    """repeat.n > 1 → 多轮口径（段缺失/非法按单轮）。"""
    n = _sub(summary, "repeat").get("n")
    return isinstance(n, int) and not isinstance(n, bool) and n > 1


def _print_header(run_id: str, summary: Dict[str, Any],
                  multi: bool) -> None:
    gate = _sub(summary, "gate")
    verdict = "通过" if gate.get("passed") else "未通过"
    reasons = gate.get("reasons") or []
    gate_text = "%s（%s）" % (verdict, "、".join(reasons)) if reasons \
        else verdict
    valid = summary.get("valid")
    valid_text = "valid=%s" % valid
    if valid is not True:
        valid_text += "（%s）" % invalid_reason(run_id)
    print("run %s 总结（输入：summary.json 摘要层）" % run_id)
    print("Agent框架: %s    有效性: %s    门槛: %s"
          % (_fmt(summary.get("agent")), valid_text, gate_text))
    repeat = _sub(summary, "repeat")
    if multi:
        print("样本: 任务 %s，repeat=%s（每任务 base轮/插件轮 各重复 "
              "%s 次）" % (_fmt(summary.get("samples")),
                           _fmt(repeat.get("n")), _fmt(repeat.get("n"))))
    else:
        print("样本: 任务 %s，repeat=1（base轮 1 次、插件轮 1 次）"
              % _fmt(summary.get("samples")))


def _print_token_section(summary: Dict[str, Any]) -> None:
    """Token 消耗两张表：Agent框架数据 + 组件数据（含全文节省率）。"""
    savings = _sub(summary, "savings")
    fr = _sub(savings, "framework_real")
    tp = _sub(savings, "token-compressor_panel")
    ft = _sub(savings, "full_text")
    print("Token 消耗（单位：tokens）")
    print("")
    print("Agent框架数据")
    _print_table(
        ("项目", "值"),
        (("base轮token消耗", fr.get("base_tokens")),
         ("plugin轮token消耗", fr.get("plugin_tokens")),
         ("差值(base轮-plugin轮)", fr.get("saved_tokens")),
         ("差值比例(差值/base轮)", _pct(fr.get("rate")))))
    print("")
    print("组件数据")
    _print_table(
        ("项目", "值"),
        (("压缩前tokens(before)", tp.get("before_tokens")),
         ("压缩后tokens(after)", tp.get("after_tokens")),
         ("差值(before-after)", tp.get("saved_tokens")),
         ("差值比例(差值/before)", _pct(tp.get("rate"))),
         ("全文节省率(差值/plugin轮实际消耗)", _pct(ft.get("rate")))))


def _print_repeat_line(summary: Dict[str, Any]) -> None:
    repeat = _sub(summary, "repeat")
    print("每轮差值（Agent框架数据口径）: mean=%s  variance=%s"
          % (_fmt(repeat.get("mean")), _fmt(repeat.get("variance"))))


def _print_arms_section(summary: Dict[str, Any]) -> None:
    """能力与步数表：n==1 与多轮同构（每次均值口径，n==1 即单次值）。"""
    arms = _sub(summary, "arms")
    base = _sub(arms, "base")
    plugin = _sub(arms, "plugin")

    def row(label: str, key: str, fmt: Any = _fmt) -> List[Any]:
        return [label, fmt(base.get(key)), fmt(plugin.get(key))]

    print("能力与步数")
    _print_table(
        ("项目", "base轮", "插件轮"),
        (row("成功率(resolved/runs)", "success_rate", _pct),
         row("resolved", "resolved"),
         row("平均tokens/次", "avg_tokens_per_run"),
         row("平均llm步/次", "avg_llm_steps"),
         row("平均tool步/次", "avg_tool_steps"),
         row("平均耗时(秒)/次", "avg_wall_duration_s")))


def _print_states_section(summary: Dict[str, Any]) -> None:
    """状态分布表：base轮/插件轮/两轮合计（合计为展示层求和）。"""
    states = _sub(summary, "states")
    subs = {arm: _sub(states, arm) for arm in _ARMS}
    keys = list(ALL_STATES)
    for arm in _ARMS:
        for key in subs[arm]:
            if key not in keys:
                keys.append(key)
    rows = []
    for key in keys:
        values = [int(subs[arm].get(key) or 0) for arm in _ARMS]
        if not any(values):
            continue
        rows.append([key, values[0], values[1], values[0] + values[1]])
    print("状态分布")
    _print_table(("状态", "base轮", "插件轮", "两轮合计"), rows)


def _print_cost_per_resolved(summary: Dict[str, Any]) -> None:
    arms = _sub(summary, "arms")
    print("cost_per_resolved: run级=%s（base轮=%s，插件轮=%s）"
          % (_fmt(summary.get("cost_per_resolved")),
             _fmt(_sub(arms, "base").get("cost_per_resolved")),
             _fmt(_sub(arms, "plugin").get("cost_per_resolved"))))


def _print_per_task(summary: Dict[str, Any]) -> None:
    """分任务聚合表（多轮）：per_task 段均值口径，插件轮附面板均值。"""
    per_task = summary.get("per_task")
    if not isinstance(per_task, list) or not per_task:
        print("分任务聚合: 无")
        return
    print("分任务聚合（%d 个）" % len(per_task))
    rows = []
    for item in per_task:
        if not isinstance(item, dict):
            continue
        iid = _fmt(item.get("instance_id"))
        for arm in _ARMS:
            sub = _sub(item, arm)
            panel = ("%s / %s" % (_fmt(sub.get("avg_panel_saved_tokens")),
                                  _fmt(sub.get("avg_panel_records")))
                     ) if arm == "plugin" else "-"
            rows.append((iid, _ARM_LABELS[arm], sub.get("runs"),
                         sub.get("resolved"), _pct(sub.get("success_rate")),
                         sub.get("avg_total_tokens"),
                         sub.get("avg_llm_steps"), sub.get("avg_tool_steps"),
                         sub.get("avg_wall_duration_s"), panel))
    _print_table(("任务", "轮", "runs", "resolved", "成功率", "平均tokens",
                  "平均llm", "平均tool", "平均耗时(秒)",
                  "平均panel_saved/records"), rows)


def _print_tasks(summary: Dict[str, Any]) -> None:
    """分任务明细表（n==1）：tasks 段绝对量口径，插件轮附面板值。"""
    tasks = summary.get("tasks")
    if not isinstance(tasks, list) or not tasks:
        print("分任务明细: 无")
        return
    print("分任务明细（%d 个）" % len(tasks))
    rows = []
    for task in tasks:
        if not isinstance(task, dict):
            continue
        iid = _fmt(task.get("instance_id"))
        for arm in _ARMS:
            sub = task.get(arm)
            sub = sub if isinstance(sub, dict) else {}
            panel = ("%s / %s" % (_fmt(sub.get("panel_saved_tokens")),
                                  _fmt(sub.get("panel_records")))
                     ) if arm == "plugin" else "-"
            rows.append((iid, _ARM_LABELS[arm], sub.get("state"),
                         sub.get("resolved"), sub.get("total_tokens"),
                         sub.get("llm_steps"), sub.get("tool_steps"),
                         sub.get("wall_duration_s"), sub.get("has_patch"),
                         panel))
    _print_table(("任务", "轮", "state", "resolved", "tokens", "llm", "tool",
                  "耗时(秒)", "patch", "panel_saved/records"), rows)


def _print_fingerprint(summary: Dict[str, Any]) -> None:
    missing = summary.get("fingerprint_missing") or []
    if missing:
        print("指纹: 缺项 %s（完整指纹见 summary.json fingerprint 段）"
              % "、".join(str(m) for m in missing))
    else:
        print("指纹: 完整")


_NOTES = (
    "Agent框架数据：差值 = base轮token消耗 - plugin轮token消耗；"
    "差值比例 = 差值 / base轮token消耗。",
    "组件数据：差值 = 压缩前tokens(before) - 压缩后tokens(after)"
    "（逐条记录求和）；差值比例 = 差值 / before；全文节省率 = 差值 / "
    "plugin轮实际消耗。",
    "每轮差值 = 该轮全部任务的 (base轮tokens - plugin轮tokens) 之和；"
    "mean 为各轮均值，variance 为总体方差（仅 repeat>1 时有）。",
    "成功率 = resolved / runs；cost_per_resolved = 总token消耗 / "
    "resolved 数。",
    "分任务聚合表「平均panel_saved/records」列（仅插件轮有值，base轮"
    "为 -）：panel_saved 为该任务插件轮组件压缩节省的 tokens"
    "（Σtokens_saved，即组件数据差值的逐任务值），panel_records "
    "为压缩记录条数（每条对应一次压缩）；「平均」= 该任务各轮插件轮"
    "的均值（repeat=1 即单次原值）。分任务明细表「panel_saved/"
    "records」列为同一口径的单次值。",
)


def build_notes(summary: Dict[str, Any]) -> List[str]:
    """口径注列表（终端与 summary.md 共用）：首条为 Agent框架名，
    其后是 _NOTES 固定条目。summary.savings.notes（metrics.json
    sanity.notes）不再渲染（用户要求），数据层照常落盘。"""
    notes = ["Agent框架为 %s（取自 run 配置 config.agent 字段）。"
             % _fmt(summary.get("agent"))]
    notes.extend(_NOTES)
    return notes


def _print_notes(summary: Dict[str, Any]) -> None:
    print("注：")
    for idx, note in enumerate(build_notes(summary), 1):
        print("%d. %s" % (idx, note))
