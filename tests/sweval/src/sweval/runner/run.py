# Copyright (c) KylinSoft Co., Ltd. 2026.All rights reserved.
# sweval is licensed under MIT LICENSE.
# See LICENSE file for more details.

# -*- coding: utf-8 -*-
"""run 生命周期编排 + resume 断点续跑 + gc 磁盘回收（M4 §2/§8/§9）。

生命周期 8 步（M4 §2 表）：
1. run_id 分配（<UTC>-<6hex>；目录已存在拒，除非 --overwrite）
2. 强制复查环境 #19~24（WARN 升 FAIL；#23 非 deep 时 SKIP，由预热兜底）
3. taskset.activate → work/<sid>/
4. run.json 初始化 + M6 指纹采集（当时环境快照）+ 预热轮
   （失败仅 WARN 继续；reset 失败=中止）
5. 逐任务串行（base → plugin；单 arm 失败不中止）
6. run 有效性判定（§6）
7. 组件库合并（各 arm 隔离库合并进全局默认库，best-effort）→
   taskset.release → R13 清 arm 级残留（§8）
8. M5 指标组装（metrics.json + run.json 摘要镜像，决策 5/7）
   + M6 summary 落盘（summary.json / summary.md，gate 门槛）
   + 统计打印

计数器生命周期：
- run 期间各 arm 独立隔离库（arm_isolation_env 重定向到 arm 目录），
  全局默认库 run 期间不被触碰；
- resume 进入时不再清全局库（旧逻辑会毁掉已合并进全局库的数据）；
- _finalize / _refresh_metrics 收尾把各 arm 库合并进全局库
  （组件库合并 merge_run_library，session 幂等，best-effort）；
- 全局库不清。

中断语义：
- KeyboardInterrupt → status=interrupted，不 release（保留现场供 resume），rc=130
- CounterError（reset 失败，R9 归因串味风险）→ status=aborted + aborted_reason，
  同样不 release，rc=1
- EnvPrepAbort（轮环境准备失败且决策 abort，E-plan §4.7-(4)）→ 同 aborted
- resume 粒度 = arm：只补 state∈{timeout, env_error} 或 result.json 缺失的 arm

环境失败处置（容器执行路线 T2：故障源从宿主环境提取换为容器启动/
探活/venv 预建，D9 reason 如实反映）：启动前汇总交互退役——环境来自
镜像原生（在场性由 taskset activate 的加载断言保证），全部任务照常进
容器执行；轮内 on_env_fail 决策链保留（--env-fallback ask/auto/warn/
skip/abort，非 TTY 的 ask 退化 auto），事件留痕 env_events → run.json
env_fallback/env_warned/env_skipped 供 _finalize 收尾汇总。abort 决策
上抛 EnvPrepAbort → run/resume 同 aborted 留现场。

退出码说明（runner 侧复用 core.exitcode 数字的本地语义，与全局语义不同）：
- 3 = run_id 目录已存在（复用 EXIT_SHA256 数字）
- 4 = activate 失败（复用 EXIT_DISK 数字）
"""
import argparse
import datetime
import json
import logging
import re
import secrets
import shutil
import sys
import time
import traceback
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from ..agent import AgentAdapter
from ..agent import registry as agent_registry
from ..component import registry as component_registry
from ..component.base import CounterError
from ..core import atomic, exitcode, paths
from ..core.log import attach_console, get_logger
from ..env import checks as env_checks
from ..metrics import build as metrics_build
from ..report import aggregate as aggregate_mod
from ..report import console as console_mod
from ..report import fingerprint as fingerprint_mod
from ..core.checks import LEVEL_FAIL, LEVEL_WARN
from ..taskset import store
from ..taskset.commands import activate as activate_cmd
from ..taskset.commands import release as release_cmd
from . import state as state_mod
from . import task_loop
from . import warmup as warmup_mod
from .task_loop import EnvPrepAbort

RUN_SCHEMA_VERSION = 2  # v2：+fingerprint 段（M6 §3；v1 旧 run 无指纹→gate 否决）

# 环境复查范围（M4 §2 步 2：#19 opencode / #20 token-compressor /
# #21 rtk / #22 plugin_file / #23 plugin_loaded / #24 rtk_permission）
_ENV_CHECK_IDS = (19, 20, 21, 22, 23, 24)
_PRECHECK_SKIP_IDS = (23,)  # 非 deep 时 SKIP，由预热轮兜底

_ARMS = ("base", "plugin")
_RESUME_STATES = ("timeout", "env_error")  # 可补跑状态（metrics_partial 不补）


def _utc_now() -> str:
    return datetime.datetime.utcnow().strftime("%Y-%m-%dT%H:%M:%SZ")


def _new_run_id() -> str:
    """<UTC:%Y%m%dT%H%M%S>-<6hex>（同 session 格式，M4 §2）。"""
    stamp = datetime.datetime.utcnow().strftime("%Y%m%dT%H%M%S")
    return "%s-%s" % (stamp, secrets.token_hex(3))


def _split_ids(raw: str) -> List[str]:
    return [x.strip() for x in (raw or "").split(",") if x.strip()]


# ---------------------------------------------------------------------------
# E-plan §4.7：任务 conda 环境不可用的处置（失败不静默，五层交互的
# run 层部分：启动前汇总询问 → CLI 模式分流 → 中途单任务询问 → 收尾汇总）
# ---------------------------------------------------------------------------

_ENV_MODES = ("ask", "auto", "warn", "skip", "abort")


def _env_fallback_mode(args: Any, default: str = "ask") -> str:
    """读 --env-fallback（resume 未显式给时沿用 run.json config）。"""
    mode = str(getattr(args, "env_fallback", None) or default)
    return mode if mode in _ENV_MODES else default


def _env_mode(args: Any, default: str = "ready") -> str:
    """读 --env-mode（resume 未显式给时沿用 run.json config）。"""
    mode = str(getattr(args, "env_mode", None) or default)
    return mode if mode in ("ready", "bare") else default


