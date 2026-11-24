# Copyright (c) KylinSoft Co., Ltd. 2026.All rights reserved.
# sweval is licensed under MIT LICENSE.
# See LICENSE file for more details.

# -*- coding: utf-8 -*-
"""单任务序列（M4 §4，容器执行路线 T2）：一个 arm（base/plugin）从
起点环境到落盘的全流程。两模式同链路：一任务一轮一容器，agent 命令
经容器 exec 通道执行——ready=镜像原生环境零准备；bare=容器内预建空
venv（D6）。

序列：
1. 起点环境            建任务容器（两模式同链路，挂载三方聚合，attach
                       绑定，start 探测注入；基线快照由 adapter.start_run
                       内部前置，轮内零 git 准备）＋1.5 bare：容器内预建
                       空 venv（prepare_bare_venv，注入表改写）
2. reset_counters      清 arm 目录计数器库（R9：防重跑残留，失败=中止 run）
3. agent 尝试循环      start_run（可重试失败先归档 attempts/ 再重建
                       容器：rebuild=同镜像同挂载重建，fresh=镜像态含
                       烘焙产物；bare 的 venv 在 /testbed 内，随 fresh
                       消亡须重预建）
4. 末次处理            collect_diff→patch.diff→read_usage→read_counters
                       →收尾还原（teardown 删容器=新鲜基线，孤儿进程随
                       容器消亡，比 clean -fdx 更彻底；swebench 会重新
                       apply patch）
5. eval                跳过或跑 swebench（宿主执行，cwd=arm_dir，
                       logs/evaluation/ 天然落证据目录；eval_run_id 带
                       arm+iid+序号保证唯一，同名复用旧 report 会跳过
                       重评）
6. classify + metrics_partial 覆盖 → result.json / eval_result.json
7. 收尾组件库合并归回全局 → 组件 reset 清本 arm 残留
   （合并必须先于 reset：reset 清 arm 库，先清后合=合空库）

容器生命周期铁律（设计稿 §2.4）：容器 start 成功后的全部路径（含
return / 上抛）都经 finally 收容器——agent 挂/超时/KeyboardInterrupt/
CounterError 均不留残容器；teardown 幂等不抛。

按轮隔离：
- 每轮（base轮/插件轮）独立 env：TOKEN_COMPRESSOR_STATS_DB=<arm_dir>/
  token-compressor-data/stats.db + TOKEN_COMPRESSOR_DATA_DIR=<arm_dir>/
  token-compressor-data，reset / read / agent 子进程全带它——计数数据
  天然归因到本轮目录，reset/read 不碰全局库。
- env.update 无条件覆盖用户预置值（防误落全局库、防父进程/子进程
  读到不同库）；轮收尾先 merge_arm_db 把记录回归全局库再清库
  （run 收尾 merge_run_stats 仅作 resume/崩溃兜底）。

约定：
- 单轮失败不中止 run；唯一上抛 CounterError（reset 失败，R9 归因串味
  风险，必须中止）。
- 含 patch 的 JSON 一律 ensure_ascii=True + newline="\n"（git diff 可能含
  非 UTF-8 字节，atomic.write_json 的 ensure_ascii=False 不适用）。
- eval 自身超时/崩溃 → eval_resolved=None → classify 归 env_error 而非
  timeout（M4 §4 明示，优先于 §5 表的粗略描述）。
"""
import dataclasses
import json
import logging
import sys
import threading
import time
from pathlib import Path
from typing import Any, Dict, List, Optional

from ..agent import AgentAdapter, AgentError
from ..agent.container import (ContainerError, TaskContainer,
                               aggregate_mounts, container_name)
from ..component import registry as component_registry
from ..component.base import CounterError
from ..core import atomic, paths, subproc
from . import compreport
from . import retry as retry_mod
from . import state as state_mod

RESULT_SCHEMA_VERSION = 2

# agent 外层等待 = agent_timeout + 300s slack（M4 §7：agent 优雅收尾余量）
AGENT_SLACK_S = 300
# eval 外层等待 = eval_timeout + 600s（容器启停/日志收集余量）
EVAL_SLACK_S = 600

