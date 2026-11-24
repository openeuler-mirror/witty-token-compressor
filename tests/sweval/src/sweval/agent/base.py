# Copyright (c) KylinSoft Co., Ltd. 2026.All rights reserved.
# sweval is licensed under MIT LICENSE.
# See LICENSE file for more details.

"""AgentAdapter 抽象（M3 设计 §2 + 解耦改造 P1/P3）。

所有对 agent 的知识集中在本包：sweval 其余模块不出现
`opencode` 字面量。多组件 A/B/AB 矩阵（需求 L76-79）的扩展点
自 P1 起归 sweval.component 包（新组件 = 新实现 + registry 一行），
本抽象只保留框架级职责——组件开关/计数器边界三个转发方法
（component_switches / reset_counters / read_counters）已于 P3
删除，调用方（warmup / task_loop / run）直连 component 注册表。
"""
import logging
from abc import ABC, abstractmethod
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any, Dict, List, Optional, Tuple

from ..core.checks import CheckResult

if TYPE_CHECKING:
    # 仅类型注解用（agent/container.py 无本包反向依赖，但运行时
    # import 无必要——attach 的参数默认 None 走宿主执行）
    from .container import MountSpec, TaskContainer


class AgentError(RuntimeError):
    """agent 边界错误（git 失败、事件流不可读等）。

    M4 侧 catch 后归 `env_error`，与 agent 进程自身返回的
    crash（stderr 特征分类）区分开。
    """


@dataclass
class RunResult:
    rc: int
    session_id: Optional[str]      # 从事件信封 sessionID 抓，不可预设
    events_path: Path              # agent.jsonl（stdout 二进制直落）
    stderr_path: Path
    duration_s: float
    status: str                    # ok / timeout / rejected / crash
    error_kind: Optional[str]      # model_not_found / provider_init /
                                   # api_error_* / config_error / git_error /
                                   # agent_error / unknown
    context_path: Optional[Path] = None   # context.json（完整会话上下文快照，
                                   # 导出失败/session 未知时为 None）


@dataclass
class Usage:
    llm_steps: int                 # count(step_finish)
    tool_steps: int                # count(tool_use)
    input_tokens: int
    output_tokens: int
    reasoning_tokens: int
    cache_read_tokens: int
    cache_write_tokens: int
    total_tokens: int              # input + output（缓存命中另列，不入主指标）
    parse_errors: int


@dataclass
class HostProbe:
    """宿主配置只读探查结果（插件/框架互不解析对方私有格式）。

    status：ok / missing / read_error / parse_error / unsupported。
    ok 时 value 携带查询结果（类型由各查询方法定义）；path 是
    宿主配置文件路径；detail 是失败原因。文案不在本结构——归
    调用方拼装（E-1：检查项措辞是调用方的产品口径）。
    """
    status: str
    value: Any = None
    path: str = ""
    detail: str = ""

    @property
    def ok(self) -> bool:
        return self.status == "ok"


