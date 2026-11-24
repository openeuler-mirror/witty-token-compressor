# Copyright (c) KylinSoft Co., Ltd. 2026.All rights reserved.
# sweval is licensed under MIT LICENSE.
# See LICENSE file for more details.

# -*- coding: utf-8 -*-
"""index.json 结构定义与校验（任务集管理重构设计 §3.3）。

两态状态机：registered（已注册，镜像 tar 在交付池）| active（镜像已
load，绑定会话）。installed 态随 bundle / 宿主机 testbed 体系退役。
enabled 为正交开关（默认评测集 = enabled 的任务）；active_session 单值
（一个任务同时只属一个会话）。

index 形态沿用 1.X 的 dict 形态：{"schema_version": 2, "updated_at": …,
"tasks": {instance_id: entry}}。schema_version 升 2（状态机与条目字段
语义均变）；不做 v1 数据迁移——旧 index 是 bundle 时代产物，起步环境
一律删除重建（load 端报错给出口径）。

entry 字段：
- instance_id：与 tasks 键一致（防张冠李戴）
- state：registered | active
- enabled：bool
- image：数据集期望镜像名（注册时快照；release 精确 rmi 与 doctor
  换包检测据此免数据集 join）
- image_id：本机实测镜像指纹（`docker image inspect {{.Id}}`，sha256:…；
  数据集无此字段，属本机实测事实，注册/激活时落账）
- active_session：state=active 时为会话号；registered 态必须为 None

依赖约束（验收 10.3）：本模块只用标准库。
"""

from typing import Any, Dict

INDEX_SCHEMA_VERSION = 2

VALID_STATES = ("registered", "active")

ENTRY_REQUIRED_FIELDS = ("instance_id", "state", "enabled", "image",
                         "image_id", "active_session")

_IMAGE_ID_PREFIX = "sha256:"


class TasksetError(Exception):
    """任务集层错误（index/数据集/镜像操作统一经此类型，CLI 统一捕获）。"""


def validate_index(obj):
    # type: (Any) -> Dict[str, Any]
    """校验 index 顶层结构，返回 tasks 映射；非法抛 TasksetError。"""
    if not isinstance(obj, dict):
        raise TasksetError("index 应为 JSON 对象")
    version = obj.get("schema_version")
    if version != INDEX_SCHEMA_VERSION:
        raise TasksetError(
            "index schema_version=%r 不受支持（当前 %d）：旧版 index 是"
            " bundle 时代产物，与新任务集体系不兼容；请删除数据目录下的"
            " index.json 后由 task add / task activate 重建"
            % (version, INDEX_SCHEMA_VERSION))
    tasks = obj.get("tasks")
    if not isinstance(tasks, dict):
        raise TasksetError("index.tasks 应为对象（instance_id → 条目）")
    for iid, entry in tasks.items():
        _validate_entry(str(iid), entry)
    return tasks


def _validate_entry(iid, entry):
    # type: (str, Any) -> None
    if not isinstance(entry, dict):
        raise TasksetError("任务 %s 的条目应为对象" % iid)
    for field in ENTRY_REQUIRED_FIELDS:
        if field not in entry:
            raise TasksetError("任务 %s 缺字段 %s" % (iid, field))
    if entry["instance_id"] != iid:
        raise TasksetError("任务条目 instance_id(%r) 与键(%r) 不一致"
                           % (entry["instance_id"], iid))
    state = entry["state"]
    if state not in VALID_STATES:
        raise TasksetError("任务 %s 的 state 非法：%r（合法：%s）"
                           % (iid, state, "/".join(VALID_STATES)))
    if not isinstance(entry["enabled"], bool):
        raise TasksetError("任务 %s 的 enabled 应为布尔" % iid)
    image = entry["image"]
    if not isinstance(image, str) or not image:
        raise TasksetError("任务 %s 的 image 应为非空字符串" % iid)
    image_id = entry["image_id"]
    if not isinstance(image_id, str) \
            or not image_id.startswith(_IMAGE_ID_PREFIX):
        raise TasksetError("任务 %s 的 image_id 应为 %s… 形态实测指纹"
                           % (iid, _IMAGE_ID_PREFIX))
    session = entry["active_session"]
    if state == "active":
        if not isinstance(session, str) or not session:
            raise TasksetError("任务 %s 为 active 但 active_session 为空" % iid)
    elif session is not None:
        raise TasksetError("任务 %s 非 active 但 active_session=%r"
                           % (iid, session))