def _ask_env(prompt_text: str, mode: str, run_logger: logging.Logger,
             allow_warn: bool = True) -> str:
    """环境处置决策收敛（§4.7-(3)）：mode 分流 + ask 的 TTY/非 TTY 分流。

    返回 fallback/warn/skip/abort；ask 且非 TTY 退化 auto（回退纯代码）
    + 显眼 WARNING——绝不静默卡死。

    allow_warn=False（activate 阶段：环境根本没提取出来，无环境可带）
    时 warn 档降级为 fallback 并给 WARNING，交互提示也不列 [w]。
    """
    if mode == "warn":
        if allow_warn:
            return "warn"
        sys.stderr.write("WARNING: --env-fallback=warn 但环境未提取成功，"
                         "无环境可带，降级为回退纯代码模式\n")
        run_logger.warning("[env] warn 档遇 activate 阶段环境缺失，降级 fallback")
        return "fallback"
    if mode == "auto":
        return "fallback"
    if mode == "skip":
        return "skip"
    if mode == "abort":
        return "abort"
    if not sys.stdin.isatty():
        sys.stderr.write("WARNING: --env-fallback=ask 但 stdin 非 TTY，"
                         "退化为 auto（回退纯代码模式继续）\n")
        run_logger.warning("[env] ask 模式遇非 TTY，退化 auto")
        return "fallback"
    choices = "[f]/[w]/[s]/[a]" if allow_warn else "[f]/[s]/[a]"
    invalid = ("f=回退纯代码 w=带警告继续用已就绪环境 s=跳过 a=中止"
               if allow_warn else "f=回退纯代码 s=跳过 a=中止")
    while True:
        sys.stderr.write("%s\n处置 %s：" % (prompt_text, choices))
        sys.stderr.flush()
        line = sys.stdin.readline()
        choice = (line or "").strip().lower()
        if choice in ("f", "fallback"):
            return "fallback"
        if allow_warn and choice in ("w", "warn"):
            return "warn"
        if choice in ("s", "skip"):
            return "skip"
        if choice in ("a", "abort"):
            return "abort"
        sys.stderr.write("无效输入 %r（%s）\n" % (choice, invalid))


def _make_on_env_fail(mode: str, env_events: List[Dict[str, Any]],
                      run_logger: logging.Logger):
    """轮准备失败回调工厂（§4.7-(4)：run 中途单任务交互）。"""
    def on_env_fail(iid: str, arm: str, reason: str) -> str:
        sys.stderr.write("\nWARNING: 任务 %s %s 轮环境准备失败：%s\n"
                         % (iid, arm, reason))
        decision = _ask_env(
            "任务 %s %s 轮处置：[f] 该轮回退纯代码（两轮不对称，该任务对照"
            "结论无效） / [w] 带警告继续用已就绪环境（仅导入烟测未通过时"
            "有效，该任务证据强度降级） / [s] 跳过记 env_error"
            " / [a] 中止 run" % (iid, arm),
            mode, run_logger)
        env_events.append({"instance_id": iid, "arm": arm, "phase": "run",
                           "reason": reason, "decision": decision})
        if decision == "fallback":
            sys.stderr.write("WARNING: %s %s 轮回退纯代码模式——两轮环境"
                             "不对称，该任务对照结论无效\n" % (iid, arm))
        elif decision == "warn":
            sys.stderr.write("WARNING: %s %s 轮带警告继续——环境验收未通过，"
                             "该任务证据强度降级（run.json env_warned 留痕）\n"
                             % (iid, arm))
        run_logger.info("[env] 中途处置 %s/%s → %s：%s", arm, iid,
                        decision, reason)
        return decision
    return on_env_fail


# ---------------------------------------------------------------------------
# run 主入口
# ---------------------------------------------------------------------------

