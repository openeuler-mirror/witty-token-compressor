# Copyright (c) KylinSoft Co., Ltd. 2026.All rights reserved.
# sweval is licensed under MIT LICENSE.
# See LICENSE file for more details.

# -*- coding: utf-8 -*-
"""runner 状态分类与 run 有效性判定（M4 §5/§6，纯逻辑，零 IO）。

六态定义：
- resolved      评测通过（eval resolved=True）
- unresolved    有 patch 但评测未通过（resolved=False）
- no_patch      agent 正常跑完但产不出 patch
- timeout       agent 超时（R7：整轮预算耗尽）——不可与 error 混淆
- env_error     环境类故障（工具链/服务/接口/网络），结果不可信
- metrics_partial 主状态本应为 resolved/unresolved，但收尾步骤失败
                 （计数器读取失败），base_state 记原态（R14）

分类优先级（M4 §4/§5；「error 不得标 unresolved」）：
timeout > error_kind∈ENV_ERROR_KINDS > patch空(no_patch) > eval失败(env_error)
       > resolved / unresolved

注意：
- eval 自身超时/崩溃归 env_error 而非 timeout（M4 §4 明示，优先于 §5 表）。
- error_kind == "unknown"（agent 兜底）不在 ENV_ERROR_KINDS，走 patch/eval
  自然路径，避免一票否决把可判定结果埋掉。
"""
from typing import Any, Dict, Iterable, List, Optional, Sequence, Tuple

# ---------------------------------------------------------------------------
# 状态常量
# ---------------------------------------------------------------------------
STATE_RESOLVED = "resolved"
STATE_UNRESOLVED = "unresolved"
STATE_NO_PATCH = "no_patch"
STATE_TIMEOUT = "timeout"
STATE_ENV_ERROR = "env_error"
STATE_METRICS_PARTIAL = "metrics_partial"

ALL_STATES = (STATE_RESOLVED, STATE_UNRESOLVED, STATE_NO_PATCH,
              STATE_TIMEOUT, STATE_ENV_ERROR, STATE_METRICS_PARTIAL)

# env_error 的 error_kind 集合（M3 §7 错误分类表全集；unknown 特意排除）。
ENV_ERROR_KINDS = frozenset({
    "model_not_found",     # 模型名拼写错/不存在的 provider 型号
    "provider_init",       # provider 初始化失败（key 缺失、endpoint 不通）
    "config_error",        # agent 侧配置错误
    "api_error",           # 未分类 API 错误
    "api_error_4xx",       # 4xx（鉴权/参数，请求侧问题）
    "api_error_5xx",       # 5xx（服务端故障）
    "api_error_retryable", # 429/网络抖动等可重试
    "git_error",           # 仓库操作失败（restore/collect_diff）
    "agent_error",         # crash 时的兜底 kind
})

# metrics_partial 只可能覆盖这两个主状态。
_METRICABLE_STATES = frozenset({STATE_RESOLVED, STATE_UNRESOLVED})


def classify(status: Optional[str],
             error_kind: Optional[str],
             patch_chars: int,
             eval_resolved: Optional[bool],
             eval_detail: Optional[str] = None
             ) -> Tuple[str, str]:
    """单 arm 最终状态分类。

    参数：
    - status: agent 末次尝试的 status（ok/timeout/rejected/crash）
    - error_kind: agent 末次尝试的 error_kind（crash 时不为 None）
    - patch_chars: patch.diff 字符数（0 = 无 patch）
    - eval_resolved: 评测结果三态：True/False/None（未跑或失败）

    返回 (state, reason)：
    - reason 是机器可读短码，供 run.json/results 落盘与审计。
    """
    # 1. agent 超时最高优先：整轮预算耗尽，与工具链故障严格区分。
    if status == "timeout":
        return STATE_TIMEOUT, "agent_timeout"

    # 2. 环境类错误：结果不可信，一票否决为 env_error（R14）。
    if error_kind is not None and error_kind in ENV_ERROR_KINDS:
        return STATE_ENV_ERROR, error_kind

    # 3. agent 正常结束但无 patch：no_patch（跑 eval 无意义）。
    if patch_chars <= 0:
        return STATE_NO_PATCH, "empty_patch"

    # 4. 有 patch，看评测结果。
    if eval_resolved is None:
        # 评测未跑或评测自身失败/超时（M4 §4：归 env_error 而非 timeout）。
        reason = "eval_skipped"
        if eval_detail:
            reason = "eval_" + eval_detail
        return STATE_ENV_ERROR, reason
    if eval_resolved:
        return STATE_RESOLVED, "eval_passed"
    return STATE_UNRESOLVED, "eval_failed"


def apply_metrics_partial(state: str, reason: str,
                          counters_ok: bool
                          ) -> Tuple[str, str, Optional[str]]:
    """收尾步骤（M4 期只有 read_counters）失败时的状态覆盖（R14）。

    仅当主状态 ∈ {resolved, unresolved} 且 counters_ok=False 时覆盖为
    metrics_partial，base_state 记原态。其余状态不受影响。

    返回 (state, reason, base_state)；base_state 仅 metrics_partial 时非 None。
    """
    if not counters_ok and state in _METRICABLE_STATES:
        return STATE_METRICS_PARTIAL, "counters_unavailable", state
    return state, reason, None


def run_validity(base_summaries: Sequence[Optional[Dict[str, Any]]]
                 ) -> Tuple[bool, Optional[str]]:
    """run 有效性判定（M4 §6）。

    基线轮按理禁用压缩插件（--pure + 空 env），若其
    token-compressor-summary.json 出现 total.records > 0，说明插件实际
    处于激活状态，归因污染（base 与 plugin 共用全局计数器库），
    整个 run 无效。返回 (valid, reason)：reason 仅无效时非 None。

    容错：summary 缺失/非 dict/缺 total/records 非整数时记 0，
    不判违规（缺 summary 的 arm 已由 metrics_partial/读失败路径兜底）。
    """
    for summary in base_summaries:
        records = _safe_total_records(summary)
        if records > 0:
            return False, "base_arm_plugin_active"
    return True, None


def _safe_total_records(summary: Optional[Dict[str, Any]]) -> int:
    """容错提取 token-compressor-summary.json 的 total.records（异常记 0）。"""
    if not isinstance(summary, dict):
        return 0
    total = summary.get("total")
    if not isinstance(total, dict):
        return 0
    records = total.get("records")
    if isinstance(records, bool) or not isinstance(records, int):
        return 0
    return records


def state_counts(states: Iterable[str]) -> Dict[str, int]:
    """按 arm 维度统计各状态出现次数（六态全键保序，缺省 0）。"""
    counts = {s: 0 for s in ALL_STATES}
    for s in states:
        if s in counts:
            counts[s] += 1
        else:  # 未知状态（防御性，正常不会发生）
            counts[s] = counts.get(s, 0) + 1
    return counts
