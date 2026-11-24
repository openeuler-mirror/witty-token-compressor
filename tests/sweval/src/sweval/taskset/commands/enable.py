# Copyright (c) KylinSoft Co., Ltd. 2026.All rights reserved.
# sweval is licensed under MIT LICENSE.
# See LICENSE file for more details.

# -*- coding: utf-8 -*-
"""`sweval task enable` / `sweval task disable`：只改 enabled，不动文件。

enabled 与 state 正交（设计稿 §3.5）；默认评测集 = 处于
registered / active 且 enabled 的任务。
Step 2.5：无参数且为终端（TTY）时进入统一开关编辑（interactive.py），
初始勾选 = 各任务当前 enabled；回车后只写有变化的任务（enable 与
disable 两个入口共用同一交互）。非 TTY（管道/编排）维持报错退出码 2，
不卡死。
"""

import sys
from typing import Any, Dict, List, Optional, Tuple

from ...core import exitcode
from .. import interactive, store


def _interactive_diff(index):
    # type: (Any) -> Tuple[bool, Optional[Dict[str, List[str]]]]
    """TTY 下弹出开关编辑界面，返回 (是否进入了交互, 结果)。

    未进交互（非 TTY 或任务集为空）→ (False, None)；
    用户取消 → (True, None)；
    确认 → (True, {"enable": [iid...], "disable": [...]})，两列表均可为空
    （全部与当前一致 = 无变化）。
    """
    entries = [
        {"id": iid, "enabled": bool(entry.get("enabled")),
         "state": str(entry.get("state", "?"))}
        for iid, entry in sorted(index["tasks"].items())
    ]
    if not entries or not interactive.is_interactive():
        return False, None
    target = interactive.select_task_enabled(entries)
    if target is None:
        return True, None
    to_enable = [e["id"] for e in entries
                 if target[e["id"]] and not e["enabled"]]
    to_disable = [e["id"] for e in entries
                  if not target[e["id"]] and e["enabled"]]
    return True, {"enable": to_enable, "disable": to_disable}


def run(args, logger):
    # type: (Any, Any) -> int
    action = str(getattr(args, "action", ""))
    if action not in ("enable", "disable"):
        sys.stderr.write("内部错误：未知 action %r\n" % action)
        return exitcode.EXIT_ARGS
    enabled = action == "enable"
    verb = "启用" if enabled else "禁用"
    ids = list(getattr(args, "ids", []) or [])
    use_all = bool(getattr(args, "all", False))
    if use_all and ids:
        sys.stderr.write("不能同时指定任务 ID 与 --all\n")
        return exitcode.EXIT_ARGS

    index = store.load_index()

    if not use_all and not ids:
        # Step 2.5：无参数——TTY 进开关编辑；非 TTY 维持 rc=2（管道不卡死）
        entered, result = _interactive_diff(index)
        if entered:
            if result is None:
                store.log_audit(logger, action, "interactive", "cancelled")
                print("已取消")
                return exitcode.EXIT_OK
            to_enable = result["enable"]
            to_disable = result["disable"]
            if not to_enable and not to_disable:
                print("无变化")
                return exitcode.EXIT_OK
            for iid in to_enable:
                store.set_enabled(index, iid, True)
                print("已启用：%s" % iid)
            for iid in to_disable:
                store.set_enabled(index, iid, False)
                print("已禁用：%s" % iid)
            store.save_index(index)
            store.log_audit(logger, action,
                            "、".join(to_enable + to_disable),
                            "enable=%d disable=%d" % (len(to_enable),
                                                      len(to_disable)))
            return exitcode.EXIT_OK
        if not index["tasks"]:
            print("任务集为空，无任务可%s" % verb)
            return exitcode.EXIT_OK
        sys.stderr.write("请给出任务 ID（支持 repo 前缀）或 --all\n")
        return exitcode.EXIT_ARGS

    if use_all:
        targets = sorted(index["tasks"])    # type: List[str]
    else:
        targets = store.match_ids(sorted(index["tasks"]), ids)

    if not targets:
        print("任务集为空，无任务可%s" % ("启用" if enabled else "禁用"))
        return exitcode.EXIT_OK

    for iid in targets:
        store.set_enabled(index, iid, enabled)
        print("%s：%s" % ("已启用" if enabled else "已禁用", iid))
    store.save_index(index)
    store.log_audit(logger, action, "、".join(targets),
                    "n=%d" % len(targets))
    return exitcode.EXIT_OK