def run(args: Any, logger: Optional[logging.Logger] = None) -> int:
    ids = _split_ids(getattr(args, "ids", "") or "")
    model = getattr(args, "model", None) or None
    eval_timeout = int(getattr(args, "eval_timeout", 900))
    retries = int(getattr(args, "retries", 1))
    no_warmup = bool(getattr(args, "no_warmup", False))
    overwrite = bool(getattr(args, "overwrite", False))
    repeat = int(getattr(args, "repeat", 1) or 1)
    jobs = int(getattr(args, "jobs", 1) or 1)
    env_fallback = _env_fallback_mode(args)
    env_mode = _env_mode(args)
    # P3 对外开关：--agent / --component（CLI choices 已按注册表校验；
    # getattr 默认兼容不经 CLI 的库调用）。component 当前仅作选择
    # 记录（注册表单组件下「选择」与「全量遍历」等价，多组件注册时
    # 的启用过滤届时落地——绞杀式不预做设计）。
    agent_name = str(getattr(args, "agent", None) or "opencode")
    component_name = str(getattr(args, "component", None) or "token-compressor")
    # bare 默认 3600：agent 要自建 venv + 装依赖，1800 常不够（用户
    # 要求 bare 抬高超时）；显式 --agent-timeout 时以用户值为准
    agent_timeout = int(getattr(args, "agent_timeout", None)
                        or (3600 if env_mode == "bare" else 1800))

    # 多轮实验（repeat N）：每任务 N 轮串行重复（同任务轮次相邻执行，
    # base/plugin 轮内对照、轮间重复采样）；jobs 恒 1（并行不在多轮
    # 方案范围）
    if repeat < 1:
        sys.stderr.write("--repeat 必须 >= 1\n")
        return exitcode.EXIT_ARGS
    if jobs != 1:
        sys.stderr.write("当前仅支持 --jobs 1（并行不在多轮方案范围）\n")
        return exitcode.EXIT_ARGS

    # ---- 步 1：run_id 分配 --------------------------------------------------
    run_id = _new_run_id()
    rd = paths.run_dir(run_id)
    if rd.exists():
        if not overwrite:
            # runner 侧本地语义：run_id 冲突（数字复用全局 EXIT_SHA256=3）
            sys.stderr.write("run 目录已存在：%s（重试或 --overwrite）\n" % rd)
            return 3
        shutil.rmtree(str(rd))
    paths.ensure(rd)
    run_logger = get_logger("sweval.runner", audit_path=rd / "run.log")
    attach_console(run_logger)  # 里程碑实时上终端，全量细节在 run.log
    run_logger.info("run 启动 run_id=%s ids=%s model=%s agent_timeout=%ds "
                    "eval_timeout=%ds retries=%d env_mode=%s repeat=%d",
                    run_id, ids or "(默认全集)", model, agent_timeout,
                    eval_timeout, retries, env_mode, repeat)

    # ---- 步 2：环境复查（WARN 升 FAIL）--------------------------------------
    # adapter 提前创建并注入（P3 --agent：#19 等框架项随之感知选择；
    # 同一实例贯穿指纹 / 预热 / 任务循环）。
    adapter = agent_registry.get_adapter(agent_name)
    results = env_checks.run_checks(only=_ENV_CHECK_IDS, logger=run_logger,
                                    adapter=adapter)
    bad = [r for r in results
           if r.id not in _PRECHECK_SKIP_IDS and r.level in (LEVEL_WARN, LEVEL_FAIL)]
    if bad:
        for r in bad:
            sys.stderr.write("[FAIL] #%d %s —— %s\n" % (r.id, r.name, r.detail))
        sys.stderr.write("环境复查未通过（runner 模式下 WARN 升 FAIL，M4 §2 步 2）\n")
        run_logger.error("环境复查失败：%s", [r.id for r in bad])
        return exitcode.EXIT_FAIL

    # ---- 步 3：激活会话 -------------------------------------------------------
    rc = activate_cmd.run(
        argparse.Namespace(ids=list(ids), skip_verify=False, json=False),
        run_logger)
    if rc != 0:
        # runner 侧本地语义：activate 失败（数字复用全局 EXIT_DISK=4）
        run_logger.error("activate 失败 rc=%d", rc)
        return 4
    session = _resolve_session(ids)
    if session is None:
        run_logger.error("激活后无法收敛唯一会话")
        sys.stderr.write("内部错误：激活成功但会话不唯一\n")
        return exitcode.EXIT_FAIL
    sid, tasks = session
    if not tasks:
        sys.stderr.write("会话 %s 任务清单为空\n" % sid)
        return exitcode.EXIT_FAIL
    eval_dataset = paths.work_dir(sid) / "eval.jsonl"
    run_logger.info("会话 %s 就绪：%d 个任务", sid, len(tasks))

    # ---- 步 4~5：run.json 初始化 + M6 指纹 + 预热 + 任务循环 ------------------
    run_doc: Dict[str, Any] = {
        "schema_version": RUN_SCHEMA_VERSION,
        "run_id": run_id,
        "started_at": _utc_now(),
        "finished_at": None,
        "status": "running",
        "aborted_reason": None,
        "valid": None,
        "invalid_reason": None,
        "warmup": {"ran": False, "ok": None, "duration_s": 0.0},
        "config": {
            "agent_timeout": agent_timeout,
            "eval_timeout": eval_timeout,
            "retries": retries,
            "model": model,
            "ids": ids,
            "repeat": repeat,
            "no_warmup": no_warmup,
            "jobs": jobs,
            "env_fallback": env_fallback,
            "env_mode": env_mode,
            # P3 对外开关的记录（resume 沿用；老 run 无此两键 → 默认名）
            "agent": agent_name,
            "component": component_name,
        },
        "fingerprint": None,
        "session_id": sid,
        "tasks": tasks,
        "results": [],
        "eval_seq": 0,
        "resumes": [],
    }

    # M6 §3 指纹：run 启动时一次性采集当时环境（各子项独立守卫，单项失败
    # 仅 WARN 记 None——缺项留给 gate 否决，指纹不构成 run 的失败条件；
    # schema_version 与起止时间由 aggregate 收尾补进 summary 级指纹）。
    # resume 不重采：重采到的是当前环境而非 run 当时环境，无可比性。
    try:
        run_doc["fingerprint"] = fingerprint_mod.collect(
            model, tasks, adapter, run_logger)
    except Exception as e:
        run_logger.warning("指纹采集异常（仅 WARN，缺项留 gate 否决）：%r",
                           e)
    _save_run(run_doc)

    # 里程碑进度实时上终端（attach_console）；全量细节在 run.log
    sys.stderr.write("run %s 启动：进度见下方输出；全量日志 %s\n"
                     % (run_id, rd / "run.log"))

    # E-plan §4.7-(2) 启动前汇总处置随容器路线退役（tasks.json 瘦身后
    # 无 env 元数据，conda 提取链消亡，无「启动前环境不可用」可言）；
    # §4.7-(4) 轮中途处置回调保留——容器启动失败仍走 on_env_fail
    # 决策链（task_loop），事件经 env_events 留痕 run.json 供 _finalize
    # 收尾汇总。
    env_events = []  # type: List[Dict[str, Any]]
    on_env_fail = _make_on_env_fail(env_fallback, env_events, run_logger)

    if not no_warmup:
        try:
            # 预热同走容器链（D7）：镜像取会话第一个任务（tasks 空/
            # 缺 image 时 warmup 自行跳过记 WARN，不阻塞 run）
            first_image = tasks[0].get("image") if tasks else None
            run_doc["warmup"] = warmup_mod.run_warmup(
                adapter, run_id, first_image, run_logger)
        except CounterError as e:
            return _abort_run(run_doc, run_logger, "warmup_reset_failed: %s" % e)
        except Exception as e:
            run_logger.error("warmup 意外异常：\n%s", traceback.format_exc())
            return _abort_run(run_doc, run_logger,
                              "warmup_unexpected: %r" % (e,))
        _save_run(run_doc)

    eval_seq_state = {"seq": 0}
    try:
        for task in tasks:
            prompt = _read_prompt(sid, task, run_logger,
                                  env_mode=env_mode)
            if prompt is None:
                # prompt 缺失：每轮次 base轮/插件轮 各记 env_error（单任务
                # 失败不中止 run）；prompt 每轮次相同，读一次即可
                for round_no in range(1, repeat + 1):
                    for arm in _ARMS:
                        run_doc["results"].append(
                            _missing_result(run_id, arm, task,
                                            "prompt_missing",
                                            round_no=round_no))
                _save_run(run_doc)
                continue
            if env_mode == "bare":
                # bare：与 intranet_package 一致的裸环境——容器内预建
                # 空 venv（task_loop 容器链 prepare_bare_venv，注入表
                # 改写 VIRTUAL_ENV/PATH），agent 用裸名 pip/python 自装
                # 依赖。conda 元数据导出线已随 T3 退役，环境一律来自
                # 镜像原生。
                run_logger.info("[env] %s bare 模式：容器内预建 venv"
                                " + PATH 注入",
                                task["instance_id"])
            # 多轮实验：同任务 N 轮次相邻执行（轮次内 base轮/插件轮 对照、
            # 轮次间重复采样）；jobs 恒 1，串行
            for round_no in range(1, repeat + 1):
                for arm in _ARMS:
                    result = task_loop.run_arm(
                        run_id, arm, task, prompt, eval_dataset, adapter,
                        agent_timeout, eval_timeout, retries, model,
                        eval_seq_state,
                        env_mode=env_mode,
                        on_env_fail=on_env_fail, logger=run_logger,
                        round_no=round_no)
                    run_doc["results"].append(result)
                    run_doc["eval_seq"] = eval_seq_state["seq"]
                    _save_run(run_doc)
    except KeyboardInterrupt:
        run_doc["status"] = "interrupted"
        run_doc["finished_at"] = _utc_now()
        _save_run(run_doc)
        run_logger.warning("收到 Ctrl-C：status=interrupted，不 release，"
                           "现场保留供 sweval resume")
        sys.stderr.write("已中断（run.json status=interrupted）；"
                         "可用 sweval resume %s 续跑\n" % run_id)
        return 130
    except CounterError as e:
        return _abort_run(run_doc, run_logger, str(e))
    except EnvPrepAbort as e:
        # 轮准备失败且决策 abort（§4.7-(4)）：中止留现场
        return _abort_run(run_doc, run_logger, str(e))
    except Exception as e:
        # 兜底：裸异常不许让 run.json 悬在 running（否则 resume 拒绝、会话占
        # active）。落 aborted + 完整 traceback 进 run.log，现场保留供排查。
        run_logger.error("主循环意外异常：\n%s", traceback.format_exc())
        return _abort_run(run_doc, run_logger, "unexpected: %r" % (e,))

    # ---- 步 6~8：有效性 → release → R13 → 交棒 -------------------------------
    return _finalize(run_doc, run_logger, adapter, sid, rc_running_ok=True,
                     env_events=env_events)


