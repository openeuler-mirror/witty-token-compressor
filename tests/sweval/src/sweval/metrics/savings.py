# Copyright (c) KylinSoft Co., Ltd. 2026.All rights reserved.
# sweval is licensed under MIT LICENSE.
# See LICENSE file for more details.

# -*- coding: utf-8 -*-
"""Agent框架数据 / 组件数据 / 全文节省率 + cost_per_resolved。

（M5 设计 §4 决策 3；报告层展示名见 report/console.py 与 markdown.py）

run 级唯一计算点（§4 决策：两轮 total_tokens 跨任务求和后再算；
任务级只放绝对量不算率，避免「比率的平均 ≠ 平均的比率」）。

- Agent框架数据（framework_real，主指标）：base/plugin/saved =
  base-plugin、rate = saved/base（小数）。两轮 total_tokens =
  input+output（缓存命中另列 cache_read_tokens，不入主指标，解读
  见警示 5）。
- 组件数据（component_panel）：插件自报的 tokens_saved（跨
  plugin 轮任务求和）；before/after 若 summary 不暴露则 null
  （不臆造反推）。rate 口径：before 可得 → Σsaved/Σbefore；否则
  用各任务 tokens_saved_percent 的 records 加权平均（条件均值近似）。
- rate 字段一律小数（0~1 区间，负值照实）；组件的
  tokens_saved_percent 保留插件自报的百分数原值——注意两字段
  量纲不同（×100 关系）。报告层统一按百分数两位小数展示。

- 全文节省率（full_text，需求二期问题二）：plugin 轮面板 saved
  （Σtokens_saved，启发式 token）/ plugin 轮实际消耗
  （Σtotal_tokens，真 BPE）——衡量「若无压缩，这轮会多花多少」
  的占比直觉。分母（插件轮实际 token 消耗）为 0 → null。

cost_per_resolved = 本 run token 总消耗（两轮 total_tokens 合计）/
resolved 任务数（两轮 resolved=True 条数合计）。分母 0 → null
（无解出任务时 0 会误导为零成本）。

口径警示（§4 五条 + 需求二期全文节省率一条，常驻落盘
metrics.sanity.notes 与 summary.savings.notes；报告「注」不再渲染，
用户要求删去）：
"""
from typing import Any, Dict, List, Optional

from ..component import registry as component_registry

# §4 口径警示（写进 metrics.json 脚注，常驻；报告层已不渲染）
FOOTNOTES = (
    "Agent框架数据与组件数据量纲不同：组件数据的差值分子是"
    "启发式token（heuristic-v1：CJK每字1，其余ceil(chars/4)），"
    "Agent框架数据的分母是真BPE，数值不可直接比较大小。",
    "before_chars 是 str::len() 即字节长度，非字符数。",
    "after>=before 的样本不入库（R1），组件数据的差值比例是条件"
    "均值，系统性偏高。",
    "均未计多轮历史重放放大效应。",
    "Agent框架数据两轮input混入provider端context cache命中差异（缓存"
    "命中另列cache_read_tokens不入主指标），压缩收益硬证据走stats库"
    "tokens_saved。",
    "全文节省率分子是启发式token（组件数据的差值），分母是真BPE"
    "（Agent框架数据口径的plugin轮total_tokens），混合量纲：只作占比"
    "直觉参考，不能与前两者直接比较。",
)


def framework_real(task_rows: List[Dict[str, Any]]) -> Dict[str, Any]:
    """Agent框架数据（主指标）：两轮 total_tokens 跨任务求和后计算。"""
    base = sum(int(r.get("total_tokens", 0))
               for r in task_rows if r.get("arm") == "base")
    plugin = sum(int(r.get("total_tokens", 0))
                 for r in task_rows if r.get("arm") == "plugin")
    saved = base - plugin
    rate = (saved / base) if base > 0 else 0.0
    return {
        "base_tokens": base,
        "plugin_tokens": plugin,
        "saved_tokens": saved,
        "rate": round(rate, 6),
    }


def component_panel(task_rows: List[Dict[str, Any]]) -> Dict[str, Any]:
    """组件数据：plugin 轮各任务 panel 求和（run 级）。

    P2.5：panel 取数遍历组件注册表（键 = 组件 name；plugins.<name>.
    panel 子段键为 §3.4 冻结契约）；输出键名不变（comparison.
    token-compressor_panel，消费方 analyze / markdown / aggregate /
    sanity）。单组件时与硬编码取 plugins.组件name.panel 等价。
    """
    panels = []
    for r in task_rows:
        if r.get("arm") != "plugin":
            continue
        plugins = r.get("plugins", {})
        for name in component_registry.COMPONENTS:
            panels.append(plugins.get(name, {}).get("panel", {}))
    saved = 0
    before_sum, before_seen = 0, False
    after_sum, after_seen = 0, False
    for p in panels:
        saved += int(p.get("tokens_saved") or 0)
        value = p.get("before_tokens")
        if isinstance(value, int):
            before_sum += value
            before_seen = True
        value = p.get("after_tokens")
        if isinstance(value, int):
            after_sum += value
            after_seen = True
    if before_seen and before_sum > 0:
        rate = saved / before_sum
    elif panels:
        # before 不可得 → percent 的 records 加权平均（小数化）
        records = sum(int(p.get("records") or 0) for p in panels)
        if records > 0:
            weighted = sum(
                int(p.get("records") or 0)
                * float(p.get("tokens_saved_percent") or 0.0)
                for p in panels)
            rate = weighted / records / 100.0
        else:
            rate = 0.0
    else:
        rate = 0.0
    return {
        "before_tokens": before_sum if before_seen else None,
        "after_tokens": after_sum if after_seen else None,
        "saved_tokens": saved,
        "rate": round(rate, 6),
    }


def full_text_savings(task_rows: List[Dict[str, Any]]) -> Dict[str, Any]:
    """全文节省率（需求二期问题二）：面板 saved / 插件轮实际消耗。

    saved = plugin 轮面板 Σtokens_saved（启发式 token）；plugin_tokens
    = plugin 轮 Σtotal_tokens（真 BPE，agent usage 实测）。rate =
    saved/plugin_tokens；分母 0 → None（无消耗时比率为 0/0 无意义）。

    P2.5：panel 取数同 component_panel 遍历组件注册表
    （plugins.<name>.panel 冻结契约键），单组件时与硬编码取法等价。
    """
    saved = 0
    plugin_total = 0
    for row in task_rows:
        if row.get("arm") != "plugin":
            continue
        plugin_total += int(row.get("total_tokens", 0))
        plugins = row.get("plugins", {})
        for name in component_registry.COMPONENTS:
            panel = plugins.get(name, {}).get("panel", {})
            saved += int(panel.get("tokens_saved") or 0)
    return {
        "saved_tokens": saved,
        "plugin_tokens": plugin_total,
        "rate": round(saved / plugin_total, 6) if plugin_total > 0 else None,
    }


def cost_per_resolved(task_rows: List[Dict[str, Any]]) -> Optional[float]:
    """本 run token 总消耗（两轮合计）/ resolved 条数（两轮合计）。

    resolved 为三态（True/False/None）；None（评测未跑/失败）不计入。
    分母 0 → None。
    """
    resolved = sum(1 for r in task_rows if r.get("resolved") is True)
    total = sum(int(r.get("total_tokens", 0)) for r in task_rows)
    if resolved <= 0:
        return None
    return round(total / resolved, 3)