# swebench eval 的 model_name_or_path（同时是结果目录名，无 / 不需替换）
MODEL_NAME = {"base": "sweval-base", "plugin": "sweval-plugin"}

# 归档的 agent 产物（start_run 会截断覆盖，重试前必须移走）
_AGENT_ARTIFACTS = ("agent.jsonl", "stderr.txt", "run.log")


class EnvPrepAbort(RuntimeError):
    """轮环境准备失败且决策为 abort：中止 run（run 层捕获走 _abort_run）。"""


def _fmt_clock(sec: float) -> str:
    """秒 → 1:23:45 / 12:34 形式（计时器显示用）。"""
    sec = int(sec)
    h, rem = divmod(sec, 3600)
    m, s = divmod(rem, 60)
    if h:
        return "%d:%02d:%02d" % (h, m, s)
    return "%d:%02d" % (m, s)


class _AgentTimer(object):
    """agent 运行计时器（问题五-A）：终端末行每秒刷新，轮结束清除。

    仅 sys.stderr 为 TTY 时启用（输出重定向/CI 场景零干扰）；daemon
    线程 + Event.wait(1.0) 每秒醒一次刷末行。agent 子进程期间终端
    静默（opencode stdout/stderr 直连文件），末行归计时器独占，无
    相互踩踏。所有 write 异常自吞（终端被关也不影响主流程）。
    """

    def __init__(self, label: str, total_s: int) -> None:
        self._label = label
        self._total_s = int(total_s) if total_s else 0
        self._t0 = 0.0
        self._stop_evt = None  # type: Optional[threading.Event]
        self._thread = None  # type: Optional[threading.Thread]
        try:
            self._active = bool(sys.stderr.isatty())
        except Exception:
            self._active = False

    def start(self) -> None:
        if not self._active:
            return
        self._t0 = time.monotonic()
        self._stop_evt = threading.Event()
        self._thread = threading.Thread(target=self._loop, daemon=True)
        self._thread.start()

    def _loop(self) -> None:
        evt = self._stop_evt
        while evt is not None and not evt.wait(1.0):
            try:
                line = "%s agent 运行中 %s" % (
                    self._label, _fmt_clock(time.monotonic() - self._t0))
                if self._total_s > 0:
                    line += " / %s" % _fmt_clock(self._total_s)
                sys.stderr.write("\r\x1b[2K" + line)
                sys.stderr.flush()
            except Exception:
                return

    def stop(self) -> None:
        """清行收尾（try/finally 保证 agent 结束/超时/异常都不留残行）。"""
        if self._thread is not None and self._stop_evt is not None:
            self._stop_evt.set()
            self._thread.join(timeout=2.0)
            self._thread = None
        if self._active:
            try:
                sys.stderr.write("\r\x1b[2K")
                sys.stderr.flush()
            except Exception:
                pass


def _env_fail_decision(iid: str, arm: str, reason: str,
                       on_env_fail: Optional[Any],
                       logger: Optional[logging.Logger]) -> str:
    """轮准备失败决策收敛：回调异常/返回非法值/缺回调 → abort（严格化）。"""
    if on_env_fail is None:
        if logger is not None:
            logger.warning("[env] %s/%s 无交互回调，轮环境准备失败按中止处理：%s",
                           arm, iid, reason)
        return "abort"
    try:
        decision = on_env_fail(iid, arm, reason)
    except Exception as e:  # 交互本身崩溃：严格化
        if logger is not None:
            logger.warning("[env] on_env_fail 回调异常（按中止处理）：%s", e)
        return "abort"
    if decision not in ("fallback", "warn", "skip", "abort"):
        if logger is not None:
            logger.warning("[env] on_env_fail 返回非法决策 %r（按中止处理）",
                           decision)
        return "abort"
    return decision


