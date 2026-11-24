# Copyright (c) KylinSoft Co., Ltd. 2026.All rights reserved.
# sweval is licensed under MIT LICENSE.
# See LICENSE file for more details.

# -*- coding: utf-8 -*-
"""component 包：sweval 对被测插件/组件（token-compressor、rtk）的唯一适配层。

模块划分（解耦改造 P1，方案见
docs/improve/sweval与agent框架及插件解耦改造方案.md）：
- base.py      ComponentAdapter 抽象 + CounterError
- token_compressor.py TokenCompressorComponent：唯一具体实现（含 rtk）
- registry.py  注册表 + collect_all / assemble_all / merge_all 三入口
               + switch_env / isolation_env / reset_all / read_summaries

架构边界（与 agent 包的两条不变式对应）：
- 插件的调用协议与产物格式知识（命令、开关 env、隔离落点、库
  schema、日志路径）只允许出现在本包；
- 「插件是什么/节省率怎么算/怎么渲染」的评测语义属 sweval 业务
  （metrics/report），那不是耦合。
- 新增被测组件 = 新实现模块 + registry 一行，task_loop / build 的
  调用代码零改动（M5 决策 4 的注册表思想扩展到操作面）。

过渡说明：agent/counters.py / metrics/plugins.py / runner/statsmerge.py
三个 P1 转发壳已于 P3 删除，调用方（warmup / task_loop / run /
agent.base）直连本包注册表。
"""
