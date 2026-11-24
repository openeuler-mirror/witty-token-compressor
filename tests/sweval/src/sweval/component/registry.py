# Copyright (c) KylinSoft Co., Ltd. 2026.All rights reserved.
# sweval is licensed under MIT LICENSE.
# See LICENSE file for more details.

# -*- coding: utf-8 -*-
"""组件注册表 + 编排层统一入口（P1，M5 决策 4 的注册表思想扩展到操作面）。

新增被测组件 = 新实现模块 + COMPONENTS 一行；task_loop / build /
fingerprint 的调用代码零改动。

入口分两组：
- 采集三阶段（原 metrics/plugins.py 三入口同名同签名，build.py 零改动）：
  collect_all / assemble_all / merge_all
- 操作面（替代 AgentAdapter 上错放的组件职责）：
  switch_env / isolation_env / reset_all / read_summaries

聚合语义：
- switch_env / isolation_env：跨组件 env 增量的并集（键冲突 = 两个
  组件抢同一环境变量，属配置错误，dict.update 后者覆盖——当前单
  组件无此情形）；
- reset_all / read_summaries：遍历逐组件执行，CounterError 直接
  上抛（M4 归因边界：任一组件清库/读取失败都必须中止或降级，
  不能静默跳过——跳过会让该组件数据串味或缺席，metrics_partial
  的判定语义要求失败可见）。
"""
import logging
from pathlib import Path
from typing import TYPE_CHECKING, Any, Dict, List, Optional, Tuple

from ..core.checks import CheckResult
from .base import ComponentAdapter
from .token_compressor import TokenCompressorComponent

if TYPE_CHECKING:
    # 仅类型注解用（agent/base.py 运行时 import 本包，反向成环）
    from ..agent.base import AgentAdapter

# 注册表（决策 4：新插件 = 新增类 + 注册一行）
COMPONENTS = {
    "token-compressor": TokenCompressorComponent(),
}


def known_components() -> List[str]:
    return sorted(COMPONENTS.keys())


def get_component(name: str) -> ComponentAdapter:
    """按名取组件实例；未知名直接报错（拼错不静默）。"""
    try:
        return COMPONENTS[name]
    except KeyError:
        raise ValueError(
            "未知组件 %r（已知：%s）" % (name, ", ".join(known_components())))


# ---------------------------------------------------------------------------
# 采集三阶段入口（原 metrics/plugins.py 三入口原句口径）
# ---------------------------------------------------------------------------

def collect_all(arm_dir: Path,
                logger: Optional[logging.Logger] = None) -> None:
    """任务收尾入口（task_loop 调用；须先于收尾 reset）。"""
    for component in COMPONENTS.values():
        component.collect(arm_dir, logger)


def assemble_all(arm_dir: Path,
                 logger: Optional[logging.Logger] = None
                 ) -> Dict[str, Dict[str, Any]]:
    """单任务组装入口：{组件名: 子段}（plugins 组任务级结构）。"""
    return {name: component.assemble(arm_dir, logger)
            for name, component in COMPONENTS.items()}


def merge_all(rows: List[Dict[str, Any]]) -> Dict[str, Any]:
    """run 级聚合入口：{组件名: 聚合子段}（plugins 组 run 级结构）。

    rows 为任务级的 plugins 组列表（assemble_all 的返回值集合）。
    """
    merged: Dict[str, Any] = {}
    for name, component in COMPONENTS.items():
        sub_rows = [r.get(name, {}) for r in rows
                    if isinstance(r, dict)]
        merged[name] = component.merge(sub_rows)
    return merged


# ---------------------------------------------------------------------------
# 操作面入口（开关 / 隔离 / 计数器边界）
# ---------------------------------------------------------------------------

def switch_env(on: bool) -> Dict[str, str]:
    """全部组件的开关 env 并集：on=True 开启、False 关闭。

    注入方 task_loop 无条件再覆盖 arm_isolation_env 与 env_ctx
    （覆盖优先级见原逻辑），此处只提供组件自身开关增量。
    """
    env: Dict[str, str] = {}
    for component in COMPONENTS.values():
        env.update(component.switches(on))
    return env


def isolation_env(arm_dir: Path) -> Dict[str, str]:
    """全部组件的按轮隔离 env 并集（写入方/读取方会合契约）。"""
    env: Dict[str, str] = {}
    for component in COMPONENTS.values():
        env.update(component.isolation_env(arm_dir))
    return env