def _env_fail_outcome(arm_dir: Path, run_id: str, arm: str,
                      instance_id: str, started: float, tag: str,
                      reason: str, error: Exception,
                      on_env_fail: Optional[Any],
                      logger: Optional[logging.Logger],
                      round_no=None) -> Dict[str, Any]:
    """轮环境准备失败统一处置（容器启动 / bare venv 预建同构）。

    走 run 层 on_env_fail 决策链（E-plan §4.7-(4)）：abort →
    EnvPrepAbort 上抛（run 层 _abort_run 留现场）；容器模式无宿主
    执行路径（tasks.json 瘦身后无 workdir 可回退），fallback/warn 档
    降级为 skip 占位（留 WARNING 痕），reason 如实（D9）。

    调用约定：容器启动失败分支须先 adapter.attach(None)（start 内部
    已自 teardown）；venv 预建失败分支由外层 finally 收容器。
    """
    decision = _env_fail_decision(instance_id, arm, str(error),
                                  on_env_fail, logger)
    if decision == "abort":
        raise EnvPrepAbort("%s 轮环境准备失败（%s）：%s" % (tag, reason, error))
    if decision != "skip" and logger is not None:
        logger.warning(
            "%s 轮环境准备失败（%s，决策=%s 无宿主回退路径，降级为"
            "skip 占位）：%s", tag, reason, decision, error)
    return _finish(arm_dir, run_id, arm, instance_id, started,
                   state_mod.STATE_ENV_ERROR, reason, None, [],
                   0, _no_eval(), None, None, logger, round_no=round_no)


