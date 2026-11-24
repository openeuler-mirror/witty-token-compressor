# Copyright (c) KylinSoft Co., Ltd. 2026.All rights reserved.
# sweval is licensed under MIT LICENSE.
# See LICENSE file for more details.

# -*- coding: utf-8 -*-
"""`sweval task doctor`：E-2 体检（#9、#14、#15）+ `--fix` 自动修复。

--fix 分派顺序（每步后重查镜像/重载 index，前序修复影响后序判定）：
#9 release（复用 release 命令，任务回 registered）→ #14 精确 rmi →
#15 孤儿会话回收（rmi 残留镜像；证据文件保留）。

--confirm（用户决策）：默认 --fix 直接修不问；加 --confirm 后破坏性
动作（#9 release / #14 rmi / #15 会话回收）逐项 y/n；非 TTY + --confirm
时该动作跳过并记入失败清单（命令不崩溃）。
退出码：--fix 后 rc=1 仅当修复失败/未修复清单非空；可修项修复成功
不再计 FAIL。
"""

import argparse
import sys
from typing import Any, List

from ...core import exitcode
from ...core.checks import (
    count_levels,
    has_fail,
    render_json,
    render_text,
)
from .. import imgctl, store
from ..checks import (
    find_image_problems,
    find_orphan_images,
    find_orphan_sessions,
    run_checks,
)
from . import release as release_cmd


def _note(use_json, message):
    # type: (bool, str) -> None
    """--fix 进度输出；--json 模式走 stderr（stdout 留给 JSON）。"""
    stream = sys.stderr if use_json else sys.stdout
    stream.write("%s\n" % message)


def _confirm_action(ask, message):
    # type: (bool, str) -> bool
    """--confirm 时破坏性动作 y/n；非 TTY 跳过（记入失败清单）。"""
    if not ask:
        return True
    if not sys.stdin.isatty():
        sys.stderr.write("stdin 非终端，无法确认，跳过：%s\n" % message)
        return False
    try:
        answer = input("确认 %s？[y/N] " % message)
    except EOFError:
        answer = ""
    return answer.strip().lower() in ("y", "yes")


def run(args, logger):
    # type: (Any, Any) -> int
    fix = bool(getattr(args, "fix", False))
    ask = bool(getattr(args, "confirm", False))
    use_json = bool(getattr(args, "json", False))
    try:
        results = run_checks(logger=logger)
    except store.TasksetError as exc:
        sys.stderr.write("任务集 index 不可用：%s\n"
                         "请先运行 sweval checkout 确认 #5 数据根状态。\n" % exc)
        return exitcode.EXIT_FAIL
    print(render_json(results) if use_json else render_text(results))
    levels = count_levels(results)
    store.log_audit(logger, "doctor", "index",
                    "ok=%d warn=%d fail=%d skip=%d"
                    % (levels["ok"], levels["warn"],
                       levels["fail"], levels["skip"]))
    if not fix:
        return exitcode.EXIT_FAIL if has_fail(results) else exitcode.EXIT_OK

    failures = _apply_fixes(ask, use_json, logger)
    if failures:
        sys.stderr.write("修复失败 / 未修复清单：\n  %s\n" % "\n  ".join(failures))
        store.log_audit(logger, "doctor-fix", "index",
                        "fail=%d" % len(failures))
        return exitcode.EXIT_FAIL
    store.log_audit(logger, "doctor-fix", "index", "ok")
    return exitcode.EXIT_OK


def _apply_fixes(ask, use_json, logger):
    # type: (bool, bool, Any) -> List[str]
    """按 #9 → #14 → #15 分派修复，返回失败清单。"""
    failures = []    # type: List[str]
    index = store.load_index()
    images = imgctl.list_images(logger=logger)

    # ---- #9 active 镜像缺失/不一致 → release（只回收；重新 activate
    #      留给评测程序下次自然调用，doctor 不代劳）
    if images is not None:
        for iid, image, sid, reason in find_image_problems(index, images,
                                                           logger):
            why = "镜像不在本地" if reason == "missing" else "镜像 Id 不一致"
            if not _confirm_action(ask, "#9 release 会话 %s（%s：%s，任务回"
                                        " registered）" % (sid, why, image)):
                failures.append("%s：会话 %s 的 #9 修复未执行（未确认）"
                                % (iid, sid))
                continue
            rc = release_cmd.run(argparse.Namespace(session_id=sid), logger)
            if rc != exitcode.EXIT_OK:
                failures.append("%s：release 会话 %s 失败 rc=%d（保持 active）"
                                % (iid, sid, rc))
            else:
                _note(use_json, "已回收会话（#9 %s）：%s（%s）"
                             % (why, sid, iid))
                store.log_audit(logger, "doctor-fix", "#9 %s" % iid,
                                "release sid=%s" % sid)
            index = store.load_index()    # release 内部已写 index，重载

    # ---- #14 孤儿镜像 → 精确 rmi（禁 prune）
    images = imgctl.list_images(logger=logger)    # 重查（release 已 rmi）
    if images is not None:
        for image in find_orphan_images(index, images):
            if not _confirm_action(ask, "#14 删除孤儿镜像 %s（index 无 active"
                                        " 记录）" % image):
                failures.append("#14：孤儿镜像 %s 未删（未确认）" % image)
                continue
            if imgctl.remove_image_fully(image, logger=logger):
                _note(use_json, "已删除孤儿镜像（#14）：%s" % image)
                store.log_audit(logger, "doctor-fix", "#14", "rmi %s" % image)
            else:
                failures.append("#14：docker rmi %s 失败" % image)

    # ---- #15 孤儿会话 → 流程 C' 式回收（rmi 残留镜像；
    #      证据文件 tasks.json / eval.jsonl / prompts/ 保留）
    images = imgctl.list_images(logger=logger)
    if images is not None:
        for orphan in find_orphan_sessions(index, images, logger):
            sid = orphan["sid"]
            if not _confirm_action(ask, "#15 回收孤儿会话 %s（rmi 残留镜像，"
                                        "证据文件保留）" % sid):
                failures.append("#15：孤儿会话 %s 未回收（未确认）" % sid)
                continue
            ok = True
            for image in orphan["residual_images"]:
                if imgctl.remove_image_fully(image, logger=logger):
                    _note(use_json, "已回收会话残留镜像（#15）：%s（%s）"
                                 % (sid, image))
                else:
                    failures.append("#15：%s rmi %s 失败" % (sid, image))
                    ok = False
            if ok:
                _note(use_json, "已回收孤儿会话（#15）：%s" % sid)
                store.log_audit(logger, "doctor-fix", "#15",
                                "recycle sid=%s" % sid)
    return failures
