# Copyright (c) KylinSoft Co., Ltd. 2026.All rights reserved.
# sweval is licensed under MIT LICENSE.
# See LICENSE file for more details.

# -*- coding: utf-8 -*-
"""一致性校验（M5 设计 §7）：只告警不阻断（run 否决归 M4 §6）。

四条检查（原对照数已砍，跨源偏差校验随删——Agent框架数据与
组件数据不同量纲，偏差比较无意义，改用方向矛盾校验；原回捞条
随 recall 链路删除，面板绝对量缺失条在 wtc summary 恒可得故
不适用）：
1. 组件数据 saved>0 但 Agent框架数据 saved<=0（方向矛盾）
2. plugin 轮 records==0 但 tool_steps>0（插件未生效或本轮工具全为
   受保护工具/输出过小，须结合插件日志判读）
3. base 轮 records>0（M4 §6 run 否决的复检证据）
4. 任务级 total_tokens==0 且 llm_steps>0（事件流解析异常）

P2.3 起分两层：1/3（token-compressor 领域判断）由各组件
sanity_warnings 贡献（原句搬至 component/token_compressor，文案
不变）；2/4（跨组件成立的通用判断）留本模块。warnings 顺序为
组件条在前、通用条在后（旧版按条号交错；消费方只计数与逐条
渲染，不依赖顺序——metrics.json sanity.warnings 落盘口径）。
"""
from typing import Any, Dict, List

from ..component import registry as component_registry


def check(metrics: Dict[str, Any]) -> List[str]:
    """对组装好的 metrics dict 做四条校验，返回 warnings 列表。"""
    warnings: List[str] = []

    # 1/3 领域条（P2.3 归组件；顺序 = 组件贡献序）
    for component in component_registry.COMPONENTS.values():
        warnings.extend(component.sanity_warnings(metrics))

    # 2 plugin 轮 records==0 但 tool_steps>0（通用；records 取各组件
    # panel 子段——键名是 §3.4 冻结契约；steps 在任务级 tasks[].agent；
    # agent.usage.plugin 段只有 token 字段，无 steps）
    plugin_tool_steps = sum(
        _num((t.get("agent") or {}).get("tool_steps"))
        for t in metrics.get("tasks", [])
        if isinstance(t, dict) and t.get("arm") == "plugin")
    if plugin_tool_steps > 0:
        for component in component_registry.COMPONENTS.values():
            panel = ((metrics.get("plugins") or {})
                     .get(component.name) or {}).get("panel") or {}
            if _num(panel.get("records")) == 0:
                warnings.append(
                    "plugin 轮 records=0 但 tool_steps=%d：插件未生效或统计被关，"
                    "或本轮工具全为 read/grep 等受保护工具、输出过小（零压缩"
                    "不必然失效，见 M3 §6 压缩触发条件与组件插件日志）"
                    % plugin_tool_steps)

    # 4 任务级：total_tokens==0 且 llm_steps>0（事件流解析异常）
    for task in metrics.get("tasks", []):
        if not isinstance(task, dict):
            continue
        task_agent = task.get("agent") or {}
        if (_num(task_agent.get("total_tokens")) == 0
                and _num(task_agent.get("llm_steps")) > 0):
            warnings.append(
                "%s/%s：total_tokens=0 但 llm_steps=%d，事件流 tokens 解析异常"
                % (task.get("arm"), task.get("instance_id"),
                   _num(task_agent.get("llm_steps"))))
    return warnings


def _num(value: Any) -> int:
    """容错取整：缺字段/坏类型按 0 计。"""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return 0
    return int(value)
