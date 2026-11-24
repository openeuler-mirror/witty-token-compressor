# Copyright (c) KylinSoft Co., Ltd. 2026.All rights reserved.
# sweval is licensed under MIT LICENSE.
# See LICENSE file for more details.

# -*- coding: utf-8 -*-
"""ComponentAdapter 抽象 + CounterError（P1，方案 §4.2）。

被测插件/组件（token-compressor、rtk……）对 sweval 暴露的全部能力面。
sweval 编排层（task_loop / build / fingerprint……）只认这个接口，
不认具体产品名——新增被测组件 = 新实现模块 + registry 一行。

方法分三组（对应 M3 计数器边界 / M5 三阶段 / 开关注入）：
- 开关与隔离：switches / isolation_env
- 计数器边界：reset / read_summary（CounterError 必须中止 run，
  M4 归因边界——失败继续跑会让多任务数据串味）
- 采集三阶段：collect / assemble / merge（schema 冻结见各实现）

与 AgentAdapter 的职责切分：
- 框架级「全关被测组件」的 argv（如 opencode --pure）归
  AgentAdapter.framework_all_off，不归这里——那是 agent 框架
  的 CLI 事实，不是插件的协议。
- 插件级开关 env 归这里的 switches（env 增量注入 agent 子进程）。
"""
import logging
from abc import ABC, abstractmethod
from pathlib import Path
from typing import TYPE_CHECKING, Any, Dict, List, Optional, Tuple

from ..core.checks import CheckResult

if TYPE_CHECKING:
    # 仅类型注解用（agent/base.py 运行时 import 本包，反向运行时
    # import 会成环）
    from ..agent.base import AgentAdapter


class CounterError(RuntimeError):
    """清库失败 / 归零校验失败 / summary 不可解析。"""