def _finalize(run_doc: Dict[str, Any], run_logger: logging.Logger,
              adapter: AgentAdapter, sid: str,
              rc_running_ok: bool = True,
              env_events: Optional[List[Dict[str, Any]]] = None) -> int:
    """步 6~8：有效性判定 → release → R13 清理 → M5 组装 → completed。"""
    run_id = run_doc["run_id"]
    rd = paths.run_dir(run_id)

    # 步 6：run 有效性（重读各 base 轮的 token-compressor-summary.json；
    # 多轮时所有轮 records==0 才有效。历史 run 平铺布局回退，只读兼容）
    summaries: List[Optional[Dict[str, Any]]] = []
    repeat = _run_repeat(run_doc)
    for task in run_doc["tasks"]:
        iid = task["instance_id"]
        for round_no in range(1, repeat + 1):
            arm_dir = paths.arm_dir(run_id, "base", iid, round_no)
            if not (arm_dir / "token-compressor-summary.json").is_file():
                arm_dir = paths.arm_dir(run_id, "base", iid)
            summaries.append(_load_json(
                arm_dir / "token-compressor-summary.json"))
    valid, reason = state_mod.run_validity(summaries)
    run_doc["valid"] = valid
    run_doc["invalid_reason"] = reason
    if not valid:
        run_logger.error("run 判无效：%s（base 轮组件 records > 0，"
                         "两轮不构成对照）", reason)

    # 步 6a：stats 合并（各 arm 隔离库 → 全局默认库，先于 release——
    # 数据安全优先；best-effort：单库失败 WARN，不影响 run 终态；
    # session 幂等：finalize / resume 重跑不会重复插入）
    try:
        run_doc["stats_merge"] = component_registry.merge_run_library(
            rd, run_logger)
        merged = run_doc["stats_merge"]
        # rows=实际插入行数（merged=N 只数库文件个数，0 行也算——20261110
        # 事故里 merged=2 rows=0 的空合并曾被误读为成功）
        rows = sum(v.get("stats_rows", 0)
                   for v in merged.get("merged", {}).values()
                   if isinstance(v, dict))
        print("  stats 合并：merged=%d rows=%d skipped=%d errors=%d → %s"
              % (len(merged.get("merged", {})), rows,
                 len(merged.get("skipped", [])),
                 len(merged.get("errors", [])),
                 merged.get("target")))
    except Exception as e:
        run_logger.warning("stats 合并失败（仅 WARN）：%s", e)

    # 步 7a：release（失败仅 WARN——证据目录已全部落盘，会话可手动回收）
    rel_rc = release_cmd.run(
        argparse.Namespace(session_id=sid, keep_work=False), run_logger)
    if rel_rc != 0:
        run_logger.warning("release 会话 %s 失败 rc=%d（仅 WARN，可手动 "
                           "sweval task release %s 收尾）", sid, rel_rc, sid)

    # 步 7b：M5 一次性组装 metrics.json + run.json 摘要段（决策 5：
    # 摘要 = comparison 整段镜像；决策 7：组装幂等，resume 重拼自动
    # 覆盖旧条目。失败仅 WARN，不影响 run status / rc）
    metrics = None
    try:
        metrics = metrics_build.build_metrics(run_doc, run_logger)
        run_doc["metrics"] = metrics["comparison"]
    except Exception as e:
        run_logger.warning("metrics 组装失败（仅 WARN）: %s", e)

    # 步 8：status=completed + M6 summary 落盘 + 统计打印
    run_doc["status"] = "completed"
    run_doc["finished_at"] = _utc_now()

    # E-plan §4.7-(5)：收尾留痕——任何模式（含 auto/skip/abort 复跑后的
    # resume）都把环境回退/跳过写进 run.json，证据链完整
    events = env_events or []
    run_doc["env_fallback"] = [e for e in events
                               if e.get("decision") == "fallback"]
    run_doc["env_warned"] = [e for e in events
                             if e.get("decision") == "warn"]
    run_doc["env_skipped"] = [e for e in events
                              if e.get("decision") == "skip"]
    _save_run(run_doc)

    # M6 summary.json / summary.md：依赖 7c 的 metrics + 上面落定的
    # finished_at 终态（summary 级指纹要嵌起止时间）。metrics 组装
    # 失败则跳过本步（摘要层缺 summary 文件时 analyze 按缺失处理）；
    # 失败仅 WARN，不影响 run status / rc。
    summary = None
    if metrics is not None:
        try:
            summary = aggregate_mod.build_summary(run_doc, metrics,
                                                  run_logger)
        except Exception as e:
            run_logger.warning("summary 落盘失败（仅 WARN）: %s", e)

    # 步 8 终端输出：环境处置清单（run 端独有，运行时信息）+ 统一
    # 总结块（console.render_summary，与 analyze 单 run 输出逐字一致）
    print("run 完成：%s" % run_id)
    _print_env_summary(run_doc)
    if isinstance(summary, dict):
        console_mod.render_summary(run_id, summary)
        print("证据目录: %s" % rd)
    run_logger.info("run 完成 valid=%s results=%d", run_doc["valid"],
                    len(run_doc["results"]))
    return exitcode.EXIT_OK


def _print_env_summary(run_doc: Dict[str, Any]) -> None:
    """步 8 终端摘要：环境失败/回退清单（E-plan §4.7-(5)，禁止静默）。

    清单来源 run.json env_fallback/env_warned/env_skipped（_finalize 写入）；
    无事件零输出（正常路径零噪音）。env_warned 记的是处置决策=warn，
    实际是否带上了环境见 run.log（无 rt_env 时降级为回退纯代码模式）。
    """
    fb = run_doc.get("env_fallback") or []
    wn = run_doc.get("env_warned") or []
    sk = run_doc.get("env_skipped") or []
    if not fb and not wn and not sk:
        return
    print("  环境处置（对照结论/证据强度受影响的任务）：")
    for e in fb:
        where = ("%s 轮" % e["arm"]) if e.get("arm") else "两轮"
        print("    回退纯代码：%s（%s；%s）"
              % (e.get("instance_id"), where, e.get("reason")))
    for e in wn:
        print("    带警告继续：%s（%s 轮；证据强度降级；%s）"
              % (e.get("instance_id"), e.get("arm"), e.get("reason")))
    for e in sk:
        print("    跳过：%s（%s）" % (e.get("instance_id"), e.get("reason")))


