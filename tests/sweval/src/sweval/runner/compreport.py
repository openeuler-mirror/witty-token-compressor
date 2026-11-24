# Copyright (c) KylinSoft Co., Ltd. 2026.All rights reserved.
# sweval is licensed under MIT LICENSE.
# See LICENSE file for more details.

# -*- coding: utf-8 -*-
"""压缩信息汇总（问题五-B）：插件轮结束落 compression-report.md。

时机（task_loop M5 采集之后、收尾 reset 清库之前）：
- stats.db 单表会被收尾 reset 的 stats clear 清空——必须先读
  （组件库合并同一铁律：合并先于 reset）；
- context.json 由 start_run 尾部 agent 框架 export 导出（成败都导），
  此处已就位；
- 插件日志由 component.collect_all 切分到 arm_dir。

P2.4 数据分层：stats.db / 插件日志 / 总览 json 三路读取
（sqlite 只读打开、列交集取数、事件计数、开关解析）原句已搬至
component 包（report_data，含各数据源位置与降级语义），本层只剩
渲染——渲染代码视作通用模板，数据源展示名（插件日志文件名 /
总览文件名）由行数据携带（log_display / summary_display），渲染
段无产品名（§5.2 行 dict schema 与渲染键一致，组件侧固定）。
context.json 的解析属 agent 私有格式，经 adapter.read_call_map
（P0.1，agent/context.py）。

落点：<arm_dir>/compression-report.md（与 context.json 平级，用户指定）。

展示规则（用户锚点 2500）：压缩前原文超 2500 字符不在 md 展示（只记
长度）；压缩后文本超 2500 字符截断展示。文本块 fence 长度取
max(3, 文本内最长反引号串 + 1)，防 payload 自带 ``` 撕裂代码块。

空值不渲染（用户锚点「恒为 NULL 的行去掉，不要提及」）：值为
NULL 的列/段不输出任何占位行，有值才展示——mode 多数写入路径
不填；归因列（agent_id / source_pid / session_id / tool_use_id）
按行实值渲染；文本列 text / output 两代 seam 命名双列兜底。故
多数行只渲染 operation/数量/文本对照等实有信息，报告不为空值
留痕。

全部 best-effort：任一数据源失败对应段降级标注，不影响 run 结果与
既有产物；整体异常由 task_loop 捕获仅 WARN。

依赖：仅 python 标准库（零第三方依赖约束内）。
"""
import json
import logging
import re
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from ..component import registry as component_registry
from ..core import atomic

# 展示阈值（用户锚点）：压缩前原文超此长不展示；压缩后文本超此长截断
_MAX_TEXT_CHARS = 2500
# 单行元数据字段截断（applied_operations 等可能是一长串 JSON）
_META_CHARS = 200
# tool 调用同消息前导文本（上下文线索）截断
_LEAD_CHARS = 600

_CONTEXT_NAME = "context.json"
_REPORT_NAME = "compression-report.md"


# ---------------------------------------------------------------------------
# 入口
# ---------------------------------------------------------------------------

def write_report(arm_dir: Path, run_id: str, instance_id: str,
                 logger: Optional[logging.Logger] = None,
                 adapter: Any = None
                 ) -> Optional[Path]:
    """采集行数据 → <arm_dir>/compression-report.md；返回落盘路径。

    行数据（三路）经组件 report_data 接口（读取代码在 component 包；
    本层只读不写库）；无压缩记录时也落一份「无记录」报告（每个
    插件轮任务都有确定产物，验收可判）。

    adapter（AgentAdapter，P0.1 解耦改造起必传）：context.json 的
    解析属于 agent 私有格式，经 adapter.read_call_map 取映射；
    None（或框架无此能力）→ 报告标注「上下文映射不可得」。
    """
    arm_dir = Path(arm_dir)

    # P2.4：三路行数据经组件接口（原为逐路 sqlite/文件读取，原句
    # 搬至 component/token_compressor）。首个非 None 即用——当前单
    # 组件，行为与旧版逐路读取等价（各路降级语义在组件内不变）；多组件
    # 各有数据源时的合并语义届时再定（绞杀式不预做设计）。无组件
    # 贡献时按空数据渲染（各段自行降级标注）。
    data: Dict[str, Any] = {}
    for component in component_registry.COMPONENTS.values():
        got = component.report_data(arm_dir)
        if got is not None:
            data = got
            break

    rows = data.get("rows") or []
    stats_status = data.get("stats_status") or ""
    summary = data.get("summary")
    log_counts = data.get("log_counts") or {}
    log_status = data.get("log_status") or ""
    log_switches = data.get("log_switches") or {}
    log_display = data.get("log_display") or ""
    summary_display = data.get("summary_display") or ""

    if adapter is not None:
        call_map = adapter.read_call_map(arm_dir / _CONTEXT_NAME)
    else:
        call_map = None

    text = _render(run_id, instance_id, rows, stats_status, call_map,
                   summary, log_counts, log_status,
                   log_switches, log_display, summary_display)
    path = arm_dir / _REPORT_NAME
    atomic.write_text(path, text)
    if logger is not None:
        logger.info("[%s/plugin] 压缩信息汇总落盘：%s（%d 条记录）",
                    instance_id, path, len(rows))
    return path


