# Copyright (c) KylinSoft Co., Ltd. 2026.All rights reserved.
# sweval is licensed under MIT LICENSE.
# See LICENSE file for more details.

# -*- coding: utf-8 -*-
"""agent 尝试失败后的重试判定（M4 §7）。

可重试两类（且仅两类）：
1. agent 超时（status == "timeout"）——模型卡死/长尾
2. error_kind ∈ RETRYABLE_KINDS（429/网络抖动/5xx）

不可重试：4xx 鉴权、config、provider_init、git_error 等——重试只是浪费
同样的失败（M4 §7 表明示）。

max_retries 语义 = 额外重试次数：总尝试数 = max_retries + 1。
"""
from typing import Optional

# 可重试的 error_kind 集合（api_error 家族中 429/网络抖动与 5xx）。
RETRYABLE_KINDS = frozenset({
    "api_error_retryable",
    "api_error_5xx",
})


def should_retry(status: Optional[str],
                 error_kind: Optional[str],
                 finished_attempts: int,
                 max_retries: int) -> bool:
    """判定末次尝试后是否再试一轮。

    - status == "timeout" 或 error_kind ∈ RETRYABLE_KINDS 才是可重试故障。
    - finished_attempts 是已完成的尝试数；允许第 N+1 次尝试的条件是
      finished_attempts <= max_retries（首次失败时 finished=1，
      max_retries=0 时 1<=0 不成立，不再试）。
    - 调用方约束：重试前必须先 restore + reset（M4 §7）。
    """
    retryable = (status == "timeout") or (
        error_kind is not None and error_kind in RETRYABLE_KINDS)
    if not retryable:
        return False
    return finished_attempts <= max_retries
