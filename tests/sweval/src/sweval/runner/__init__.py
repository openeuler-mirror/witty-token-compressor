# Copyright (c) KylinSoft Co., Ltd. 2026.All rights reserved.
# sweval is licensed under MIT LICENSE.
# See LICENSE file for more details.

# -*- coding: utf-8 -*-
"""M4 runner：`sweval run` 端到端最小闭环。

模块划分（M4 §1）：
- state      状态六态分类 + run 有效性判定（纯逻辑）
- retry      可重试判定（超时 / 429 / 5xx）
- warmup     预热轮（插件依赖就绪 + 计数器归零）
- task_loop  单 arm 序列（还原 → agent → patch → 计数 → eval → 落盘）
- run        生命周期编排 + resume + gc + R13 清理

指标计算（metrics.json / 节省率）与完整报告归 M5/M6。

注：不 re-export run/gc/resume 函数——那会遮蔽同名子模块，
导致 `from sweval.runner import run` 拿到函数而非模块（cli.py 按模块消费）。
"""
from .state import (ALL_STATES, ENV_ERROR_KINDS,  # noqa: F401
                    STATE_ENV_ERROR, STATE_METRICS_PARTIAL, STATE_NO_PATCH,
                    STATE_RESOLVED, STATE_TIMEOUT, STATE_UNRESOLVED,
                    apply_metrics_partial, classify, run_validity,
                    state_counts)