# ---------------------------------------------------------------------------
# 渲染
# ---------------------------------------------------------------------------

def _fence(text: str) -> str:
    """fence 长度 = max(3, 文本内最长反引号串 + 1)，防自撕裂。"""
    longest = 0
    for run in re.findall(r"`+", text):
        longest = max(longest, len(run))
    return "`" * max(3, longest + 1)


def _pct(before: Any, after: Any) -> str:
    """节省率：缺数据/分母 0 → —。"""
    if (isinstance(before, (int, float)) and isinstance(after, (int, float))
            and before):
        return "%.1f%%" % ((before - after) * 100.0 / before)
    return "—"


def _meta(value: Any) -> str:
    """单行元数据：None → —；超长截断。"""
    if value is None:
        return "—"
    text = value if isinstance(value, str) else json.dumps(
        value, ensure_ascii=False)
    if len(text) > _META_CHARS:
        return "%s……（共 %d 字符，截断）" % (text[:_META_CHARS], len(text))
    return text


def _code_block(text: str) -> str:
    fence = _fence(text)
    return "%s\n%s\n%s" % (fence, text, fence)


def _text_section(title: str, text: Optional[str], source: str,
                  original: bool) -> List[str]:
    """压缩前/后文本段。original=True：超长不展示；否则超长截断。"""
    lines = ["#### %s" % title]
    if text is None:
        lines.append("（%s：不可得）" % source)
        return lines
    if not text:
        lines.append("（%s：空文本，0 字符）" % source)
        return lines
    if original and len(text) > _MAX_TEXT_CHARS:
        lines.append("原文 %d 字符，超过 %d 字符——不在本文件展示"
                     "（来源：%s）" % (len(text), _MAX_TEXT_CHARS, source))
        return lines
    if len(text) > _MAX_TEXT_CHARS:
        shown = text[:_MAX_TEXT_CHARS]
        lines.append("（来源：%s；共 %d 字符，超过 %d 字符，截断展示前 "
                     "%d 字符）" % (source, len(text), _MAX_TEXT_CHARS,
                                    _MAX_TEXT_CHARS))
        lines.append(_code_block(shown))
        return lines
    lines.append("（来源：%s；%d 字符）" % (source, len(text)))
    lines.append(_code_block(text))
    return lines


def _row_value(row: Dict[str, Any], key: str) -> Any:
    value = row.get(key)
    if value is not None:
        return value
    # 双列兜底：text 与 output 两代 seam 命名
    fallback = key.replace("_text", "_output")
    if fallback != key:
        return row.get(fallback)
    return None