def run_arm(run_id: str, arm: str, task: Dict[str, str], prompt: str,
            eval_dataset: Path, adapter: AgentAdapter,
            agent_timeout: int, eval_timeout: int,
            max_retries: int, model: Optional[str],
            eval_seq_state: Dict[str, int],
            env_mode: str = "ready",
            round_no=None,
            on_env_fail: Optional[Any] = None,
            logger: Optional[logging.Logger] = None) -> Dict[str, Any]:
    """跑一个 arm，返回 result dict（同时已落盘 result.json/eval_result.json）。

    - task 键：instance_id / image / image_id / prompt（tasks.json 瘦身
      条目原样，§3.4）。容器链取 task["image"]（两模式同镜像）
    - eval_dataset：work/<sid>/eval.jsonl 的路径（swebench --dataset_name）
    - eval_seq_state：{"seq": int}，run 级 eval 序号（run.py 持久化到
      run.json，跨 resume 延续），保证 eval_run_id 全局唯一
    - env_mode：ready=镜像原生环境零准备；bare=同链路建容器后于
      /testbed 内预建空 venv（D6，prepare_bare_venv 改写注入表，exec
      后端键覆盖=等价旧 env_ctx 注入语义）
    - round_no：轮次号（>=1 整数）。多轮实验维度：产物落
      <arm>/<iid>/round-N/，result 带 round 键，日志 tag 带 #N。
      None=旧平铺布局（历史 run 只读兼容；新 run 一律传 int）
    - on_env_fail：轮环境准备失败回调 (iid, arm, reason) -> "fallback"/
      "warn"/"skip"/"abort"（run 层交互决策，E-plan §4.7-(4)）。容器
      模式无宿主执行路径（无 workdir 可回退），fallback/warn 档降级
      为 skip 占位（留痕见 _env_fail_outcome）
    """
    instance_id = task["instance_id"]
    arm_dir = paths.arm_dir(run_id, arm, instance_id, round_no)
    paths.ensure(arm_dir)
    # 日志 tag：多轮时带 #N（round 1 与 round 2 的日志可区分）
    if round_no is None:
        tag = "[%s/%s]" % (arm, instance_id)
    else:
        tag = "[%s/%s#%d]" % (arm, instance_id, round_no)
    # stats 合并 label：<arm>/<iid>（旧平铺）或 <arm>/<iid>/round-N（多轮），
    # 与 merge_run_library 的目录推导口径一致
    if round_no is None:
        merge_label = "%s/%s" % (arm, instance_id)
    else:
        merge_label = "%s/%s/round-%d" % (arm, instance_id, round_no)
    # 按轮隔离 env：本 arm 的 reset / read / agent 子进程共用同一作用域
    arm_env = component_registry.isolation_env(arm_dir)
    started = time.monotonic()

    # ---- 1. 起点环境 --------------------------------------------------------
    # 两模式同链路建任务容器（编排层 owns，D11）——镜像=task["image"]
    # （在场性已由 taskset activate 的加载断言保证），挂载=三方声明聚合
    # （D10「谁依赖谁声明」：适配器声明 CLI/配置/会话存储，组件声明运
    # 行时依赖，编排层补 arm_dir rw 证据目录），attach 绑定后 start
    # （探测注入）。ready 零准备（环境镜像原生）；bare 差异仅在 1.5
    # ——容器内预建空 venv（D6）。基线快照由 adapter.start_run 内部前
    # 置（D5）。失败走 on_env_fail 决策链（D9：reason 如实=容器故障
    # 源）。
    mounts = list(adapter.container_mounts())
    mounts.extend(component_registry.container_mounts_all())
    mounts.append((arm_dir, True))
    container = TaskContainer(
        task["image"],
        container_name(run_id, arm, instance_id, round_no),
        aggregate_mounts(mounts), logger=logger)
    adapter.attach(container)
    try:
        container.start()
    except ContainerError as e:
        # start 内部已自 teardown 防残容器；attach(None) 解绑防
        # 适配器携带已死句柄
        adapter.attach(None)
        return _env_fail_outcome(arm_dir, run_id, arm, instance_id, started,
                                 tag, "container_start_failed", e,
                                 on_env_fail, logger, round_no=round_no)

    # 容器生命周期铁律（§2.4 末行）：容器启动成功后的全部路径（含
    # return / 上抛）都经 finally 收容器——agent 挂/超时/
    # KeyboardInterrupt/CounterError 均不留残容器；teardown 幂等，
    # 正常路径 4.5 节已收则此处 no-op。
    try:
        # ---- 1.5 轮环境准备（E-plan §4.4，bare 分支）---------------------
        # bare：容器内预建空 venv（D6，TaskContainer.prepare_bare_venv）
        # ——注入表改写为 VIRTUAL_ENV/PATH，exec 后端键覆盖=等价旧
        # env_ctx 最高优先级，task_loop 不再组装注入 env。预建失败与
        # 容器启动失败同构处置（_env_fail_outcome；失败禁止本地静默，
        # 回报 run 层 on_env_fail 交互决策 §4.7-(4)）。
        # ready 零准备：环境镜像原生，注入表由容器 start() 探测、exec
        # 后端键覆盖。
        if env_mode == "bare":
            try:
                container.prepare_bare_venv()
            except ContainerError as e:
                return _env_fail_outcome(arm_dir, run_id, arm, instance_id,
                                         started, tag, "bare_venv_failed",
                                         e, on_env_fail, logger,
                                         round_no=round_no)

        # ---- 2. 清计数器（唯一中止条件） -----------------------------------
        # env 已重定向：只清 arm 目录内的库，全局库不被触碰（等路径
        # 挂载下 arm 隔离库即宿主路径，时序隔离无并发）
        component_registry.reset_all(env=arm_env, logger=logger)
        # CounterError 上抛 → run 中止

        # ---- 3. agent 尝试循环 ----------------------------------------------
        # 执行目录恒容器内 testbed（D4：镜像原生仓库，两模式同链路）
        run_workdir = str(container.task_dir)
        attempts: List[Dict[str, Any]] = []
        rr = None
        while True:
            # 组件开关：plugin 轮 env 全开；base 轮组件 env 全关 +
            # 框架级全关 flag（opencode --pure，归 AgentAdapter）
            argv_extra = ([] if arm == "plugin"
                          else list(adapter.framework_all_off()))
            if model:
                argv_extra = argv_extra + ["--model", model]
            env = component_registry.switch_env(arm == "plugin")
            # 无条件覆盖：防用户预置值让记录误落全局库。PATH/VIRTUAL_ENV/
            # HOME 等执行环境键由 TaskContainer.exec 后端注入覆盖（等价
            # 旧 env_ctx 最高优先级），此处只管组件计数库隔离键
            env.update(arm_env)
            timer = _AgentTimer(tag, agent_timeout)
            timer.start()
            try:
                rr = adapter.start_run(
                    prompt, run_workdir, str(arm_dir),
                    env=env, argv_extra=argv_extra,
                    timeout=agent_timeout + AGENT_SLACK_S)
            finally:
                timer.stop()
            attempts.append({
                "n": len(attempts) + 1,
                "status": rr.status,
                "error_kind": rr.error_kind,
                "rc": rr.rc,
                "duration_s": rr.duration_s,
            })
            if logger is not None:
                logger.info("%s agent 第 %d 次尝试: status=%s kind=%s "
                            "rc=%d %.1fs", tag, len(attempts),
                            rr.status, rr.error_kind, rr.rc, rr.duration_s)
            if not retry_mod.should_retry(rr.status, rr.error_kind,
                                          len(attempts), max_retries):
                break
            if logger is not None:
                logger.warning("%s 可重试失败，归档第 %d 次尝试后重试",
                               tag, len(attempts))
            _archive_attempt(arm_dir, len(attempts))
            # 重试：rebuild=删旧容器按同镜像同挂载重建，fresh=镜像态
            # （含烘焙产物，宿主层的 overlay 重放自然退役）；基线快照
            # 由 adapter.start_run 内部重新前置。bare 的 venv 在
            # /testbed 内，随 fresh 消亡须重预建。重试中不再走
            # on_env_fail 决策链——启动时已决策过，失败直接记 env_error
            try:
                container.rebuild()
            except ContainerError as e:
                if logger is not None:
                    logger.error("%s 重试时容器重建失败：%s", tag, e)
                return _finish(arm_dir, run_id, arm, instance_id,
                               started, state_mod.STATE_ENV_ERROR,
                               "container_rebuild_failed", None,
                               attempts, 0, _no_eval(), None, None,
                               logger, round_no=round_no)
            if env_mode == "bare":
                try:
                    container.prepare_bare_venv()
                except ContainerError as e:
                    if logger is not None:
                        logger.error("%s 重试时 bare venv 重建失败：%s",
                                     tag, e)
                    return _finish(arm_dir, run_id, arm, instance_id,
                                   started, state_mod.STATE_ENV_ERROR,
                                   "bare_venv_failed", None, attempts,
                                   0, _no_eval(), None, None, logger,
                                   round_no=round_no)
            component_registry.reset_all(env=arm_env, logger=logger)
            # CounterError 上抛 → run 中止

        # ---- 4. 末次处理：patch / usage / counters / collect ---------------
        if rr.status == "timeout":
            # 超时轮：exec 客户端被 kill 后容器内 agent 孤儿进程仍在写
            # （collect 与其 race），且容器销毁后变更即丢——跳过 collect，
            # patch 置空（eval 对空 patch 自然跳过，状态归 timeout），
            # 孤儿进程随 finally teardown 消亡
            if logger is not None:
                logger.warning("%s 超时轮跳过 collect_diff（孤儿进程 "
                               "race，patch 置空）", tag)
            patch_text = ""
        else:
            try:
                patch_text = adapter.collect_diff(run_workdir)
            except AgentError as e:
                if logger is not None:
                    logger.error("%s collect_diff 失败: %s", tag, e)
                return _finish(arm_dir, run_id, arm, instance_id, started,
                               state_mod.STATE_ENV_ERROR, "git_error", None,
                               attempts, 0, _no_eval(), None, None, logger,
                               round_no=round_no)
        atomic.write_text(arm_dir / "patch.diff", patch_text)
        patch_chars = len(patch_text)

        usage_dict = None
        try:
            usage_dict = _usage_to_dict(adapter.read_usage(rr))
        except Exception as e:  # usage 读失败仅 WARN，不影响状态判定
            if logger is not None:
                logger.warning("%s read_usage 失败（usage.json 记 null）: %s",
                               tag, e)
        atomic.write_json(arm_dir / "usage.json", usage_dict)

        counters_ok = True
        try:
            # read_summaries 只读不清（token-compressor-summary.json 落
            # arm_dir）；env=arm_env 读本 arm 隔离库，与 agent 子进程写入
            # 的库一致
            component_registry.read_summaries(arm_dir, env=arm_env,
                                              logger=logger)
        except CounterError as e:
            counters_ok = False
            if logger is not None:
                logger.warning(
                    "%s read_summaries 失败（将判 metrics_partial）: %s",
                    tag, e)

        # M5 采集（必须在收尾 reset 清库之前）：插件运行日志切分归档，
        # 产物落 arm_dir（token-compressor-plugin.log）
        try:
            component_registry.collect_all(arm_dir, logger)
        except Exception as e:  # 采集失败仅 WARN，不回滚已有产物
            if logger is not None:
                logger.warning("%s 插件采集失败（仅 WARN）: %s", tag, e)

        # w9 压缩信息汇总（仅插件轮）：读 arm 隔离库 stats +
        # 插件日志 → arm_dir/compression-report.md。必须先于收尾
        # reset（stats clear 清库）。
        if arm == "plugin":
            try:
                compreport.write_report(arm_dir, run_id, instance_id, logger,
                                        adapter=adapter)
            except Exception as e:  # 汇总失败仅 WARN，不影响轮状态
                if logger is not None:
                    logger.warning("%s 压缩信息汇总失败（仅 WARN）：%s",
                                   tag, e)

        # ---- 4.5 收尾还原基线备 eval ---------------------------------------
        # teardown=删容器（新鲜基线语义：代码与环境归零，比宿主
        # clean -fdx 更彻底；孤儿进程随容器消亡）。teardown 幂等
        # 不抛（失败仅 WARN——收尾清理不能推翻任务结果），异常路径由
        # 外层 finally 兜底。
        container.teardown()
        if logger is not None:
            logger.info("[teardown] %s 完成（新鲜基线）",
                        container.name)

        # ---- 5. swebench eval -----------------------------------------------
        eval_info = _run_eval(arm_dir, run_id, arm, instance_id, patch_text,
                              eval_dataset, rr, eval_timeout, eval_seq_state,
                              logger, tag=tag)

        # ---- 6. 分类 + metrics_partial 覆盖 + 落盘 --------------------------
        final_state, reason = state_mod.classify(
            rr.status, rr.error_kind, patch_chars,
            eval_info["resolved"], eval_info["detail"] or None)
        final_state, reason, base_state = state_mod.apply_metrics_partial(
            final_state, reason, counters_ok)

        result = _finish(arm_dir, run_id, arm, instance_id, started,
                         final_state, reason, base_state, attempts,
                         patch_chars, eval_info, usage_dict, rr, logger,
                         round_no=round_no)
        if logger is not None:
            logger.info("%s arm 完成: state=%s reason=%s patch=%d chars "
                        "eval_ran=%s", tag, final_state, reason,
                        patch_chars, eval_info["ran"])

        # ---- 7. 收尾：stats 库回归全局 → reset 清残留（result.json 已写
        # 好）顺序铁律：合并必须先于 reset——收尾 reset 的 stats clear 清
        # 轮库三表，先清后合只能合到空库（20261110 三 run 压缩记录因此
        # 未回归全局 stats list）。合并抛异常 → 跳过本轮收尾清库（数据留
        # 轮库等 run 收尾 merge_run_stats 兜底；每次开始 reset 保证 resume
        # 重跑不串味）；reset 自身失败仍中止 run（R9 归因边界）。
        merged_ok = True
        # 轮库路径经组件反查（P2.2：isolation_env 注入键名即落点契约，
        # 归 token-compressor 组件；无持久库的组件 → None 跳过轮收尾合并）。
        # 合并入口直连注册表（P3 弃 statsmerge 转发壳）。
        arm_db = component_registry.arm_library(arm_env)
        if arm_db is not None:
            try:
                counts = component_registry.merge_arm_library(
                    arm_db, merge_label, logger)
                reason = counts.get("skipped_reason")
                if logger is not None:
                    if reason is not None:
                        logger.info("%s stats 轮收尾合并跳过：%s",
                                    tag, reason)
                    elif counts.get("stats_rows", 0) > 0:
                        logger.info(
                            "%s stats 轮收尾合并：stats %d 行",
                            tag,
                            counts.get("stats_rows", 0))
            except Exception as e:
                merged_ok = False
                if logger is not None:
                    logger.warning(
                        "%s stats 轮收尾合并失败（仅 WARN；跳过"
                        "收尾清库保留数据，run 收尾兜底合并）：%s",
                        tag, e)
        if merged_ok:
            try:
                component_registry.reset_all(env=arm_env, logger=logger)
            except CounterError:
                if logger is not None:
                    logger.error("%s 收尾 reset_counters 失败，中止 run",
                                 tag)
                raise
        return result
    finally:
        # 容器生命周期兜底（§2.4 末行）：teardown 幂等（正常路径 4.5
        # 已收则 no-op）；attach(None) 解绑防适配器携带已死容器句柄
        # 影响后续 arm（各 arm/warmup 各自重新 attach 绑定）
        container.teardown()
        adapter.attach(None)


