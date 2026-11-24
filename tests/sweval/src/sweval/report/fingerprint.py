# Copyright (c) KylinSoft Co., Ltd. 2026.All rights reserved.
# sweval is licensed under MIT LICENSE.
# See LICENSE file for more details.

# -*- coding: utf-8 -*-
"""M6 版本指纹：采集 / 比对 / 缺项判定（M6 设计 §3 表）。

指纹 = run 启动那一刻的环境快照，落 run.json["fingerprint"]（run.py
步 4 采集，run schema v2）。三项不在采集时收、由 aggregate 从收尾产物
补进 summary 级指纹：
- schema_version：token-compressor-summary.json 顶层，任务收尾才落盘
- started_at / finished_at：run.json 既有字段（比对用）

旧 run（schema v1 无指纹段）→ missing() 报缺 → gate 否决。【禁止】事后
补采：事后采到的是当前环境而非 run 当时环境，没有可比性意义。

P1.4 起产品子项的采集与缺项判定归两适配器（方案 §3.2/§3.3）：
- 框架身份子项（键 = adapter.name）：AgentAdapter.fingerprint /
  fingerprint_missing
- 组件身份子项（token-compressor / rtk / plugin_source /
  plugin_options）：
  遍历 component registry 的 ComponentAdapter.fingerprint /
  fingerprint_missing
子键 schema 冻结（gate / markdown 渲染依赖），仅换采集方。本模块只留
跨产品通用面：os / image_digests / taskset_hash / component_switches
组装 + 比对 + 缺项编排。

所有子项独立守卫：单项失败记 None + WARN，不抛异常、不中止 run
（缺项留给 gate 否决；指纹不构成 run 的失败条件）。
"""
import datetime
import hashlib
import logging
from typing import Any, Callable, Dict, List, Optional, Sequence

from ..agent import AgentAdapter
from ..agent import registry as agent_registry
from ..component import registry as component_registry
from ..core import subproc
from ..taskset import imgctl

_CMD_TIMEOUT_S = 20

# compare 递归时忽略的键（时间戳非身份项，任何层级同名键均跳过）
_IGNORE_KEYS = ("collected_at", "started_at", "finished_at")

_ABSENT = object()  # compare 哨兵：键只在一方存在


def _utc_now() -> str:
    return datetime.datetime.utcnow().strftime("%Y-%m-%dT%H:%M:%SZ")


def _warn(logger: Optional[logging.Logger], msg: str, *args: Any) -> None:
    if logger is not None:
        logger.warning(msg, *args)


# ---------- 采集子项 ----------

def _cmd_output(argv: Sequence[str]) -> Optional[str]:
    """跑一条命令取 stdout 整串（strip）。rc!=0/超时 → None。

    不传 logger：subproc 失败日志会以 ERROR 级透传 stderr 全文，指纹
    探测失败属预期路径（记 None 交 gate），由调用方 WARN 汇总即可。
    （agent / component 两协议包各持同款原句——指纹探测是各包的
    私有面，不反向依赖本编排层。）
    """
    res = subproc.run(argv, timeout=_CMD_TIMEOUT_S)
    if res.rc != 0 or res.timed_out:
        return None
    return res.stdout.strip() or None


def _os_info() -> Dict[str, Any]:
    return {
        "uname": _cmd_output(["uname", "-a"]),
        "docker": _cmd_output(["docker", "--version"]),
        "python": _cmd_output(["python3", "-V"]),
    }


def _image_digests(tasks: Sequence[Dict[str, Any]]
                   ) -> Dict[str, Optional[str]]:
    """每任务 live inspect（docker image inspect --format {{.Id}}）。

    失败记 None（missing() 报 image_digests.<iid>）。
    """
    out: Dict[str, Optional[str]] = {}
    for task in tasks:
        iid = task.get("instance_id") or "?"
        image = task.get("image")
        if not image:
            out[iid] = None
            continue
        out[iid] = imgctl.image_id(image)
    return out


def _taskset_hash(digests: Dict[str, Optional[str]]) -> Optional[str]:
    """run 任务子集 `<iid>:<镜像ID>` 排序拼接取 sha256。

    按 run 子集而非 M1 全 index taskset hash——否则 --ids 子集不同的
    两 run 指纹相同（可比性漏洞）。任一 digest 为 None → None（缺项）。
    """
    if not digests or any(v is None for v in digests.values()):
        return None
    joined = "\n".join("%s:%s" % (k, digests[k]) for k in sorted(digests))
    return hashlib.sha256(joined.encode("utf-8")).hexdigest()


# ---------- 采集入口 ----------