def _render(run_id: str, instance_id: str,
            rows: List[Dict[str, Any]], stats_status: str,
            call_map: Optional[Dict[str, Dict[str, Any]]],
            summary: Optional[Dict[str, Any]],
            log_counts: Dict[str, int], log_status: str,
            log_switches: Dict[str, bool],
            log_display: str, summary_display: str) -> str:
    out = []  # type: List[str]
    now = datetime.now().astimezone().strftime("%Y-%m-%d %H:%M:%S")
    out.append("# 压缩信息汇总（插件轮）")
    out.append("")
    out.append("- run：`%s`" % run_id)
    out.append("- 任务：`%s`" % instance_id)
    out.append("- 生成时间：%s（本地时区）" % now)
    out.append("- 落点：与 context.json 平级（`%s`）" % _REPORT_NAME)
    out.append("")

    # ---- 总览 --------------------------------------------------------------
    out.append("## 一、总览")
    out.append("")
    out.extend(_render_summary(rows, summary, summary_display))
    out.append("")

    # ---- 明细 --------------------------------------------------------------
    out.append("## 二、压缩记录明细（%d 条）" % len(rows))
    out.append("")
    if not rows:
        out.append("无压缩记录（%s）。" % (stats_status or "stats 表为空"))
        out.append("")
    for n, row in enumerate(rows, 1):
        out.extend(_render_record(n, row, call_map))
        out.append("")

    # ---- 插件日志摘要 -------------------------------------------------------
    out.append("## 三、插件日志摘要（%s）" % log_display)
    out.append("")
    if log_status:
        out.append("（%s）" % log_status)
        out.append("")
    else:
        if log_switches:
            flags = "、".join(
                "%s %s" % (k.replace("_compression", ""),
                           "开" if v else "关")
                for k, v in log_switches.items())
            out.append("算法开关（step 0 options）：%s" % flags)
            out.append("")
        out.append("| 事件 | 次数 |")
        out.append("| --- | ---: |")
        for label, count in log_counts.items():
            out.append("| %s | %d |" % (label, count))
        out.append("")

    # ---- 说明 --------------------------------------------------------------
    out.append("## 四、说明")
    out.append("")
    out.append("- 压缩前原文超过 %d 字符的记录不在本文件展示（只记长度）；"
               "压缩后文本超过 %d 字符截断展示；" % (_MAX_TEXT_CHARS,
                                                    _MAX_TEXT_CHARS))
    out.append("- 本文件在任务收尾清库之前实时采集（组件库合并同"
               "铁律：合并/汇总先于 reset），数字即当轮数据；")
    out.append("- 压缩时所在 agent 轮的完整上下文（模型看到的全部消息）"
               "见同目录 context.json，按各记录的 callID / 消息 ID 检索；")
    out.append("- 本文件为只读采集产物，可随 `sweval gc --run-id` 一并"
               "删除。")
    out.append("")
    return "\n".join(out) + "\n"


def _render_summary(rows: List[Dict[str, Any]],
                    summary: Optional[Dict[str, Any]],
                    summary_display: str) -> List[str]:
    """总览表：优先总览 json（展示名由行数据携带），缺则由 stats 行聚合。"""
    total = None  # type: Optional[Dict[str, Any]]
    source = ""
    if isinstance(summary, dict) and isinstance(summary.get("total"), dict):
        total = summary["total"]
        source = summary_display
    if total is None and rows:
        total = {
            "records": len(rows),
            "before_chars": sum(v for v in
                                (r.get("before_chars") for r in rows)
                                if isinstance(v, (int, float))),
            "after_chars": sum(v for v in
                               (r.get("after_chars") for r in rows)
                               if isinstance(v, (int, float))),
            "before_tokens": sum(v for v in
                                 (r.get("before_tokens") for r in rows)
                                 if isinstance(v, (int, float))),
            "after_tokens": sum(v for v in
                                (r.get("after_tokens") for r in rows)
                                if isinstance(v, (int, float))),
        }
        source = "stats 行聚合"
    if total is None:
        return ["（无总览数据：%s 缺失且无 stats 行）" % summary_display]
    lines = ["| 指标 | 数值 |", "| --- | ---: |"]
    lines.append("| 压缩记录 | %s |"
                 % _num(total.get("records", len(rows))))
    lines.append("| 压缩前（字符 / tokens） | %s / %s |"
                 % (_num(total.get("before_chars")),
                    _num(total.get("before_tokens"))))
    lines.append("| 压缩后（字符 / tokens） | %s / %s |"
                 % (_num(total.get("after_chars")),
                    _num(total.get("after_tokens"))))
    lines.append("| 节省率（字符 / tokens） | %s / %s |"
                 % (_pct(total.get("before_chars"),
                         total.get("after_chars")),
                    _pct(total.get("before_tokens"),
                         total.get("after_tokens"))))
    lines.append("")
    lines.append("（数据源：%s）" % source)
    return lines


