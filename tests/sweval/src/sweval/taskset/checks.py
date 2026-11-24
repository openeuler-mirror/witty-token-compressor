# Copyright (c) KylinSoft Co., Ltd. 2026.All rights reserved.
# sweval is licensed under MIT LICENSE.
# See LICENSE file for more details.

# -*- coding: utf-8 -*-
"""E-2 任务集体检：检查项 #9、#14、#15（均为镜像类）。

设计依据：docs/rebuild/任务集管理重构设计稿.md §8。
两层结构（判定→渲染）：find_* 判定函数只读、返回结构化问题清单，
run_checks 渲染成 CheckResult 文本；`task doctor --fix` 复用同一判定
定位修复目标，不回 parse 文本 detail。

两态语义下的口径（testbed 在容器内，环境类体检不含 testbed 检查）：
- #9 只查 active 任务镜像（registered 任务不持有本地镜像）；
- #14 孤儿 = 本地任务镜像无 index active 记录（正常 release 后镜像
  已 rmi，registered 任务的 image 不算「有主」）；
- #15 孤儿会话 = index 无 active_session 指向的 work/<sid>/ 仍有
  docker 镜像残留（正常 release 留下的证据目录不算）。
docker 不可用时三项均 WARN（环境不满足，跳过）而非 FAIL。
"""

import json
from typing import Any, Dict, List, Optional, Tuple

from ..core import paths
from ..core.checks import (
    CheckResult,
    LEVEL_FAIL,
    LEVEL_OK,
    LEVEL_SKIP,
    LEVEL_WARN,
)
from . import imgctl, store

_DOCKER_WARN_FIX = "先运行 sweval checkout 排查 #1/#2 docker 环境"


# ---- 判定层（只读；doctor --fix 复用同一函数定位修复目标）----

def find_image_problems(index, images, logger=None):
    # type: (Dict[str, Any], List[str], Any) -> List[Tuple[str, str, str, str]]
    """#9 判定：active 任务镜像问题，返回 (iid, image, sid, reason)。

    reason：'missing'（镜像不在本地或 inspect 失败）/ 'mismatch'
    （inspect .Id != entry.image_id，entry.image_id 为 activate 导入
    tar 后的本地实测值）。images 为 imgctl.list_images() 结果
    （docker 可用为前提）。
    """
    problems = []    # type: List[Tuple[str, str, str, str]]
    for iid in sorted(index["tasks"]):
        entry = index["tasks"][iid]
        if entry["state"] != "active":
            continue
        image = str(entry.get("image") or "")
        sid = str(entry.get("active_session") or "")
        if image not in images:
            problems.append((iid, image, sid, "missing"))
            continue
        actual = imgctl.image_id(image, logger=logger)
        if actual is None:
            problems.append((iid, image, sid, "missing"))
        elif actual != str(entry.get("image_id") or ""):
            problems.append((iid, image, sid, "mismatch"))
    return problems


def find_orphan_images(index, images):
    # type: (Dict[str, Any], List[str]) -> List[str]
    """#14 判定：本地任务镜像中 index 无 active 记录的（孤儿）。

    两态语义：registered 任务不持有本地镜像（release 已 rmi），故仅
    active 任务的 entry.image 算「有主」。
    """
    known = set()
    for entry in index["tasks"].values():
        if entry.get("state") != "active":
            continue
        image = entry.get("image")
        if isinstance(image, str) and image:
            known.add(image)
    return [img for img in images if img not in known]


def find_orphan_sessions(index, images, logger=None):
    # type: (Dict[str, Any], Optional[List[str]], Any) -> List[Dict[str, Any]]
    """#15 判定：孤儿会话 = index 无 active_session 指向的 work/<sid>/
    且仍有 docker 镜像残留；正常 release 留下的证据目录（tasks.json /
    eval.jsonl / prompts/）不算。

    images 为 imgctl.list_images() 结果；None（docker 不可用）时不
    判定，返回空列表（渲染层走 WARN）。residual_images 已扣除 active
    任务的镜像引用（引用计数与 release 一致）。tasks.json 不可读的
    会话不猜镜像：其残留由 #14 兜底（index 无 active 记录时）。
    """
    if images is None:
        return []
    active_sids = set()
    for entry in index["tasks"].values():
        if entry["state"] == "active":
            sid = entry.get("active_session")
            if isinstance(sid, str) and sid:
                active_sids.add(sid)
    refs = store.referenced_images(index, None)
    work_root = paths.data_root() / "work"
    try:
        sid_dirs = [d for d in work_root.iterdir() if d.is_dir()]
    except OSError:
        sid_dirs = []
    orphans = []    # type: List[Dict[str, Any]]
    for sid_dir in sorted(sid_dirs):
        sid = sid_dir.name
        if sid in active_sids:
            continue
        residual = set()
        tj = sid_dir / "tasks.json"
        if tj.is_file():
            try:
                with open(str(tj), encoding="utf-8") as f:
                    obj = json.load(f)
                for t in obj.get("tasks", []):
                    if isinstance(t, dict):
                        image = t.get("image")
                        if (isinstance(image, str) and image in images
                                and image not in refs):
                            residual.add(image)
            except (OSError, ValueError):
                residual = set()    # 不猜：镜像留给 #14 兜底
        if residual:
            orphans.append({"sid": sid,
                            "residual_images": sorted(residual)})
    return orphans


