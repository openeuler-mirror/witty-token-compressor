# Copyright (c) KylinSoft Co., Ltd. 2026.All rights reserved.
# sweval is licensed under MIT LICENSE.
# See LICENSE file for more details.

# -*- coding: utf-8 -*-
"""`sweval task info`：只读查看单个任务（设计 §5.1：三源标注）。

数据集全集为检索域（0/多命中报错列候选）；渲染合并 index 状态标注与
tar 在场性。提示词取数：active 会话落盘文件优先（现场证据），其次
数据集 problem_statement（bundle manifest 线已退役）。
"""

import json
import sys
from pathlib import Path
from typing import Any, Dict, Optional

from ...core import exitcode, paths
from .. import dataset, store
from ..schema import TasksetError

_PREVIEW_CHARS = 2500   # 终端默认截断字符数（--full / --json 不受限）


def _fmt_bytes(size):
    # type: (Optional[int]) -> str
    if size is None:
        return "-"
    return "%.2fG" % (size / (1 << 30))


def _load_prompt(iid, rec, entry, logger):
    # type: (str, Dict[str, Any], Optional[Dict[str, Any]], Any) -> Dict[str, Any]
    """提示词取数：active 会话落盘文件优先，其次数据集 problem_statement。

    返回 {"source": "session_file"|"dataset", "text": str}。
    """
    session_id = entry.get("active_session") if entry is not None else None
    if entry is not None and entry.get("state") == "active" and session_id:
        p = paths.work_dir(str(session_id)) / "prompts" / ("%s.txt" % iid)
        if p.is_file():
            try:
                text = p.read_text(encoding="utf-8", errors="replace")
            except OSError:
                text = None
            if text is not None:
                return {"source": "session_file", "text": text}
    text = rec.get("problem_statement")
    if not isinstance(text, str) or not text:
        raise TasksetError("任务 %s 的数据集记录缺 problem_statement" % iid)
    return {"source": "dataset", "text": text}


def _tar_info(pool_dir, iid):
    # type: (Path, str) -> Dict[str, Any]
    """池 tar 在场信息：{"path": str|None, "bytes": int}。"""
    tar = store.image_tar_path(pool_dir, iid)
    try:
        return {"path": str(tar), "bytes": tar.stat().st_size}
    except OSError:
        return {"path": str(tar), "bytes": 0}


def _basic_payload(iid, rec, entry, pool_dir):
    # type: (str, Dict[str, Any], Optional[Dict[str, Any]], Path) -> Dict[str, Any]
    tar = _tar_info(pool_dir, iid)
    return {
        "instance_id": iid,
        "repo": rec.get("repo"),
        "state": entry.get("state") if entry is not None else "unregistered",
        "enabled": bool(entry.get("enabled")) if entry is not None else False,
        "image": rec.get("image"),
        "image_id": entry.get("image_id") if entry is not None else None,
        "active_session": entry.get("active_session") if entry is not None else None,
        "tar_path": tar["path"],
        "tar_bytes": tar["bytes"] if tar["path"] is not None else None,
    }


def _print_basic(iid, rec, entry, pool_dir):
    # type: (str, Dict[str, Any], Optional[Dict[str, Any]], Path) -> None
    tar = _tar_info(pool_dir, iid)
    rows = (
        ("instance_id", iid),
        ("repo", str(rec.get("repo") or "-")),
        ("state", str(entry.get("state") if entry is not None
                      else "unregistered")),
        ("enabled", ("true" if entry.get("enabled") else "false")
                    if entry is not None else "-"),
        ("image", str(rec.get("image") or "-")),
        ("image_id", str(entry.get("image_id") or "-")
                     if entry is not None else "-"),
        ("active_session", str(entry.get("active_session") or "-")
                           if entry is not None else "-"),
        ("tar", "-" if tar["path"] is None
                else "%s%s" % (tar["path"],
                               "" if tar["bytes"] else "（不在场）")),
        ("tar_bytes", "%s（%s bytes）" % (
            _fmt_bytes(tar["bytes"] or None), tar["bytes"])
            if tar["bytes"] else "-"),
    )
    width = max(len(k) for k, _ in rows)
    print("任务 %s：" % iid)
    for key, val in rows:
        print("  %s：%s" % (key.ljust(width), val))


def _print_prompt(prompt, full):
    # type: (Dict[str, Any], bool) -> None
    text = prompt["text"]
    nbytes = len(text.encode("utf-8"))
    print()
    print("提示词（来源=%s，%d 字节）：" % (prompt["source"], nbytes))
    if full or len(text) <= _PREVIEW_CHARS:
        print(text)
    else:
        print("%s" % text[:_PREVIEW_CHARS])
        print("……（超过 %d 字符已截断，--full 看全文）" % _PREVIEW_CHARS)


def run(args, logger):
    # type: (Any, Any) -> int
    pattern = str(getattr(args, "task_id", "") or "").strip()
    if not pattern:
        sys.stderr.write("缺少任务 ID（instance_id 或唯一前缀）\n")
        return exitcode.EXIT_ARGS

    try:
        records = dataset.load_dataset(
            dataset.resolve_dataset(getattr(args, "dataset", None)))
    except TasksetError as exc:
        sys.stderr.write("参数错误：%s\n" % exc)
        return exitcode.EXIT_ARGS
    known = sorted(rec["instance_id"] for rec in records)
    index = store.load_index()
    if pattern in index["tasks"] and pattern not in known:
        sys.stderr.write("任务 %s 在 index 中但不在数据集（index 陈旧，"
                         "可 remove 清理）\n" % pattern)
        return exitcode.EXIT_FAIL
    try:
        iid = store.match_ids(known, [pattern])[0]
    except TasksetError:
        # 数据集 0 命中：index 陈旧条目给定向提示
        stale = [i for i in index["tasks"] if i.startswith(pattern)]
        if stale:
            sys.stderr.write("任务 %r 不在数据集；index 有近似陈旧条目：%s\n"
                             % (pattern, "、".join(stale)))
            return exitcode.EXIT_FAIL
        raise

    rec = dataset.match_records(records, [iid])[0]
    entry = index["tasks"].get(iid)
    pool_dir = store.image_pool_dir()
    prompt = _load_prompt(iid, rec, entry, logger)

    if getattr(args, "json", False):
        payload = {
            "schema_version": "2",
            "task": _basic_payload(iid, rec, entry, pool_dir),
            "prompt": {
                "source": prompt["source"],
                "bytes": len(prompt["text"].encode("utf-8")),
                "text": prompt["text"],
            },
        }
        print(json.dumps(payload, ensure_ascii=False, indent=2))
    else:
        _print_basic(iid, rec, entry, pool_dir)
        _print_prompt(prompt, bool(getattr(args, "full", False)))

    store.log_audit(logger, "info", iid, "source=%s" % prompt["source"])
    return exitcode.EXIT_OK