def _refresh_metrics(run_doc: Dict[str, Any],
                     run_logger: logging.Logger) -> None:
    """无待补 arm 的 resume 收尾：重拼 metrics + summary（决策 7 幂等的补充）。

    run 已完成（无可续跑）时 resume 仍重跑一次组装——代码升级 / 采集
    产物补齐后免手写脚本即可刷新 metrics.json / summary.json /
    summary.md 与 run.json 摘要镜像；不改 status / finished_at，失败仅 WARN。

    另补 stats 合并（best-effort）：上次中断未走到 _finalize 的 run，
    其 arm 隔离库在此路径落袋；已合并过的 run 幂等跳过（session 去重）。
    """
    try:
        run_doc["stats_merge"] = component_registry.merge_run_library(
            paths.run_dir(str(run_doc["run_id"])), run_logger)
    except Exception as e:
        run_logger.warning("stats 合并失败（仅 WARN）：%s", e)
    try:
        metrics = metrics_build.build_metrics(run_doc, run_logger)
    except Exception as e:
        run_logger.warning("metrics 重拼失败（仅 WARN，不影响 run status）：%s", e)
        return
    run_doc["metrics"] = metrics["comparison"]
    _save_run(run_doc)
    print("  metrics 已重拼（幂等刷新 metrics.json + run.json 摘要）")
    # summary 同步重拼（run 已终态，run_doc 的 finished_at / valid /
    # 指纹段均为完成时快照，无需再改 run.json）；失败仅 WARN。
    summary = None
    try:
        summary = aggregate_mod.build_summary(run_doc, metrics, run_logger)
    except Exception as e:
        run_logger.warning("summary 重拼失败（仅 WARN）：%s", e)
    if isinstance(summary, dict):
        print("  summary 已重拼（幂等刷新 summary.json / summary.md）")
        # 统一总结块（与 _finalize / analyze 单 run 输出逐字一致）
        console_mod.render_summary(str(run_doc.get("run_id") or ""), summary)
        print("证据目录: %s"
              % paths.run_dir(str(run_doc.get("run_id") or "")))


def _abort_run(run_doc: Dict[str, Any], run_logger: logging.Logger,
               reason: str) -> int:
    """中止 run：status=aborted + aborted_reason，不 release，现场保留。

    调用方保证把 traceback 记进 run.log（reason 里只放摘要）。
    """
    run_doc["status"] = "aborted"
    run_doc["aborted_reason"] = reason
    run_doc["finished_at"] = _utc_now()
    _save_run(run_doc)
    run_logger.error("run 中止：%s", reason)
    # 中止原因已由 run_logger（attach_console）上终端；stderr 只补
    # resume 指引，避免同一消息打两遍
    sys.stderr.write("现场保留，修复后可 sweval resume %s\n"
                     % run_doc["run_id"])
    return exitcode.EXIT_FAIL


# ---------------------------------------------------------------------------
# resume：arm 级断点续跑
# ---------------------------------------------------------------------------

