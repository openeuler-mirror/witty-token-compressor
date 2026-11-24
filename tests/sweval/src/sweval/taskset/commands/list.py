# Copyright (c) KylinSoft Co., Ltd. 2026.All rights reserved.
# sweval is licensed under MIT LICENSE.
# See LICENSE file for more details.

# -*- coding: utf-8 -*-
"""`sweval task list`：列出本机已有任务（空结果也 rc=0）。

用户时序（设计修订）：activate 几乎从不被直接触碰（run 时自动触发），
list 是交付机上的第一条命令——mv tar 落数据仓池后 list 即须看到任务。
故 list 承担池同步三步：探测数据仓交付池 → 离线校验 tar（manifest +
config 内容寻址指纹，与 docker inspect 实测等价）→ index 补注册
registered。只增不改：index 已有条目（add/activate 写入的实测指纹与
状态）一律不动，换包检测归 activate 的 load 实测线。数据集全集的浏览
与选择入口在 `task add` 的交互界面。TAR 列展示池介质在场性（release /
remove --purge 后的管理）。
"""

import json
import sys
from typing import Any, Dict, List

from ...core import exitcode
from .. import dataset, imgctl, schema, store
from ..schema import TasksetError

_HEADERS = ("INSTANCE_ID", "STATE", "ENABLED", "TAR")


def _row_of(entry, has_tar):
    # type: (Dict[str, Any], bool) -> List[str]
    return [
        str(entry["instance_id"]),
        str(entry.get("state") or "?"),
        "true" if entry.get("enabled") else "false",
        "yes" if has_tar else "-",
    ]


def _render_table(rows):
    # type: (List[List[str]]) -> str
    widths = [len(h) for h in _HEADERS]
    for row in rows:
        for i, cell in enumerate(row):
            widths[i] = max(widths[i], len(cell))
    lines = ["  ".join(h.ljust(widths[i]) for i, h in enumerate(_HEADERS))]
    for row in rows:
        lines.append("  ".join(cell.ljust(widths[i])
                                for i, cell in enumerate(row)))
    return "\n".join(lines)


def _sync_from_pool(index, dataset_path, logger):
    # type: (Dict[str, Any], Any, Any) -> int
    """池 → index 增量同步：探测数据仓、校验 tar、补注册。返回新增数。

    空池直接返回；数据集加载失败只 WARN 跳过（list 不因此失败）。校验
    失败 / 不在数据集 / 镜像名不符（换包）的 tar WARN 后不注册——注册
    表干净优先于表行数。
    """
    pool_dir = store.image_pool_dir()
    pool = store.pool_ids(pool_dir)
    if not pool:
        return 0
    try:
        records = dataset.load_dataset(
            dataset.resolve_dataset(dataset_path))
    except TasksetError as exc:
        sys.stderr.write("WARN：数据集加载失败，本次跳过池同步：%s\n" % exc)
        return 0
    by_iid = {str(rec["instance_id"]): rec for rec in records}

    added = []    # type: List[str]
    for iid in pool:
        if iid in index["tasks"]:
            continue    # 只增不改：已有条目的指纹与状态归 index 管
        if iid not in by_iid:
            sys.stderr.write("WARN：池内 %s.tar 不在数据集中，忽略\n" % iid)
            continue
        expected = str(by_iid[iid]["image"])
        info = imgctl.tar_image_info(store.image_tar_path(pool_dir, iid))
        if info is None:
            sys.stderr.write("WARN：%s.tar 校验失败（损坏或非 docker save "
                             "镜像），未注册\n" % iid)
            continue
        if expected not in info["tags"]:
            sys.stderr.write("WARN：%s.tar 镜像名 %s 与数据集期望 %r 不符"
                             "（换包？），未注册\n"
                             % (iid, info["tags"], expected))
            continue
        store.register(index, iid, expected, info["image_id"])
        added.append(iid)
    if added:
        store.save_index(index)
        print("已从交付池同步注册 %d 个任务：%s"
              % (len(added), "、".join(added)))
    store.log_audit(logger, "sync", "tasks", "added=%d pool=%d"
                    % (len(added), len(pool)))
    return len(added)


def run(args, logger):
    # type: (Any, Any) -> int
    state = getattr(args, "state", None)
    if state is not None and state not in schema.VALID_STATES:
        sys.stderr.write("无效 --state：%s（可选 %s）\n"
                         % (state, "/".join(schema.VALID_STATES)))
        return exitcode.EXIT_ARGS

    # 池同步（探测数据仓 → 校验 tar → 补注册）先于渲染
    index = store.load_index()
    _sync_from_pool(index, getattr(args, "dataset", None), logger)

    tasks = store.list_tasks(state)
    pool_dir = store.image_pool_dir()
    in_pool = set(store.pool_ids(pool_dir))    # 空池（目录不在场）为空集

    rows = []    # type: List[List[str]]
    payload = []    # type: List[Dict[str, Any]]
    for entry in tasks:
        iid = str(entry["instance_id"])
        has_tar = iid in in_pool
        rows.append(_row_of(entry, has_tar))
        payload.append({
            "instance_id": iid,
            "state": entry.get("state"),
            "enabled": bool(entry.get("enabled")),
            "image": entry.get("image"),
            "image_id": entry.get("image_id"),
            "active_session": entry.get("active_session"),
            "tar": has_tar,
        })

    if getattr(args, "json", False):
        print(json.dumps({"schema_version": "2", "tasks": payload},
                         ensure_ascii=False, indent=2))
    else:
        print(_render_table(rows))
    store.log_audit(logger, "list", "tasks", "n=%d%s"
                    % (len(payload),
                       "" if state is None else " state=%s" % state))
    return exitcode.EXIT_OK
