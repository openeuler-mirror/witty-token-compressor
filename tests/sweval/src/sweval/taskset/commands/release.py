# Copyright (c) KylinSoft Co., Ltd. 2026.All rights reserved.
# sweval is licensed under MIT LICENSE.
# See LICENSE file for more details.

# -*- coding: utf-8 -*-
"""`sweval task release`：会话回收（任务集管理设计 §5.4 流程 C'）。

逐任务：删残留容器 → 引用计数（其他 active 会话占用的镜像跳过 rmi）
→ docker rmi 精确镜像名（禁 prune）→ to_registered、清 active_session。
池 tar 常驻不动（D3：交付介质不随会话生命周期）；work/<sid>/ 全部为
会话证据（tasks.json / eval.jsonl / prompts/ / 日志），一律保留。

单任务失败不中断；失败的任务保持 active（镜像还在），重跑 release 幂等收尾。

--all：从 index 枚举全部 active 会话逐个回收（每会话重新 load index，
故镜像引用计数天然按回收顺序递减）；任一会话失败不中断，末尾汇总。
"""

import json
import sys
from typing import Any, Dict, List, Optional

from ...core import exitcode, paths
from .. import imgctl, store
from ..schema import TasksetError


def _read_session(sid):
    # type: (str) -> Optional[Dict[str, Any]]
    """读 work/<sid>/tasks.json；不存在返回 None（rc=1，不猜测、不清扫全局）。"""
    path = paths.work_dir(sid) / "tasks.json"
    if not path.is_file():
        return None
    try:
        with open(str(path), encoding="utf-8") as f:
            obj = json.load(f)
    except OSError as e:
        raise TasksetError("读取 %s 失败：%s" % (path, e))
    except ValueError as e:
        raise TasksetError("%s 解析失败：%s" % (path, e))
    if not isinstance(obj, dict) or not isinstance(obj.get("tasks"), list):
        raise TasksetError("%s 结构非法（tasks 应为数组）" % path)
    return obj


def _active_sessions(index):
    # type: (Dict[str, Any]) -> List[str]
    """index 中仍处于 active 的会话号（去重升序）。"""
    sids = set()
    for entry in index["tasks"].values():
        sid = entry.get("active_session")
        if entry.get("state") == "active" and isinstance(sid, str) and sid:
            sids.add(sid)
    return sorted(sids)


def _release_session(sid, logger):
    # type: (str, Any) -> int
    """回收单个会话；返回退出码。--all 时按会话号顺序逐个调用。"""
    session = _read_session(sid)
    if session is None:
        sys.stderr.write("会话 %s 不存在：%s 缺失\n"
                         % (sid, paths.work_dir(sid) / "tasks.json"))
        return exitcode.EXIT_FAIL

    index = store.load_index()
    still_active = [
        t["instance_id"] for t in session["tasks"]
        if isinstance(t, dict) and isinstance(t.get("instance_id"), str)
        and index["tasks"].get(t["instance_id"], {}).get("active_session") == sid
    ]
    if not still_active:
        # C.9 幂等：index 中已无本会话的 active 任务
        print("会话 %s 已回收（幂等，无需操作）" % sid)
        store.log_audit(logger, "release", sid, "already-released")
        return exitcode.EXIT_OK

    refs = store.referenced_images(index, sid)
    failures = []      # type: List[str]
    released = []      # type: List[str]
    skipped_rmi = []   # type: List[str]

    for t in session["tasks"]:
        if not isinstance(t, dict):
            continue
        iid = t.get("instance_id")
        image = t.get("image")
        if not isinstance(iid, str) or not isinstance(image, str):
            continue
        entry = index["tasks"].get(iid)
        if entry is None or entry.get("active_session") != sid:
            continue    # 任务不在本会话（或已回收）

        if image in refs:
            skipped_rmi.append(iid)
            print("跳过 rmi（镜像 %s 被其他 active 会话引用）：%s" % (image, iid))
        elif imgctl.remove_image_fully(image, logger=logger):
            print("已回收镜像：%s（%s）" % (image, iid))
        else:
            failures.append("%s：docker rmi %s 失败（保持 active，重试 release）"
                            % (iid, image))
            continue    # 镜像还在 → 保持 active（C'.8）

        try:
            store.to_registered(index, iid, sid)
            released.append(iid)
        except TasksetError as exc:
            failures.append("%s：%s" % (iid, exc))

    if released or failures or skipped_rmi:
        store.save_index(index)    # 失败也照写（成功的已迁移，失败的保持 active）

    if failures:
        sys.stderr.write("回收失败清单：\n  %s\n" % "\n  ".join(failures))
        store.log_audit(logger, "release", sid,
                        "partial n=%d fail=%d" % (len(released), len(failures)))
        return exitcode.EXIT_FAIL

    print("会话 %s 回收完成：%d 个任务回到 registered；"
          "tasks.json / eval.jsonl / prompts/ 已保留（池 tar 不动）"
          % (sid, len(released)))
    store.log_audit(logger, "release", sid, "n=%d" % len(released))
    return exitcode.EXIT_OK


def run(args, logger):
    # type: (Any, Any) -> int
    sid = str(getattr(args, "session_id", "") or "")
    release_all = bool(getattr(args, "all", False))
    if release_all and sid:
        sys.stderr.write("--all 与 <session_id> 互斥，二者只能给一个\n")
        return exitcode.EXIT_ARGS
    if not release_all and not sid:
        sys.stderr.write("缺少 <session_id>（sweval task release <SESSION_ID>），"
                         "或用 --all 回收全部会话\n")
        return exitcode.EXIT_ARGS

    if not release_all:
        return _release_session(sid, logger)

    sids = _active_sessions(store.load_index())
    if not sids:
        print("没有待回收的会话（幂等，无需操作）")
        store.log_audit(logger, "release", "*", "already-released")
        return exitcode.EXIT_OK

    total = len(sids)
    print("--all：待回收会话 %d 个：%s" % (total, ", ".join(sids)))
    failed = []   # type: List[str]
    for i, one in enumerate(sids, 1):
        print("\n[%d/%d] 回收会话 %s" % (i, total, one))
        if _release_session(one, logger) != exitcode.EXIT_OK:
            failed.append(one)

    print("\n--all 回收完成：成功 %d / %d 个会话" % (total - len(failed), total))
    if failed:
        sys.stderr.write("回收失败会话：%s\n（可单独重跑 sweval task release <SESSION_ID>）\n"
                         % ", ".join(failed))
        return exitcode.EXIT_FAIL
    return exitcode.EXIT_OK