def resume(args: Any, logger: Optional[logging.Logger] = None) -> int:
    run_id = str(getattr(args, "run_id", "") or "")
    if not run_id:
        sys.stderr.write("缺少 <run_id>\n")
        return exitcode.EXIT_ARGS
    rd = paths.run_dir(run_id)
    run_doc = _load_run(run_id)
    if run_doc is None:
        sys.stderr.write("run 不存在或 run.json 非法：%s\n" % rd)
        return exitcode.EXIT_FAIL
    if run_doc.get("status") == "running":
        sys.stderr.write("run %s 状态为 running（可能仍在执行），拒绝 resume\n"
                         % run_id)
        return exitcode.EXIT_FAIL

    retries = int(getattr(args, "retries", -1))
    cfg = run_doc.get("config", {})
    if retries < 0:  # 未显式给 --retries 时沿用原配置
        retries = int(cfg.get("retries", 1))
    eval_timeout = int(cfg.get("eval_timeout", 900))
    model = cfg.get("model") or None
    # E-plan：--env-fallback 未显式给时沿用原 run 配置
    env_fallback = _env_fallback_mode(args, str(cfg.get("env_fallback", "ask")
                                                or "ask"))
    env_mode = _env_mode(args, str(cfg.get("env_mode", "ready") or "ready"))
    run_logger = get_logger("sweval.runner", audit_path=rd / "run.log")
    attach_console(run_logger)
    agent_timeout = int(cfg.get("agent_timeout", 1800))
    if env_mode == "bare" and agent_timeout == 1800:
        # 生效模式为 bare 而 run.json 存的是 ready 默认超时（resume
        # --env-mode 覆盖切换、或 bare 上线前的旧 run.json）——抬到
        # bare 默认，宁可多给时间
        agent_timeout = 3600
        run_logger.info("[env] resume %s：bare 生效，agent_timeout "
                        "1800→3600", run_id)
    sys.stderr.write("resume run %s：进度见下方输出；全量日志 %s\n"
                     % (run_id, rd / "run.log"))
    run_logger.info("resume %s（retries=%d）", run_id, retries)

    # 待补 arm 轮：results 里 state∈{timeout, env_error} 或 result.json 缺失。
    # 键扩为 (iid, arm, round) 三元组：老 run result 无 round 键 → None
    # （旧平铺路径、单轮）；新 run 一律 1..N 轮（result.round 与 round-N
    # 目录对齐）。config.repeat 恒 1 的老 run 无法区分新旧，用 result 是否
    # 带 round 键判别（新 run 所有 result——含占位——都写 round）
    repeat = _run_repeat(run_doc)
    has_rounds = any(r.get("round") is not None
                     for r in run_doc.get("results", []))
    # repeat>1 必为新布局（1..N）；repeat==1 看 result 是否带 round 键
    # （新 run 一律 round-N 布局，老 run 无键 → 平铺单轮）
    if repeat > 1 or has_rounds:
        rounds = list(range(1, repeat + 1))
    else:
        rounds = [None]
    done = {(r.get("instance_id"), r.get("arm"), r.get("round")): r
            for r in run_doc.get("results", [])}
    pending = []  # type: List[Tuple[Dict[str, Any], str, Optional[int]]]
    for task in run_doc.get("tasks", []):
        iid = task["instance_id"]
        for round_no in rounds:
            for arm in _ARMS:
                prev = done.get((iid, arm, round_no))
                result_missing = not (paths.arm_dir(
                    run_id, arm, iid, round_no) / "result.json").is_file()
                if prev is None or result_missing or prev.get("state") in _RESUME_STATES:
                    pending.append((task, arm, round_no))
    if not pending:
        print("run %s 无待补 arm（无可续跑）" % run_id)
        _refresh_metrics(run_doc, run_logger)
        return exitcode.EXIT_OK
    run_logger.info("待补 %d 个 arm 轮：%s", len(pending),
                    "、".join(_pending_label(a, t["instance_id"], rn)
                              for t, a, rn in pending))

    # 只激活待补任务（B7 幂等：未 release 会话直接复用；已 release 的
    # 重新激活成新会话，待补 task 的 workdir 随后刷新为新会话条目）
    ids = sorted({t["instance_id"] for t, _, _ in pending})
    rc = activate_cmd.run(
        argparse.Namespace(ids=ids, skip_verify=False, json=False), run_logger)
    if rc != 0:
        sys.stderr.write("激活待补任务失败（rc=%d，runner 侧语义=4）\n" % rc)
        return 4
    session = _resolve_session(ids)
    if session is None:
        sys.stderr.write("内部错误：激活后无法收敛唯一会话\n")
        return exitcode.EXIT_FAIL
    sid, fresh_tasks = session
    eval_dataset = paths.work_dir(sid) / "eval.jsonl"

    # 重激活一致性校验：待补任务必须都在新会话条目中。容器路线瘦身后
    # tasks.json 仅四键（§3.4：instance_id/image/image_id/prompt），宿主
    # workdir/testbed_dir/env 键已消亡——旧键刷新链退役（旧 run 的宿主
    # 键布局对 bare 维持既有语义，见 task_loop.run_arm docstring）；新
    # run 的 run.json task 条目本就是瘦身 schema，ready 轮所需 image/
    # prompt 直接可用，无需刷新。
    fresh_ids = {t["instance_id"] for t in fresh_tasks}
    for task, _arm, _ in pending:
        if task["instance_id"] not in fresh_ids:
            sys.stderr.write("内部错误：新会话缺任务条目：%s\n"
                             % task["instance_id"])
            return exitcode.EXIT_FAIL

    # E-plan §4.7-(2) resume 启动前汇总处置随容器路线退役（同 run()：
    # tasks.json 瘦身后无 env 元数据，conda 提取链消亡）；§4.7-(4) 轮
    # 中途处置回调保留——容器启动失败仍走 on_env_fail 决策链。
    env_events = []  # type: List[Dict[str, Any]]
    on_env_fail = _make_on_env_fail(env_fallback, env_events, run_logger)

    # agent 框架沿用 run 启动时的选择（config.agent，P3 --agent 落 run.json；
    # 老 run 无此键 → 默认 opencode）——resume 换框架会让同一 run 混
    # 两个框架的产物，故不提供覆盖参数。
    adapter = agent_registry.get_adapter(
        (run_doc.get("config") or {}).get("agent") or "opencode")

    # 注意：进入前不再清全局计数器库——各 arm 由 task_loop 用独立隔离库
    # （arm_isolation_env），reset 作用域=arm 目录；全局默认库只由收尾
    # 组件库合并写入，这里清一次会毁掉已合并进全局库的历史数据。

    # eval_seq 延续（避免 eval_run_id 撞旧 run 的容器/report 复用）
    eval_seq_state = {"seq": int(run_doc.get("eval_seq", 0))}
    resumed = {"resumed_at": _utc_now(), "retries": retries,
               "rerun_arms": [_pending_label(a, t["instance_id"], rn)
                              for t, a, rn in pending]}
    run_doc["resumes"] = run_doc.get("resumes", []) + [resumed]
    run_doc["status"] = "running"
    run_doc["session_id"] = sid
    _save_run(run_doc)

    new_results = {}  # type: Dict[Tuple[str, str, Optional[int]], Dict[str, Any]]
    try:
        for task, arm, round_no in pending:
            prompt = _read_prompt(sid, task, run_logger,
                                  env_mode=env_mode)
            if prompt is None:
                new_results[(task["instance_id"], arm, round_no)] = \
                    _missing_result(run_id, arm, task, "prompt_missing",
                                    round_no=round_no)
                _save_run(run_doc)
                continue
            if env_mode == "bare":
                # 与 run 主循环一致：环境来自镜像原生（容器内预建
                # venv + PATH 注入，见 task_loop 容器链）
                run_logger.info("[env] %s bare 模式（resume）：容器内预建"
                                " venv + PATH 注入",
                                task["instance_id"])
            # 多轮实验：pending 条目自带轮次号（三元组），逐 base轮/插件轮
            # 逐轮次补跑
            result = task_loop.run_arm(
                run_id, arm, task, prompt, eval_dataset, adapter,
                agent_timeout, eval_timeout, retries, model,
                eval_seq_state,
                env_mode=env_mode,
                on_env_fail=on_env_fail, logger=run_logger,
                round_no=round_no)
            new_results[(task["instance_id"], arm, round_no)] = result
            run_doc["eval_seq"] = eval_seq_state["seq"]
            _save_run(run_doc)
    except KeyboardInterrupt:
        run_doc["status"] = "interrupted"
        run_doc["finished_at"] = _utc_now()
        _merge_results(run_doc, new_results)
        _save_run(run_doc)
        sys.stderr.write("已中断；可再次 sweval resume %s\n" % run_id)
        return 130
    except CounterError as e:
        _merge_results(run_doc, new_results)
        return _abort_run(run_doc, run_logger, str(e))
    except EnvPrepAbort as e:
        _merge_results(run_doc, new_results)
        return _abort_run(run_doc, run_logger, str(e))

    _merge_results(run_doc, new_results)
    return _finalize(run_doc, run_logger, adapter, sid, env_events=env_events)


# ---------------------------------------------------------------------------
# gc：历史 runs/ 与 work/ 磁盘回收（M4 §8）
# ---------------------------------------------------------------------------

