# Copyright (c) KylinSoft Co., Ltd. 2026.All rights reserved.
# sweval is licensed under MIT LICENSE.
# See LICENSE file for more details.

# -*- coding: utf-8 -*-
"""M6 §5 准入门槛：3 否决项，任一命中 gate.passed=false。

evaluate 以 summary dict 为输入（而非 run.json / metrics.json）——
summary.json 是 analyze 的唯一默认输入。

样本充分门槛已按需求二期（问题二）取消：样本量只呈现数字
（summary.samples），不再构成否决项。

节省率阈值不设硬门槛（§5）：阈值由需求方定，工具只呈现数字与口径。

reasons 机器可读原因码（markdown 层负责翻译中文）：
- plugin_resolved_lt_base       能力不退化：plugin.resolved < base.resolved
- run_invalid                   run 有效性：valid != true
- fingerprint_missing.<缺项码>  指纹完整：逐缺项一条（码同 fingerprint.missing）
"""
from typing import Any, Dict, List


def _num(value: Any) -> int:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return 0
    return int(value)


def evaluate(summary: Dict[str, Any]) -> Dict[str, Any]:
    """判定门槛。返回 {passed, reasons}（落 summary.gate）。

    输入异常容错：summary 非法 / arms 缺失按各否决项最坏情形处理，
    不抛异常（门槛是收口判据，本身不许炸）。
    """
    reasons: List[str] = []
    if not isinstance(summary, dict):
        # 非法输入：无 arms 可判，三项全按未知否决（不臆造通过）
        reasons.append("plugin_resolved_lt_base")
        reasons.append("run_invalid")
        return {"passed": False, "reasons": reasons}

    arms = summary.get("arms") if isinstance(summary.get("arms"), dict) else {}
    base = arms.get("base") if isinstance(arms.get("base"), dict) else {}
    plugin = arms.get("plugin") if isinstance(arms.get("plugin"), dict) else {}
    if _num(plugin.get("resolved")) < _num(base.get("resolved")):
        reasons.append("plugin_resolved_lt_base")

    if summary.get("valid") is not True:
        reasons.append("run_invalid")

    missing = summary.get("fingerprint_missing")
    if isinstance(missing, (list, tuple)):
        for code in missing:
            if isinstance(code, str) and code:
                reasons.append("fingerprint_missing.%s" % code)

    return {"passed": not reasons, "reasons": reasons}