def container_mounts_all() -> List[Tuple[Path, bool]]:
    """全部组件的容器挂载声明拼接（T2，三方声明的组件侧来源）。

    编排层（task_loop）拼 agent.container_mounts() + 本入口 +
    [(arm_dir, True)] 后经 agent.container.aggregate_mounts 聚合
    去重起容器。存在性过滤已在各组件实现内完成。
    """
    out: List[Tuple[Path, bool]] = []
    for component in COMPONENTS.values():
        out.extend(component.container_mounts())
    return out


def reset_all(env: Optional[Dict[str, str]] = None,
              logger: Optional[logging.Logger] = None) -> None:
    """任务开始前清库归零（全部组件）。CounterError 上抛 → run 中止。"""
    for component in COMPONENTS.values():
        component.reset(env=env, logger=logger)


def read_summaries(task_dir: Path,
                   env: Optional[Dict[str, str]] = None,
                   logger: Optional[logging.Logger] = None
                   ) -> Dict[str, Dict[str, object]]:
    """任务结束后读计数器摘要（全部组件）：各组件落盘自己的摘要文件。

    返回 {组件名: summary dict}。CounterError 上抛 → 上层判
    metrics_partial（与原 adapter.read_counters 单组件语义一致）。
    """
    summaries: Dict[str, Dict[str, object]] = {}
    for name, component in COMPONENTS.items():
        summaries[name] = component.read_summary(
            Path(task_dir), env=env, logger=logger)
    return summaries


def env_check_all(deep: bool,
                  agent: Optional["AgentAdapter"] = None,
                  logger: Optional[logging.Logger] = None
                  ) -> List[CheckResult]:
    """全部组件的环境检查项聚合（env/checks 产品项来源，P2.1）。

    编号由各组件自带（跨组件不撞号是注册约定），本入口只拼接；
    deep 透传（#23 --deep 才真跑）。agent 实例透传给组件——#23
    的探活经 agent.probe_run 真跑框架，框架 argv 知识不出 agent 包。
    """
    out: List[CheckResult] = []
    for component in COMPONENTS.values():
        out.extend(component.env_check(deep, agent, logger))
    return out


def arm_library(env: Dict[str, str]) -> Optional[Path]:
    """各组件的 arm 隔离库路径（isolation_env 返回值的反查，P2.2）。

    首个非 None 即返回：当前单组件；多组件各有库时合并语义
    （各库互不相干、靠 session 幂等）待届时扩展按组件分别合并。
    全部组件无库 → None（调用方跳过轮收尾合并）。
    """
    for component in COMPONENTS.values():
        p = component.arm_library(env)
        if p is not None:
            return p
    return None


# ---------------------------------------------------------------------------
# 库合并入口（P2.2 权威实现归组件；P3 起 statsmerge 转发壳已删、
# task_loop / run 直连本表）
# ---------------------------------------------------------------------------

def merge_arm_library(arm_db: Path,
                      label: str,
                      logger: Optional[logging.Logger] = None
                      ) -> Dict[str, int]:
    """arm 隔离库合并进全局库（task_loop 轮收尾主路径）。

    原经 statsmerge.merge_arm_db 转发的直连化（P3）。单组件即原
    语义（返回行数摘要，可能含 skipped_reason 键）；多组件各有库
    时各摘要并集、键冲突届时再定（绞杀式不预做设计）。必须在收尾
    reset 之前调用（reset 的 stats clear 会清 arm 库）；sqlite
    异常上抛，由调用方 best-effort。
    """
    merged: Dict[str, int] = {}
    for component in COMPONENTS.values():
        merged.update(
            component.merge_library(Path(arm_db), label, logger=logger))
    return merged


def merge_run_library(rd: Path,
                      logger: Optional[logging.Logger] = None
                      ) -> Dict[str, Any]:
    """run 目录下各 arm 隔离库合并进全局库（run 收尾 / resume 补偿）。

    原经 statsmerge.merge_run_stats 转发的直连化（P3）。单组件即
    原摘要结构（target / merged / skipped / errors，落 run.json 的
    stats_merge 键）；多组件各有库时摘要合并语义届时再定（同上）。
    best-effort：单库失败只进 errors（WARN 日志），不上抛——合并
    是收尾增值动作，不能影响 run 终态。
    """
    merged: Dict[str, Any] = {}
    for component in COMPONENTS.values():
        merged.update(
            component.merge_run_library(Path(rd), logger=logger))
    return merged