class ComponentAdapter(ABC):
    """被测组件适配器：协议唯一入口。

    实现约束（与既有数据契约对应，方案 §2「冻结清单」）：
    - switches/on 开 env 的键名与取值口径不变（下游 token-compressor
      Rust 侧 env 判定只认 1/true/yes）；
    - isolation_env 的落点（TOKEN_COMPRESSOR_STATS_DB /
      TOKEN_COMPRESSOR_DATA_DIR）是写入方（agent 子进程）与
      读取方（本适配器）的会合契约，改键名必须两侧同步；
    - read_summary 落盘文件名与位置（<task_dir>/token-compressor-
      summary.json）不变，下游 assemble 读同一文件；
    - assemble 返回子段 schema（"panel" 键）冻结，
      report/aggregate、markdown、sanity、savings 按键渲染；
    - merge 的任务级 → run 级聚合口径（绝对量求和 / null 传播）
      不变，run 级报告可比性依赖它。
    """

    name = ""

    # ---- 开关与隔离 -------------------------------------------------------

    @abstractmethod
    def switches(self, on: bool) -> Dict[str, str]:
        """组件开关 env 增量（注入 agent 子进程）。

        on=True 返回开启 env；on=False 返回关闭 env（空 dict 或
        显式关闭键）。argv 部分不在此——框架级全关 flag 归
        AgentAdapter.framework_all_off。
        """

    @abstractmethod
    def isolation_env(self, arm_dir: Path) -> Dict[str, str]:
        """按轮隔离 env：把组件的全部数据/库落点重定向进 arm 目录。

        reset / read / agent 子进程（写入方）共用同一作用域，
        不碰全局默认库；返回的键是两侧会合契约（见类 docstring）。
        """

    def container_mounts(self) -> List[Tuple[Path, bool]]:
        """声明本组件运行所需的宿主挂载（等路径铁律，D3）：
        [(宿主绝对路径, rw)]。

        「谁依赖谁声明」：与 AgentAdapter.container_mounts 同契约，
        编排层聚合 agent / 组件 / arm_dir 三方声明起容器。存在性
        过滤由实现负责（docker -v 对不存在路径会自动建空目录造成
        假挂载）。默认空：无容器依赖的组件不声明。
        """
        return []

    # ---- 计数器边界（M3/M4）----------------------------------------------

    @abstractmethod
    def reset(self, env: Optional[Dict[str, str]] = None,
              logger: Optional[logging.Logger] = None) -> None:
        """任务开始前清库归零。失败抛 CounterError（必须中止 run）。"""

    @abstractmethod
    def read_summary(self, task_dir: Path,
                     env: Optional[Dict[str, str]] = None,
                     logger: Optional[logging.Logger] = None
                     ) -> Dict[str, object]:
        """任务结束后读计数器摘要：落盘 + 返回 dict。

        只读不清（清归收尾 reset）；落盘文件名/位置是本组件
        数据契约的一部分（见类 docstring）。
        """

    # ---- 采集三阶段（M5）--------------------------------------------------

    @abstractmethod
    def collect(self, arm_dir: Path,
                logger: Optional[logging.Logger] = None) -> None:
        """任务收尾抢救易失数据到 arm_dir（必须先于收尾 reset）。"""

    @abstractmethod
    def assemble(self, arm_dir: Path,
                 logger: Optional[logging.Logger] = None
                 ) -> Dict[str, Any]:
        """读 arm_dir 落盘产物 → 子段 dict（schema 冻结）。"""

    @abstractmethod
    def merge(self, rows: List[Dict[str, Any]]) -> Dict[str, Any]:
        """任务级子段列表 → run 级聚合（绝对量求和 / null 传播）。"""

    # ---- 版本指纹（M6 §3；P1.4 起采集方归本包）---------------------------

    def fingerprint(self, agent: Optional["AgentAdapter"] = None,
                    logger: Optional[logging.Logger] = None
                    ) -> Dict[str, Any]:
        """组件身份子项（token-compressor/rtk --version + 插件源 sha256 +
        options 实际生效值，键名是 fingerprint 段冻结契约，见各实现）。

        需要宿主配置知识的子项经 agent 只读探查（agent 缺失时记
        缺项，不抛异常）。逐子项独立守卫：单项失败记 None + WARN，
        不抛异常、不中止 run（缺项留给 gate 否决；指纹不构成 run
        的失败条件）——编排层 fingerprint.collect 的 guard 语义
        下沉到这里。基类默认 {}。
        """
        return {}

    def fingerprint_missing(self, fp: Any) -> List[str]:
        """summary 级指纹里本组件名下子项的缺项码。基类默认 []。

        输入是整个 fingerprint dict（编排层不拆分传入）；实现自查
        自己名下的子键（含跨工具子键，如 rtk 归 token-compressor 组件）。
        """
        return []

    # ---- 环境检查（P2.1；#20~#24 归组件）----------------------------------

    def env_check(self, deep: bool,
                  agent: Optional["AgentAdapter"] = None,
                  logger: Optional[logging.Logger] = None
                  ) -> List[CheckResult]:
        """组件环境检查项（#20/#21/#22/#23/#24）。

        编号全局稳定（E-1 判据）：编号写死在实现返回的 CheckResult
        里，编排层 env/checks 不改号、只聚合。deep=True 才触发 #23
        真跑（会产生一次真实 LLM 调用）。基类默认 []。

        agent 传实例而非方案示意的 agent_ok bool：#23 的探活要真跑
        框架（agent.probe_run），框架 argv 知识不出 agent 包。
        """
        return []

    # ---- 库合并（P2.2；收尾 best-effort）----------------------------------

    def arm_library(self, env: Dict[str, str]) -> Optional[Path]:
        """本组件 arm 隔离库路径（isolation_env 返回值的反查）。

        env 键名（落点契约）知识归实现——写入方（agent 子进程）
        与读取方都按 isolation_env 注入的键取库；无持久库的组件
        返回 None（task_loop 据此跳过轮收尾合并）。
        """
        return None

    def merge_library(self, arm_db: Path,
                      label: str,
                      logger: Optional[logging.Logger] = None
                      ) -> Dict[str, int]:
        """单个 arm 库合并进本组件全局默认库（轮收尾主路径）。

        必须先于收尾 reset（reset 清 arm 库）；sqlite 异常上抛，
        由调用方 best-effort。label 是调用方日志标识（<arm>/<iid>，
        编排层概念）。基类默认零摘要（skipped_reason=no_library）。
        """
        return {"stats_rows": 0, "retrieve_rows": 0, "artifact_rows": 0,
                "skipped_reason": "no_library"}

    def merge_run_library(self, rd: Path,
                          logger: Optional[logging.Logger] = None
                          ) -> Dict[str, Any]:
        """run 目录下本组件各 arm 库合并（收尾/兜底，best-effort）。

        返回摘要（merged/skipped/errors 结构由实现自定，落
        run.json 的 stats_merge 键）。基类默认空摘要。
        """
        return {"merged": {}, "skipped": [], "errors": []}

    # ---- 领域校验（P2.3）--------------------------------------------------

    def sanity_warnings(self, metrics: Dict[str, Any]) -> List[str]:
        """对组装好的 metrics dict 做本组件领域校验（只告警不阻断）。

        输入数据契约（§3.4 冻结）：plugins.<name>.panel 子段键、
        comparison.<name>_panel 键不变；实现读 metrics 顶层通用段
        （comparison.framework_real 等）不算泄漏。文案是报告口径
        的一部分——逐字保持既有措辞。基类默认 []（无领域条款）。
        """
        return []

    # ---- 压缩报告行数据（P2.4）--------------------------------------------

    def report_data(self, arm_dir: Path) -> Optional[Dict[str, Any]]:
        """采集本组件压缩报告所需行数据（只读 best-effort）。

        返回 dict 的键（渲染层契约，§5.2 行 dict schema 与现渲染键
        一致）：rows / stats_status / summary /
        log_counts / log_status / log_switches，另含两个渲染展示名
        log_display / summary_display（报告文案口径，逐字不变）。
        返回 None 表示本组件无压缩报告数据源，编排层跳过。
        基类默认 None。
        """
        return None