def _num(value: Any) -> str:
    if isinstance(value, (int, float)):
        return "%d" % value
    return "—"


def _render_record(n: int, row: Dict[str, Any],
                   call_map: Optional[Dict[str, Dict[str, Any]]]
                   ) -> List[str]:
    """单条压缩记录：全部信息点 + agent 轮上下文 + 前后对照。"""
    lines = []  # type: List[str]
    rid = row.get("id")
    lines.append("### 记录 %d（stats id=%s）" % (n, rid if rid is not None
                                                 else "?"))
    lines.append("")
    lines.append("- 时间：%s" % _meta(row.get("timestamp")))
    lines.append("- 操作（operation）：%s" % _meta(row.get("operation")))

    # agent 轮上下文（context.json callID ↔ tool_use_id）
    call_id = row.get("tool_use_id")
    if call_id:
        call = (call_map or {}).get(call_id)
        if call is None:
            note = "context.json 映射不可得" if call_map is None \
                else "context.json 无此 callID"
            lines.append("- 工具调用（tool_use_id）：`%s`（%s）"
                         % (call_id, note))
        else:
            msg_no = call.get("msg_no")
            mid = call.get("message_id")
            where = "第 %s 条消息" % msg_no if msg_no else "消息未知"
            if mid:
                where += "（`%s`）" % mid
            lines.append("- 工具调用：`%s` %s——`%s`"
                         % (call.get("tool") or "?", where, call_id))
            inp = call.get("input")
            if inp:
                lines.append("- 调用入参：`%s`"
                             % _meta(inp).replace("\n", " ")[:_META_CHARS])
            lead = call.get("lead")
            if lead:
                if len(lead) > _LEAD_CHARS:
                    lead = lead[-_LEAD_CHARS:]
                    tag = "（同消息前导文本，超长取末 %d 字符）" % _LEAD_CHARS
                else:
                    tag = "（同消息前导文本）"
                lines.append("- 当轮上下文%s：" % tag)
                lines.append(_code_block(lead))

    lines.append("- 压缩前 → 后：字符 %s → %s（省 %s）；tokens %s → %s"
                 "（省 %s）"
                 % (_num(row.get("before_chars")),
                    _num(row.get("after_chars")),
                    _pct(row.get("before_chars"), row.get("after_chars")),
                    _num(row.get("before_tokens")),
                    _num(row.get("after_tokens")),
                    _pct(row.get("before_tokens"),
                         row.get("after_tokens"))))

    # 元数据列：mode 与归因列均「有值才渲染」（多数写入路径不填
    # 元数据——空列不输出占位行，缘由见模块 docstring）
    if row.get("mode") is not None:
        lines.append("- mode：%s" % _meta(row.get("mode")))
    if row.get("agent_id"):
        lines.append("- agent：`%s`" % row["agent_id"])
    if row.get("source_pid") is not None:
        lines.append("- source pid：%s" % _num(row.get("source_pid")))
    if row.get("session_id"):
        lines.append("- session：`%s`" % row["session_id"])

    lines.append("")

    # ---- 压缩前后对照 ------------------------------------------------------
    before_text, before_src = _resolve_before(row)
    lines.extend(_text_section("压缩前原文", before_text, before_src,
                               original=True))
    after_text, after_src = _resolve_after(row)
    lines.extend(_text_section("压缩后文本", after_text, after_src,
                               original=False))
    return lines


def _resolve_before(row: Dict[str, Any]) -> Tuple[Optional[str], str]:
    """压缩前原文：stats.before_text，兜底 before_output。

    返回 (text, source 说明)；text=None 表示不可得（来源说明带原因）。
    """
    text = _row_value(row, "before_text")
    if text is not None:
        return text, "stats.before_text"
    text = _row_value(row, "before_output")
    if text is not None:
        return text, "stats.before_output"
    return None, "stats 无 before 文本"


def _resolve_after(row: Dict[str, Any]) -> Tuple[Optional[str], str]:
    """压缩后文本：stats.after_text，兜底 after_output。"""
    text = _row_value(row, "after_text")
    if text is not None:
        return text, "stats.after_text"
    text = _row_value(row, "after_output")
    if text is not None:
        return text, "stats.after_output"
    return None, "stats 无 after 文本"