# ---------------------------------------------------------------------------
# 内部函数
# ---------------------------------------------------------------------------

def _archive_attempt(arm_dir: Path, attempt_no: int) -> None:
    """把本次 agent 产物移入 attempts/attempt-N/（start_run 会截断覆盖）。"""
    dest = arm_dir / "attempts" / ("attempt-%d" % attempt_no)
    dest.mkdir(parents=True, exist_ok=True)
    for name in _AGENT_ARTIFACTS:
        src = arm_dir / name
        if src.exists():
            src.replace(dest / name)


def _no_eval() -> Dict[str, Any]:
    """eval 未跑的占位信息。"""
    return {"ran": False, "run_id": None, "resolved": None,
            "duration_s": 0.0, "detail": ""}


def _usage_to_dict(usage: Any) -> Optional[Dict[str, Any]]:
    """Usage 对象 → dict（读失败由调用方兜 null）。"""
    if usage is None:
        return None
    try:
        return dataclasses.asdict(usage)
    except TypeError:
        return dict(vars(usage))


def _run_eval(arm_dir: Path, run_id: str, arm: str, instance_id: str,
              patch_text: str, eval_dataset: Path,
              rr: Any, eval_timeout: int,
              eval_seq_state: Dict[str, int],
              logger: Optional[logging.Logger],
              tag: Optional[str] = None) -> Dict[str, Any]:
    """决定是否跑 swebench 并执行；返回 {ran, run_id, resolved, duration_s, detail}。

    跳过条件（M4 §4）：agent 超时 / error_kind∈ENV_ERROR_KINDS / patch 空。
    tag 为日志前缀（run_arm 传入轮 tag）；None 时按 [arm/iid] 兜底。
    """
    if tag is None:
        tag = "[%s/%s]" % (arm, instance_id)
    if rr.status == "timeout" or (
            rr.error_kind is not None and
            rr.error_kind in state_mod.ENV_ERROR_KINDS):
        info = _no_eval()
        info["detail"] = "agent_" + ("timeout" if rr.status == "timeout"
                                     else str(rr.error_kind))
        return info
    if not patch_text:
        info = _no_eval()
        info["detail"] = "no_patch"
        return info

    eval_seq_state["seq"] = eval_seq_state.get("seq", 0) + 1
    eval_run_id = "%s--%s--%s--e%d" % (run_id, arm, instance_id,
                                       eval_seq_state["seq"])
    model_name = MODEL_NAME[arm]

    # preds.jsonl 手写：patch 可能含非 UTF-8 来源字节，必须 ensure_ascii=True
    preds_path = arm_dir / "preds.jsonl"
    record = {"instance_id": instance_id,
              "model_name_or_path": model_name,
              "model_patch": patch_text}
    with open(str(preds_path), "w", encoding="utf-8", newline="\n") as f:
        f.write(json.dumps(record, ensure_ascii=True) + "\n")

    argv = ["python3", "-m", "swebench.harness.run_evaluation",
            "--predictions_path", str(preds_path),
            "--dataset_name", str(eval_dataset),
            "--run_id", eval_run_id,
            "--instance_ids", instance_id,
            "--max_workers", "1",
            "--timeout", str(eval_timeout)]
    if logger is not None:
        logger.info("%s swebench eval: run_id=%s timeout=%ds",
                    tag, eval_run_id, eval_timeout)
    proc = subproc.run(argv, cwd=str(arm_dir),
                       timeout=eval_timeout + EVAL_SLACK_S, logger=logger)
    atomic.write_text(arm_dir / "eval.log",
                      proc.stdout + "\n--- stderr ---\n" + proc.stderr)

    resolved = None
    detail = None
    if proc.timed_out:
        detail = "timeout"
    elif proc.rc != 0:
        detail = "failed"
    else:
        resolved, detail = _parse_eval_resolved(
            arm_dir, eval_run_id, model_name, instance_id)

    info = {"ran": True, "run_id": eval_run_id, "resolved": resolved,
            "duration_s": proc.duration_s, "detail": detail or ""}
    atomic.write_json(arm_dir / "eval_result.json", info)
    if logger is not None:
        logger.info("%s eval 结果: resolved=%s detail=%s %.1fs",
                    tag, resolved, info["detail"],
                    proc.duration_s)
    return info


