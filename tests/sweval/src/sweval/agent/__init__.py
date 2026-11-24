# Copyright (c) KylinSoft Co., Ltd. 2026.All rights reserved.
# sweval is licensed under MIT LICENSE.
# See LICENSE file for more details.

"""agent 包：sweval 对外部 agent 框架的唯一适配层。

模块划分（M3 设计 §2 + 解耦改造 P0/P3，2026-11-19 归并）：
- base.py     AgentAdapter 抽象 + RunResult/Usage 数据类 + AgentError
- opencode.py  OpencodeAdapter：唯一具体实现。该框架私有格式的全部
  解析知识也都在这一个文件（原 events.py / errors.py / context.py
  三个通用名文件已并入：事件信封解析 summarize/usage_from、错误
  特征分类 classify、context.json 的 callID 映射 load_call_map）
- registry.py get_adapter 工厂——runner/metrics 一律经此取实例，
  不 import 具体类
- counters.py 已于 P3 删除（计数器边界权威实现归
  sweval.component.token_compressor，调用方直连 component 注册表）

架构边界（两条不变式，衡量口径见方案文档 §6）：
1. agent 框架（opencode 等）的调用协议与产物格式知识只允许出现在
   本包对应实现文件（opencode.py）——runner/report/env/metrics 一律
   经 AgentAdapter 抽象交互。新增 agent = 一个新实现 .py（装该框架
   全部知识）+ registry 一行。
2. 被测插件（token-compressor / rtk）的协议知识归 sweval.component
   包（token_compressor.py 同模式单文件承载）；sweval 对
   「token-compressor 是什么/怎么算节省率」的评测语义则属 sweval
   自身业务，允许出现在 metrics/report（那不是耦合）。

包不 import sweval.component（具体插件/具体框架间零依赖；runner
catch CounterError 直连 component.base，不经本包转发）。
"""

from sweval.agent.base import AgentAdapter, AgentError, RunResult, Usage
from sweval.agent.opencode import OpencodeAdapter

__all__ = [
    "AgentAdapter",
    "AgentError",
    "OpencodeAdapter",
    "RunResult",
    "Usage",
]
