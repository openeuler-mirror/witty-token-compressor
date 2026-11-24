# Copyright (c) KylinSoft Co., Ltd. 2026.All rights reserved.
# sweval is licensed under MIT LICENSE.
# See LICENSE file for more details.

# -*- coding: utf-8 -*-
"""metrics 包：M5 指标计算（metrics.json 全套 + run.json 摘要镜像）。

模块划分（M5 设计 §1；P3 起 plugins 转发壳已删）：
- usage.py   agent 事件流 → agent 组数据（Usage 整形 + run 级聚合）
- savings.py Agent框架数据 / 组件数据（带绝对量）+
             cost_per_resolved + 口径警示
- sanity.py  一致性校验（只告警不阻断）
- build.py   metrics.json 组装（run._finalize 调用）+ 摘要镜像来源；
             采集器三入口（collect / assemble / merge）自组件注册表
             取（分组名保持 plugins.<名字>，与既有格式一致）

分组按数据来源（决策 1）：agent（框架）/ plugins.<名字>（采集器注册表
决定）/ comparison（跨来源对比：Agent框架数据与组件数据）。
"""

from sweval.metrics.build import build_metrics

__all__ = ["build_metrics"]
