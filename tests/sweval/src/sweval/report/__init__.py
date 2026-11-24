# Copyright (c) KylinSoft Co., Ltd. 2026.All rights reserved.
# sweval is licensed under MIT LICENSE.
# See LICENSE file for more details.

# -*- coding: utf-8 -*-
"""report 包：M6 汇总报告（summary.json / summary.md / sweval analyze）。

模块划分（M6 设计 §1）：
- fingerprint.py 版本指纹采集（run 启动时）/ 跨 run 比对 / 缺项判定
- aggregate.py  metrics.json + run.json → summary.json
- gate.py       准入门槛（4 否决项，机器可读原因码）
- markdown.py   summary.md 渲染（渲染层不做任何计算）
- analyze.py    单 run / 跨 run 分析入口（CLI 挂接）

摘要与证据分离（需求 L51-53）：analyze 默认只 open run 根摘要层文件，
--with-evidence 才进 base/<iid>/、plugin/<iid>/ 证据目录。
"""
from . import aggregate, analyze, fingerprint, gate, markdown  # noqa: F401