def gc(args: Any, logger: Optional[logging.Logger] = None) -> int:
    older = str(getattr(args, "older_than", "") or "")
    run_id = getattr(args, "run_id", None)
    dry_run = bool(getattr(args, "dry_run", False))
    if run_id:
        if older:
            sys.stderr.write("--run-id 与 --older-than 互斥（二选一）\n")
            return exitcode.EXIT_ARGS
        return _gc_one_run(str(run_id), dry_run)
    m = re.match(r"^(\d+)d$", older)
    if not m:
        sys.stderr.write("--older-than 必填且格式为 Nd（如 30d）；"
                         "或改用 --run-id 删指定 run\n")
        return exitcode.EXIT_ARGS
    cutoff = time.time() - int(m.group(1)) * 86400

    # 跳过 index 中 active 会话的 work/<sid>（正在被引用）
    active_sids = set()  # type: set
    try:
        index = store.load_index()
        active_sids = {str(e.get("active_session"))
                       for e in index["tasks"].values()
                       if e.get("state") == "active"}
    except Exception as e:
        sys.stderr.write("读取 index 失败：%s\n" % e)
        return exitcode.EXIT_FAIL

    targets = []  # type: List[Tuple[str, Path]]
    work_root = paths.data_root() / "work"
    if work_root.is_dir():
        for child in sorted(work_root.iterdir()):
            if child.name in active_sids:
                continue
            if child.stat().st_mtime < cutoff:
                targets.append(("work", child))
    runs_root = paths.runs_dir()
    if runs_root.is_dir():
        for child in sorted(runs_root.iterdir()):
            if _run_is_running(child):
                continue  # 防误删正在执行的 run
            if _mtime_of(child) < cutoff:
                targets.append(("runs", child))

    if not targets:
        print("无可回收项（cutoff=%s）" % time.strftime(
            "%Y-%m-%d %H:%M:%S", time.localtime(cutoff)))
        return exitcode.EXIT_OK

    total = 0
    for kind, p in targets:
        size = _dir_size(p)
        total += size
        print("  [%s] %s  %s" % (kind, _fmt_bytes(size), p))
    if dry_run:
        print("--dry-run：共 %d 项，约 %s（未删除）"
              % (len(targets), _fmt_bytes(total)))
        return exitcode.EXIT_OK
    failures = []
    for _, p in targets:
        try:
            shutil.rmtree(str(p))
        except OSError as e:
            failures.append("%s: %s" % (p, e))
    print("已回收 %d 项，约 %s%s"
          % (len(targets) - len(failures), _fmt_bytes(total),
             "（失败 %d 项）" % len(failures) if failures else ""))
    for f in failures:
        print("  失败：%s" % f, file=sys.stderr)
    return exitcode.EXIT_FAIL if failures else exitcode.EXIT_OK


def _gc_one_run(run_id: str, dry_run: bool) -> int:
    """--run-id 精确回收：只删 runs/<RUN_ID>/，work/ 一律不动。

    与 --older-than 的区别：不做 mtime 门槛、不碰 work/<sid>——按 id 删
    是用户点名要删的（通常是刚跑完要清现场），年龄无关。running 拒删
    （防误删正在执行的 run）；--dry-run 同样支持。
    """
    rd = paths.run_dir(run_id)
    if not rd.is_dir():
        sys.stderr.write("run %s 不存在：%s\n" % (run_id, rd))
        return exitcode.EXIT_ARGS
    if _run_is_running(rd):
        sys.stderr.write("run %s 正在执行，拒删（先等它结束）\n" % run_id)
        return exitcode.EXIT_FAIL
    size = _dir_size(rd)
    print("  [runs] %s  %s" % (_fmt_bytes(size), rd))
    if dry_run:
        print("--dry-run：共 1 项，约 %s（未删除）" % _fmt_bytes(size))
        return exitcode.EXIT_OK
    try:
        shutil.rmtree(str(rd))
    except OSError as e:
        sys.stderr.write("删除失败：%s: %s\n" % (rd, e))
        return exitcode.EXIT_FAIL
    print("已回收 1 项，约 %s" % _fmt_bytes(size))
    return exitcode.EXIT_OK


def _run_is_running(rd: Path) -> bool:
    run_doc = _load_json(rd / "run.json")
    return bool(isinstance(run_doc, dict) and run_doc.get("status") == "running")


def _mtime_of(p: Path) -> float:
    marker = p / "run.json"
    try:
        return marker.stat().st_mtime if marker.is_file() else p.stat().st_mtime
    except OSError:
        return 0.0


def _dir_size(p: Path) -> int:
    total = 0
    if p.is_file():
        return p.stat().st_size
    for child in p.rglob("*"):
        try:
            if child.is_file():
                total += child.stat().st_size
        except OSError:
            pass
    return total


def _fmt_bytes(n: int) -> str:
    for unit in ("B", "KiB", "MiB", "GiB"):
        if n < 1024 or unit == "GiB":
            return "%.1f%s" % (n, unit) if unit != "B" else "%dB" % n
        n /= 1024  # type: ignore
    return "%dB" % n


# ---------------------------------------------------------------------------
# 内部工具
# ---------------------------------------------------------------------------

def _save_run(run_doc: Dict[str, Any]) -> None:
    """每 arm 完成即原子增量写 run.json（中断不留半截）。"""
    atomic.write_json(paths.run_dir(run_doc["run_id"]) / "run.json", run_doc)


def _load_run(run_id: str) -> Optional[Dict[str, Any]]:
    doc = _load_json(paths.run_dir(run_id) / "run.json")
    if not isinstance(doc, dict) or "run_id" not in doc:
        return None
    return doc


def _load_json(path: Path) -> Optional[Dict[str, Any]]:
    if not path.is_file():
        return None
    try:
        with open(str(path), encoding="utf-8") as f:
            data = json.load(f)
    except (OSError, ValueError):
        return None
    return data if isinstance(data, dict) else None


def _resolve_session(ids: List[str]
                     ) -> Optional[Tuple[str, List[Dict[str, Any]]]]:
    """激活后收敛唯一 sid 并载入 tasks.json 任务清单（按其顺序）。

    复刻 activate._select_targets 的目标选择，再从 index 收敛唯一
    active_session（activate 成功后目标必然同会话）。
    """
    try:
        index = store.load_index()
    except Exception:
        return None
    if ids:
        try:
            targets = store.match_ids(sorted(index["tasks"]), ids)
        except Exception:
            return None
    else:
        targets = sorted(iid for iid, e in index["tasks"].items()
                         if e["state"] in ("installed", "active")
                         and e.get("enabled"))
    sids = {str(index["tasks"][i].get("active_session")) for i in targets}
    if len(sids) != 1:
        return None
    sid = sids.pop()
    tasks_doc = _load_json(paths.work_dir(sid) / "tasks.json")
    if not tasks_doc or not isinstance(tasks_doc.get("tasks"), list):
        return None
    tasks = [t for t in tasks_doc["tasks"] if isinstance(t, dict)]
    return sid, tasks