def collect(model: Optional[str], tasks: Sequence[Dict[str, Any]],
            adapter: Optional[AgentAdapter] = None,
            logger: Optional[logging.Logger] = None) -> Dict[str, Any]:
    """run 启动时一次性采集当时环境（run.py 步 4 调用）。

    model=None 合法（未传 --model 用框架默认），不算缺项；其余子项
    单项失败记 None + WARN，不抛异常（缺项留给 gate 否决）。

    产品子项键名由各适配器决定（冻结契约）；本函数零产品字面量
    （P1.4，方案 §6 验收）。
    """
    fp: Dict[str, Any] = {"collected_at": _utc_now(), "model": model}

    def guard(key: str, fn: Callable[[], Any]) -> None:
        try:
            fp[key] = fn()
        except Exception as e:
            fp[key] = None
            _warn(logger, "指纹子项 %s 采集异常（记 None，gate 将否决）：%r",
                  key, e)

    # 框架身份子项：键 = adapter.name（旧版 adapter 缺失时该项仍直采，
    # 现协议化后 adapter 缺失 = 框架子项不可采，键缺失走 missing 报缺，
    # gate 结果一致；run.py 主流程恒传 adapter，此为防御路径）。
    if adapter is None:
        _warn(logger, "指纹子项（agent 框架身份）：adapter 缺失，该项"
                      "不采集（missing 将报缺）")
    else:
        guard(adapter.name, lambda: adapter.fingerprint(logger))

    # 组件身份子项：各组件 fingerprint 内部逐子项守卫（记 None + WARN），
    # 返回 {子键: 值} 直接并入——键名由组件协议冻结，编排层零字面量。
    # 组件需宿主配置知识时经 adapter 只读探查（缺 agent 记缺项）。
    for comp in component_registry.COMPONENTS.values():
        for key, value in comp.fingerprint(adapter, logger).items():
            fp[key] = value

    guard("os", _os_info)
    guard("image_digests", lambda: _image_digests(tasks))

    digests = fp.get("image_digests")
    if not isinstance(digests, dict):
        digests = {}
    fp["taskset_hash"] = _taskset_hash(digests)
    if fp["taskset_hash"] is None:
        _warn(logger, "指纹子项 taskset_hash：任务子集含未知镜像 ID"
                      "（记 None，gate 将否决）")

    # 组件开关快照（结构冻结）：plugin/base 两轮的 argv + env。
    # env 归组件协议（switch_env 跨组件并集）；base 轮框架级全关
    # argv 归框架协议（framework_all_off）。
    if adapter is None:
        fp["component_switches"] = None
        _warn(logger, "指纹子项 component_switches：adapter 缺失（记 None）")
    else:
        guard("component_switches", lambda: {
            "plugin": {"argv": [],
                       "env": component_registry.switch_env(True)},
            "base": {"argv": list(adapter.framework_all_off()),
                     "env": component_registry.switch_env(False)},
        })
    return fp


# ---------- 比对与缺项 ----------

def _diff_leaves(prefix: str, a: Any, b: Any, out: List[str]) -> None:
    if isinstance(a, dict) and isinstance(b, dict):
        for key in sorted(set(a) | set(b)):
            if key in _IGNORE_KEYS:
                continue
            _diff_leaves("%s.%s" % (prefix, key) if prefix else key,
                         a.get(key, _ABSENT), b.get(key, _ABSENT), out)
        return
    if a is _ABSENT or b is _ABSENT:
        out.append("%s: %s != %s" % (
            prefix, "<absent>" if a is _ABSENT else repr(a),
            "<absent>" if b is _ABSENT else repr(b)))
        return
    if a != b:
        out.append("%s: %r != %r" % (prefix, a, b))


def compare(a: Optional[Dict[str, Any]],
            b: Optional[Dict[str, Any]]) -> List[str]:
    """跨 run 指纹比对：返回差异行（空列表 = 完全一致）。

    行格式 "路径: 左值 != 右值"（路径点分嵌套；键只在一方记 <absent>；
    时间戳键任何层级忽略）。非 dict 输入记一条结构差异。
    """
    if not isinstance(a, dict) or not isinstance(b, dict):
        return ["fingerprint: 结构缺失（无法比对）"]
    out: List[str] = []
    _diff_leaves("", a, b, out)
    return out


def missing(fp: Optional[Dict[str, Any]]) -> List[str]:
    """缺项判定（§3 表逐项）。输入应是 summary 级指纹（aggregate 把
    schema_version/started_at/finished_at 合并进环境采集段之后）；
    对 run.json 原始指纹段调用会报这三项——正是预期：摘要级完整性
    由 aggregate 收口。

    返回机器可读缺项码（进 gate.reasons 的 fingerprint_missing 前缀
    细节由调用方拼）。model=None 不算缺（框架默认合法）。

    产品子项判定归两适配器（fingerprint_missing，P1.4）；本函数只留
    通用段。遍历注册表：单实现现状与旧版硬编码逐码一致；未来多注册
    时缺项判定覆盖全部已注册协议（未参与 run 的实现同样报缺，与旧
    版「无条件硬编码」语义同构）。
    """
    if not isinstance(fp, dict):
        return ["fingerprint"]
    out: List[str] = []

    for name in agent_registry.known_agents():
        out.extend(agent_registry.get_adapter(name).fingerprint_missing(fp))
    for comp in component_registry.COMPONENTS.values():
        out.extend(comp.fingerprint_missing(fp))

    digests = fp.get("image_digests")
    if not isinstance(digests, dict) or not digests:
        out.append("image_digests")
    else:
        for iid in sorted(digests):
            if not digests[iid]:
                out.append("image_digests.%s" % iid)

    if not fp.get("taskset_hash"):
        out.append("taskset_hash")

    osinfo = fp.get("os")
    if not isinstance(osinfo, dict):
        out.append("os")
    else:
        for key in ("uname", "docker", "python"):
            if not osinfo.get(key):
                out.append("os.%s" % key)

    switches = fp.get("component_switches")
    if not isinstance(switches, dict):
        out.append("component_switches")
    else:
        for arm in ("plugin", "base"):
            if not isinstance(switches.get(arm), dict):
                out.append("component_switches.%s" % arm)

    # 以下三项由 aggregate 补进（summary 级），见模块 docstring
    if not fp.get("schema_version"):
        out.append("schema_version")
    if not fp.get("started_at"):
        out.append("started_at")
    if not fp.get("finished_at"):
        out.append("finished_at")
    return out
