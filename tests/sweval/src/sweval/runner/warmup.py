# Copyright (c) KylinSoft Co., Ltd. 2026.All rights reserved.
# sweval is licensed under MIT LICENSE.
# See LICENSE file for more details.

# -*- coding: utf-8 -*-
"""预热轮（M4 §3，容器执行路线 T2 设计稿 §2.5/D7）。

目的（两点合一）：
1. 首次调用触发 provider/压缩插件懒加载（冷启动代价计费污染、
   计数残留），正式轮前烧掉。
2. 兼作插件激活预检：环境复查 #23（plugin_loaded）非 deep 时 SKIP，
   预热轮用 plugin 配置真跑一次 agent，激活失败提前暴露（仅 WARN，
   不阻塞 run——失败归环境复查与正式轮自然路径处理）。

行为：
- 同走容器链（D7）：用会话第一个任务的镜像起临时容器（名字
  sweval-warmup-<run>），attach 绑定后 start_run 走 exec 通道，跑完
  即删（D11 谁建谁收，不进任务链不复用）；插件容器内加载即 PoC
  开放项 1 的重验。
- 临时目录（系统 /tmp）等路径挂载进容器（D3：容器内写 tmp 即宿主
  tmp），跑完连目录带产物全部丢弃，不进证据链。临时目录非 git
  仓库 → start_run 基线快照容错跳过（D5 的 warmup 分支，仅 WARN）。
- 开组件开关（component_registry.switch_env(True)，全部注册组件）。
- prompt 固定 "reply with OK"，timeout 120s。
- 按轮隔离 env（component_registry.isolation_env 指向临时目录）：预热
  产生的计数记录落 <tmp>/token-compressor-data，随目录
  销毁，全局默认库不被触碰（否则预热记录会污染 run 收尾的合并目标）。
- 结束后 component_registry.reset_all(env=...)：作用域=临时目录（清
  预热残留 + 归零校验确认隔离环境可用），收在容器 teardown 之后、
  with 块内（孤儿进程已随容器消亡，不与清库 race）。reset 失败
  （CounterError）向上抛 → run 中止（唯一中止条件）。
  （P3 起直连组件注册表，不再经 agent 侧 deprecated 转发。）

--no-warmup 由调用方跳过本函数，本模块无感知。
"""
import logging
import tempfile
import time
from pathlib import Path
from typing import Dict, List, Optional

from ..agent.base import AgentAdapter
from ..agent.container import (ContainerError, TaskContainer,
                               aggregate_mounts, warmup_container_name)
from ..component import registry as component_registry

# 预热固定参数
WARMUP_PROMPT = "reply with OK"
WARMUP_TIMEOUT_S = 120


def run_warmup(adapter: AgentAdapter,
               run_id: str,
               image: Optional[str],
               logger: Optional[logging.Logger] = None) -> Dict[str, object]:
    """跑一次预热轮（临时容器取会话第一个任务的镜像）。返回摘要
    dict（落 run.json 的 warmup 字段）：

        {"ran": True, "ok": bool, "status": str, "error_kind": ...,
         "duration_s": float, "detail": str}

    warmup 自身失败（容器起不来/agent 挂/超时/被拒）不抛异常、不阻塞
    run——只记 ok=False 供 run.json 审计；唯一上抛的是 CounterError
    （reset 失败，run 唯一中止条件）。
    """
    started = time.monotonic()
    summary = {
        "ran": True,
        "ok": False,
        "status": None,
        "error_kind": None,
        "duration_s": 0.0,
        "detail": "",
    }  # type: Dict[str, object]

    if not image:
        # 无镜像（理论不可达：taskset activate 的加载断言保证 image
        # 在场）——无容器可起，记 WARN 跳过不崩
        summary["ran"] = False
        summary["detail"] = "no image"
        if logger is not None:
            logger.warning("预热跳过：会话任务无镜像声明（不阻塞 run）")
        return summary

    with tempfile.TemporaryDirectory(prefix="sweval-warmup-") as tmp:
        workdir = Path(tmp) / "repo"
        out_dir = Path(tmp) / "out"
        workdir.mkdir()
        out_dir.mkdir()
        # 隔离 env 指向临时目录：token-compressor-data/ 随销毁
        # （P3 弃 agent.counters 转发壳，直连组件注册表 isolation_env）
        iso_env = component_registry.isolation_env(Path(tmp))

        # 临时容器（D7/D11 编排层建容器+attach，谁建谁收）：挂载=
        # 适配器/组件两方声明 + 本层临时目录（rw，等路径挂载 D3）
        mounts = list(adapter.container_mounts())
        mounts.extend(component_registry.container_mounts_all())
        mounts.append((Path(tmp), True))
        container = TaskContainer(
            image, warmup_container_name(run_id),
            aggregate_mounts(mounts), logger=logger)
        adapter.attach(container)
        try:
            try:
                container.start()
            except ContainerError as e:
                summary["status"] = "crash"
                summary["error_kind"] = "container_start_failed"
                summary["detail"] = "预热容器启动失败: %s" % e
                summary["duration_s"] = round(
                    time.monotonic() - started, 3)
                if logger is not None:
                    logger.warning(
                        "预热容器启动失败（不阻塞 run）：%s", e)
            else:
                try:
                    # 组件开关 env 并集（P3 弃 deprecated 转发，直连注册
                    # 表；on=True 时无框架级 argv 增量，旧口径 argv 恒 []）
                    argv_extra = []  # type: List[str]
                    env = dict(component_registry.switch_env(True))
                    env.update(iso_env)  # 无条件覆盖，防预热记录落全局库
                    result = adapter.start_run(
                        WARMUP_PROMPT, str(workdir), str(out_dir),
                        env=env, argv_extra=argv_extra,
                        timeout=WARMUP_TIMEOUT_S)
                except Exception as e:  # AgentError 等一切异常：仅 WARN 不阻塞
                    summary["status"] = "crash"
                    summary["error_kind"] = "agent_error"
                    summary["detail"] = "预热 agent 启动异常: %s" % e
                    summary["duration_s"] = round(
                        time.monotonic() - started, 3)
                    if logger is not None:
                        logger.warning("预热轮启动异常（不阻塞 run）：%s", e)
                else:
                    summary["status"] = result.status
                    summary["error_kind"] = result.error_kind
                    summary["ok"] = result.status == "ok"
                    summary["duration_s"] = round(
                        time.monotonic() - started, 3)
                    if not summary["ok"]:
                        summary["detail"] = "预热未正常完成（status=%s）" % result.status
                        if logger is not None:
                            logger.warning(
                                "预热轮未正常完成（仅 WARN，不阻塞 run）: "
                                "status=%s error_kind=%s",
                                result.status, result.error_kind)
        finally:
            # 容器生命周期兜底（正常/异常/KeyboardInterrupt 全路径收）：
            # teardown 跑完即删（幂等不抛）；attach(None) 解绑防后续任务
            # 轮拿到已死容器句柄（run_arm 各自重新绑定）
            container.teardown()
            adapter.attach(None)

        # 无论成败：清预热残留计数（CounterError 上抛 → run 中止）。
        # 收在容器 teardown 之后、with 块内：reset 作用域=临时隔离目录，
        # 容器已收（孤儿进程消亡）清库无 race，随后随目录销毁。
        component_registry.reset_all(env=iso_env)
    if logger is not None:
        logger.info("预热轮完成 ok=%s duration=%.1fs（临时隔离计数库已清零）",
                    summary["ok"], float(summary["duration_s"]))
    return summary