# ---- 渲染层（run_checks）----

def _row(iid, check_id, name, level, detail, fix=None):
    # type: (str, int, str, str, str, Optional[str]) -> CheckResult
    full = "%s：%s" % (iid, detail)
    if fix is None:
        return CheckResult(id=check_id, name=name, level=level, detail=full)
    return CheckResult(id=check_id, name=name, level=level, detail=full, fix=fix)


def run_checks(logger=None):
    # type: (Optional[Any]) -> List[CheckResult]
    """执行 E-2 只读检查（#9、#14、#15）。index 损坏抛 TasksetError
    （doctor 命令捕获）。"""
    index = store.load_index()  # TasksetError 往上抛
    tasks = index["tasks"]
    results = []  # type: List[CheckResult]
    actives = [iid for iid, entry in tasks.items()
               if entry["state"] == "active"]
    images = imgctl.list_images(logger=logger)

    # ---- #9 镜像一致（active；docker 不可用 → WARN 汇总行）----
    if images is None:
        results.append(CheckResult(
            id=9, name="image_state", level=LEVEL_WARN,
            detail="环境不满足（docker 不可用），跳过",
            fix=_DOCKER_WARN_FIX))
    elif not actives:
        results.append(CheckResult(id=9, name="image_state", level=LEVEL_SKIP,
                                   detail="无 active 任务"))
    else:
        problems = find_image_problems(index, images, logger)
        bad = {p[0] for p in problems}
        for iid in actives:
            if iid in bad:
                continue
            results.append(_row(
                iid, 9, "image_state", LEVEL_OK,
                "镜像在本地且 Id 一致（%s…）"
                % str(tasks[iid].get("image_id") or "")[:19]))
        for iid, image, sid, reason in problems:
            why = ("镜像不在本地：%s" % image) if reason == "missing" \
                else ("镜像 Id 不一致：本地/期望见 index（镜像 %s）" % image)
            results.append(_row(
                iid, 9, "image_state", LEVEL_FAIL,
                "%s（会话 %s）" % (why, sid),
                fix="doctor --fix 触发 release 回收会话（镜像回收、状态回"
                    " registered）；重新 activate 由评测程序下次自然进行"))

    # ---- #14 孤儿镜像（docker 不可用 → WARN 汇总行）----
    if images is None:
        results.append(CheckResult(
            id=14, name="orphan_images", level=LEVEL_WARN,
            detail="环境不满足（docker 不可用），跳过",
            fix=_DOCKER_WARN_FIX))
    else:
        orphans = find_orphan_images(index, images)
        if not orphans:
            results.append(CheckResult(
                id=14, name="orphan_images", level=LEVEL_OK,
                detail="本地任务镜像 %d 个均有 active 记录" % len(images)))
        else:
            for image in orphans:
                results.append(CheckResult(
                    id=14, name="orphan_images", level=LEVEL_FAIL,
                    detail="孤儿镜像（index 无 active 记录）：%s" % image,
                    fix="doctor --fix 按精确镜像名 rmi（禁 prune）"))

    # ---- #15 孤儿会话（判据：docker 镜像残留；docker 不可用 → WARN）----
    if images is None:
        results.append(CheckResult(
            id=15, name="orphan_sessions", level=LEVEL_WARN,
            detail="环境不满足（docker 不可用），跳过",
            fix=_DOCKER_WARN_FIX))
    else:
        session_orphans = find_orphan_sessions(index, images, logger)
        if not session_orphans:
            results.append(CheckResult(
                id=15, name="orphan_sessions", level=LEVEL_OK,
                detail="无孤儿会话（正常 release 留下的证据目录不算）"))
        else:
            for o in session_orphans:
                results.append(CheckResult(
                    id=15, name="orphan_sessions", level=LEVEL_FAIL,
                    detail="孤儿会话 %s：镜像残留：%s"
                           % (o["sid"], "、".join(o["residual_images"])),
                    fix="doctor --fix 按流程 C' 回收（rmi 残留镜像，"
                        "证据文件保留）"))
    return results