def _missing_result(run_id: str, arm: str, task: Dict[str, str],
                    reason: str,
                    round_no: Optional[int] = None) -> Dict[str, Any]:
    """prompt 缺失等 arm 前置失败的占位 result（env_error，不中止 run）。

    round_no 非 None 时落轮目录且 result 带 round 键（多轮实验）；None
    保持旧平铺布局（老 run 只读兼容）。
    """
    iid = task["instance_id"]
    result = {
        "schema_version": task_loop.RESULT_SCHEMA_VERSION,
        "run_id": run_id,
        "arm": arm,
        "instance_id": iid,
        "state": state_mod.STATE_ENV_ERROR,
        "reason": reason,
        "attempts": [],
        "patch_chars": 0,
        "eval": {"ran": False, "run_id": None, "resolved": None,
                 "duration_s": 0.0, "detail": reason},
        "usage": None,
        "agent_duration_s": 0.0,
        "wall_duration_s": 0.0,
    }
    if round_no is not None:
        result["round"] = round_no
    atomic.write_json(
        paths.arm_dir(run_id, arm, iid, round_no) / "result.json", result)
    return result


def _read_prompt(sid: str, task: Dict[str, str],
                 logger: logging.Logger,
                 env_mode: str = "ready") -> Optional[str]:
    """读 work/<sid>/prompts/<iid>.txt（tasks.json 的 prompt 键是相对会话
    目录的路径，§3.4 瘦身后的四键之一）。失败返回 None（调用方按单任务
    失败处理）。

    读出后统一前置引导头：评测协议的一部分，两轮同 prompt。引导头按
    env_mode 分流：ready 用现成环境规范，bare 用自建环境规范。
    """
    rel = task.get("prompt") or ""
    path = paths.work_dir(sid) / rel if rel else None
    if path is None or not path.is_file():
        iid = task.get("instance_id", "?")
        logger.error("prompt 缺失：%s（跳过该任务，run 不中止）", path)
        return None
    guidelines = _GUIDELINES_BARE if env_mode == "bare" else _AGENT_GUIDELINES
    try:
        return guidelines + path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as e:
        logger.error("读取 prompt 失败 %s：%s（跳过该任务）", path, e)
        return None


# agent prompt 统一引导头（两轮同 prompt，保证 base/plugin 对照公平）。
# 动机（stage2 远端实测 stage2-test2/3）：agent 常用仓库自带 runner（如
# python tests/runtests.py，RTK 无映射）且自加 | tail 截断输出 → 工具输出
# 太小（<200 字符 skip）+ 命令形态不触发改写 → 压缩统计无素材。
# 引导内容是通用工程规范（pytest 直跑、完整输出、跑整个测试文件），不
# 提及任何插件存在；base轮收到同样指引，对两轮的指令完全一致。
# prompts/<iid>.txt 落盘的仍是 problem_statement 原文（证据链不变），
# agent 实收 prompt 可从轮目录 context.json 首条 user message 复核。
_AGENT_GUIDELINES = (
    "你在一个已就绪的代码仓库中修复下面的问题。运行环境与被测包均已"
    "配置完成，直接用 python / pytest 即可，不要重新安装依赖。\n"
    "\n"
    "工作规范：\n"
    "1. 运行测试优先用 pytest：python -m pytest <测试文件路径> -v。\n"
    "2. 不要用 head/tail 或管道过滤截断命令输出——失败断言与报错堆栈"
    "往往在输出中后部，截断会漏掉关键信息。\n"
    "3. 修改完成后，运行相关测试的整个文件（而不是只跑单个测试点），"
    "确认全部通过再收尾。\n"
    "\n"
    "问题描述：\n")

# bare 模式引导头（--env-mode bare）：环境已由 runner 预备好——
# 容器内每轮（含重试 rebuild 后重预建）prepare_bare_venv 预建空
# venv 并改写注入表（VIRTUAL_ENV/PATH，.venv/bin 前置，exec 后端
# 键覆盖）。复现 intranet_package 当时的
# 实际模式：部署者把环境激活好、agent 直接用——当时 agent 全程没
# 建过 venv，用的就是 PATH 上现成的裸名 pip/python（debug-files/
# 5个小任务测试记录.md）。裸命令名形态同时是 rtk 改写的匹配前提
# （路径形态恒 passthrough，压缩素材会归零）。agent 仍需自己
# pip install -e .——装依赖长输出正是当时的压缩富矿。引导文本本身
# 不提及任何插件存在，base/plugin 两轮同 prompt；.venv 落在
# /testbed 内，随重试 rebuild（fresh 镜像态）消亡，须重预建；
# patch 侧由 opencode 排除集（_NOISE_DIRS）不裹进 diff。
_GUIDELINES_BARE = (
    "你在一个代码仓库中修复下面的问题。这台机器的 python 环境已就绪"
    "（python / pip 在 PATH 上直接可用，是干净的虚拟环境，无预装依赖）"
    "——请自行安装被测项目与测试所需依赖，再开始修复。\n"
    "\n"
    "工作规范：\n"
    "1. 安装依赖：pip install -e .（或项目声明的方式）。安装和构建过"
    "程的完整输出请保留，不要过滤。\n"
    "2. 运行测试优先用 pytest：python -m pytest <测试文件路径> -v。\n"
    "3. 不要用 head/tail 或管道过滤截断命令输出——失败断言与报错堆栈"
    "往往在输出中后部，截断会漏掉关键信息。\n"
    "4. 修改完成后，运行相关测试的整个文件（而不是只跑单个测试点），"
    "确认全部通过再收尾。\n"
    "\n"
    "问题描述：\n")


def _merge_results(run_doc: Dict[str, Any],
                   new_results: Dict[Tuple[str, str, Optional[int]],
                                     Dict[str, Any]]) -> None:
    """resume 重跑结果按 (iid, arm, round) 替换回 results[]（保持原顺序）。

    老 run result 无 round 键 → round=None，与 resume pending 的三元组
    口径一致（平铺单轮）。
    """
    if not new_results:
        return
    merged = []
    seen = set()
    for r in run_doc.get("results", []):
        key = (r.get("instance_id"), r.get("arm"), r.get("round"))
        if key in new_results:
            merged.append(new_results[key])
            seen.add(key)
        else:
            merged.append(r)
    for key, r in new_results.items():
        if key not in seen:
            merged.append(r)
    run_doc["results"] = merged


def _run_repeat(run_doc: Dict[str, Any]) -> int:
    """run 配置的 repeat（多轮实验轮数；老 run 无键或非法按 1）。"""
    try:
        return int((run_doc.get("config") or {}).get("repeat", 1) or 1)
    except (TypeError, ValueError):
        return 1


def _pending_label(arm: str, iid: str, round_no: Optional[int]) -> str:
    """resume 待补条目标签：多轮带 #N，老 run 平铺保持 <arm>/<iid>。"""
    if round_no is None:
        return "%s/%s" % (arm, iid)
    return "%s/%s#%d" % (arm, iid, round_no)