def _parse_eval_resolved(arm_dir: Path, eval_run_id: str, model_name: str,
                         instance_id: str) -> Any:
    """从 swebench 产物解析 resolved。返回 (bool|None, detail|None)。

    主路径：logs/evaluation/<eval_run_id>/<model>/<iid>/report.json 的
    "resolved" 键；兜底：results.json 的三种历史格式。全部失败 →
    (None, "unparsed")（上层归 env_error，不猜结果）。
    """
    eval_root = arm_dir / "logs" / "evaluation" / eval_run_id

    report = eval_root / model_name / instance_id / "report.json"
    resolved = _read_report_resolved(report)
    if resolved is not None:
        return resolved, None

    results = eval_root / "results.json"
    if results.exists():
        try:
            data = json.loads(results.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            data = None
        if isinstance(data, dict):
            # 格式 A：{iid: {"resolved": bool}}
            entry = data.get(instance_id)
            if isinstance(entry, dict) and isinstance(entry.get("resolved"), bool):
                return entry["resolved"], None
            # 格式 B：{iid: "RESOLVED"/"UNRESOLVED"}
            if isinstance(entry, str):
                return entry.strip().upper() == "RESOLVED", None
            # 格式 C：{"resolved_ids": [...]}
            ids = data.get("resolved_ids")
            if isinstance(ids, list):
                return instance_id in [str(x) for x in ids], None
    return None, "unparsed"


def _read_report_resolved(report: Path) -> Optional[bool]:
    if not report.exists():
        return None
    try:
        data = json.loads(report.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if not isinstance(data, dict):
        return None
    value = data.get("resolved")
    if isinstance(value, bool):
        return value
    return None


def _finish(arm_dir: Path, run_id: str, arm: str, instance_id: str,
            started: float, final_state: str, reason: str,
            base_state: Optional[str], attempts: List[Dict[str, Any]],
            patch_chars: int, eval_info: Dict[str, Any],
            usage_dict: Optional[Dict[str, Any]], rr: Any,
            logger: Optional[logging.Logger],
            round_no=None) -> Dict[str, Any]:
    """组装并原子落盘 result.json；返回同一 dict 给 run.py 汇总。

    round_no 非 None 时 result 带 round 键（轮号，1-based）；历史
    run 的旧 result 无该键，读取方按 1 兜底。
    """
    result = {
        "schema_version": RESULT_SCHEMA_VERSION,
        "run_id": run_id,
        "arm": arm,
        "instance_id": instance_id,
        "state": final_state,
        "reason": reason,
        "attempts": attempts,
        "patch_chars": patch_chars,
        "eval": {
            "ran": eval_info["ran"],
            "run_id": eval_info["run_id"],
            "resolved": eval_info["resolved"],
            "duration_s": eval_info["duration_s"],
            "detail": eval_info["detail"],
        },
        "usage": usage_dict,
        "agent_duration_s": rr.duration_s if rr is not None else 0.0,
        "wall_duration_s": round(time.monotonic() - started, 3),
    }
    if round_no is not None:
        result["round"] = round_no
    if base_state is not None:
        result["base_state"] = base_state
    atomic.write_json(arm_dir / "result.json", result)
    return result