class AgentAdapter(ABC):
    """agent CLI 适配器抽象。当前唯一实现 OpencodeAdapter。"""

    name = ""  # type: str

    @abstractmethod
    def start_run(self, prompt: str, workdir: Path, out_dir: Path,
                  env: Optional[Dict[str, str]] = None,
                  argv_extra: Optional[List[str]] = None,
                  timeout: Optional[float] = None) -> RunResult:
        """单轮 agent 调用。

        - prompt 走 stdin（可达数万字符，argv 有 E2BIG 风险）。
        - workdir 必须是 M1 激活出的 testbed（安全边界，需求 L73-74）。
        - out_dir 是本轮证据目录（<arm>/<iid>/），事件流与 stderr 落盘于此。
        - timeout 到期 kill 并回收，RunResult.status = "timeout"，
          不抛异常；超时任务仍可 collect_diff 收 patch。
        """

    # ---- 容器挂载与绑定（T2 容器执行后端；默认实现=宿主执行兼容期）---

    def container_mounts(self) -> List["MountSpec"]:
        """声明本方运行所需的宿主挂载（等路径铁律，D3）：
        [(宿主绝对路径, rw)]。

        「谁依赖谁声明」：编排层聚合本声明 + 组件声明 + arm_dir 后
        起容器（等路径挂载下容器内路径=宿主路径）。存在性过滤由
        实现负责——docker -v 对不存在的宿主路径会自动建空目录造
        成假挂载。默认空：无容器依赖的适配器不声明。
        """
        return []

    def attach(self, container: Optional["TaskContainer"]) -> None:
        """绑定任务容器（D11）：绑定后 start_run / collect_diff /
        export 走 container.exec（agent 命令在容器内跑）。

        传 None 解绑回宿主执行（兼容期回退：未容器化的调用方天然
        走宿主链）。默认空操作：不认识容器的适配器恒宿主执行。
        """
        return None

    def framework_all_off(self) -> List[str]:
        """框架级「全关被测组件」的 argv 增量（base 资产轮）。

        这是 agent 框架自身的 CLI 事实（如 opencode --pure），与组件
        协议无关，故留在本抽象而非 ComponentAdapter。框架无对应
        flag 时返回 []（组件 env 开关 off 已由 component.switches
        承担，argv 为空即「无框架级动作」）。
        """
        return []

    # ---- 版本指纹（M6 §3；P1.4 起采集方归本包）---------------------------

    def fingerprint(self, logger: Optional[logging.Logger] = None
                    ) -> Dict[str, Any]:
        """框架自身身份子项（version_output / bin_sha256 /
        package_version……键名是 run.json fingerprint 段的冻结契约，
        见各实现）。基类默认 {}：框架无可探测身份时不产出子项
        （缺项判定由 fingerprint_missing 负责说清）。
        """
        return {}

    def fingerprint_missing(self, fp: Any) -> List[str]:
        """summary 级指纹里本框架子项的缺项码（如
        "<框架名>.version_output"）。基类默认 []。

        输入是整个 fingerprint dict（编排层不拆分传入）；实现自查
        自己名下的子键，缺项码前缀 = 本框架 name。
        """
        return []

    # ---- 环境检查（P2.1；#19 归框架，#23 的可跑性探活）-------------------

    def env_check(self, deep: bool,
                  logger: Optional[logging.Logger] = None
                  ) -> List[CheckResult]:
        """框架自身的环境检查项（如 #19 CLI 可用性）。

        编号全局稳定（E-1 判据）：编号写死在实现返回的 CheckResult
        里，编排层 env/checks 不改号、只聚合。基类默认 []：框架
        无可检项。
        """
        return []

    def available(self) -> bool:
        """框架 CLI 是否在 PATH（组件 env_check 的 #23 SKIP 判据）。

        基类默认 False：无框架时组件侧 #23 走「框架不可用」SKIP。
        """
        return False

    def probe_run(self, logger: Optional[logging.Logger] = None) -> int:
        """最小探活：真实跑一次框架 CLI（#23 --deep 用，会产生一次
        真实 LLM 调用）。探活 argv 是框架调用协议知识，留在本包。

        返回 rc（超时被 kill 也按非 0 走 WARN 路径）。基类默认
        返回 1：无可探活框架即视为跑失败。
        """
        return 1

    # ---- 宿主配置只读探查（插件/框架知识互不越界）------------------------

    def plugin_entry_options(self, plugin_id: str) -> HostProbe:
        """宿主配置里插件条目的 options（ok 时 value 为 Optional
        [dict]，None = 无条目/无 options，调用方按缺项处理）。

        宿主配置格式知识归框架实现；基类默认 unsupported：宿主无
        配置文件概念时调用方按各自口径降级（指纹记缺项）。
        """
        return HostProbe("unsupported")

    def bash_permission_rules(self) -> HostProbe:
        """宿主 bash 命令权限规则 {pattern: verdict}（只读探查）。

        供组件环境检查判定命令放行（如 #24 rtk 免询问）——调用方
        只拿纯映射，不解析宿主配置格式。基类默认 unsupported
        （调用方 SKIP）。
        """
        return HostProbe("unsupported")

    @abstractmethod
    def read_usage(self, result: RunResult) -> Usage:
        """解析 result.events_path 的事件流 → Usage。"""

    def read_events_usage(self, events_path: Path,
                          logger: Optional[logging.Logger] = None
                          ) -> Tuple[Optional[str], Usage]:
        """事件流独立解析 → (session_id, Usage)。

        metrics arm 组口径（M5 §4）：从落盘事件流独立解析用量与
        session_id，不读 result.json 的 usage 字段（read_usage 失败时
        事件流可能仍可读）。文件不可读抛 AgentError，由调用方 catch
        走 warning + 全 0 降级。基类默认抛 AgentError：框架无可解析
        的事件流格式时，调用方按同一 catch 口径降级。
        """
        raise AgentError("框架未实现事件流用量解析")

    @abstractmethod
    def collect_diff(self, workdir: Path) -> str:
        """git add -A + git diff --cached（覆盖新建/未跟踪文件）。

        为空返回 ""，由 M4 判 no_patch；git 自身失败抛 AgentError。
        """

    def read_call_map(self, context_path: Path
                      ) -> Optional[Dict[str, Dict[str, object]]]:
        """会话上下文（context.json）→ {callID: 调用信息}。

        非抽象：agent 框架没有可解析的会话导出格式时，基类默认
        返回 None，上层走「上下文映射不可得」降级（compreport
        既有路径）。返回的 dict 契约：
        {callID: {"tool", "input", "message_id", "msg_no", "lead"}}。
        """
