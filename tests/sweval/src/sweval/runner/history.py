# Copyright (c) KylinSoft Co., Ltd. 2026.All rights reserved.
# sweval is licensed under MIT LICENSE.
# See LICENSE file for more details.

# -*- coding: utf-8 -*-
"""`sweval history`：只读列出已有 run（run_id / 时间 / 状态 / 有效 / 任务数）。"""

import json
import sys
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List, Optional

from ..core import exitcode, paths

_HEADERS = ("RUN_ID", "STARTED_AT", "FINISHED_AT", "STATUS", "VALID", "TASKS")


def _load_run_doc(rd):
    # type: (Path) -> Optional[Dict[str, Any]]
    try:
        obj = json.loads((rd / "run.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return obj if isinstance(obj, dict) else None


def _local_time(utc):
    # type: (Optional[str]) -> str
    """run.json 存 UTC ISO 串（Z 结尾）；终端展示转本地时区，失败原样。"""
    if not utc:
        return "-"
    try:
        dt = datetime.strptime(str(utc), "%Y-%m-%dT%H:%M:%SZ")
    except ValueError:
        return str(utc)
    return dt.astimezone().strftime("%Y-%m-%d %H:%M:%S")


def _fmt_valid(valid):
    # type: (Any) -> str
    if valid is True:
        return "true"
    if valid is False:
        return "false"
    return "-"


def _collect():
    # type: () -> List[Dict[str, Any]]
    """扫 runs/<run_id>/ 读 run.json；目录存在但 run.json 缺失/损坏记 ? 行。"""
    rows = []  # type: List[Dict[str, Any]]
    runs_root = paths.runs_dir()
    if not runs_root.is_dir():
        return rows
    for child in sorted(runs_root.iterdir()):
        if not child.is_dir():
            continue
        doc = _load_run_doc(child)
        if doc is None:
            rows.append({
                "run_id": child.name,
                "started_at": None,
                "finished_at": None,
                "status": "?",
                "valid": None,
                "tasks": 0,
                "dir": str(child),
            })
            continue
        tasks = doc.get("tasks")
        rows.append({
            "run_id": doc.get("run_id") or child.name,
            "started_at": doc.get("started_at"),
            "finished_at": doc.get("finished_at"),
            "status": doc.get("status"),
            "valid": doc.get("valid"),
            "tasks": len(tasks) if isinstance(tasks, list) else 0,
            "dir": str(child),
        })
    return rows


def _render_table(rows):
    # type: (List[Dict[str, Any]]) -> str
    table = [[
        str(r["run_id"]),
        _local_time(r.get("started_at")),
        _local_time(r.get("finished_at")),
        str(r.get("status") or "-"),
        _fmt_valid(r.get("valid")),
        str(r.get("tasks") if r.get("tasks") is not None else 0),
    ] for r in rows]
    widths = [len(h) for h in _HEADERS]
    for row in table:
        for i, cell in enumerate(row):
            widths[i] = max(widths[i], len(cell))
    lines = ["  ".join(h.ljust(widths[i]) for i, h in enumerate(_HEADERS))]
    for row in table:
        lines.append("  ".join(cell.ljust(widths[i])
                                for i, cell in enumerate(row)))
    return "\n".join(lines)


def run(args, logger):
    # type: (Any, Any) -> int
    limit = getattr(args, "limit", None)
    if limit is not None and limit < 1:
        sys.stderr.write("--limit 须为正整数\n")
        return exitcode.EXIT_ARGS
    rows = _collect()
    # 最新在前（started_at 降序）；缺时间的残行沉底
    rows.sort(key=lambda r: (str(r.get("started_at") or ""), str(r["run_id"])),
              reverse=True)
    total = len(rows)
    use_json = bool(getattr(args, "json", False))
    # 文本模式默认/显式 limit；--json 恒全量
    shown = rows if use_json or limit is None else rows[:limit]

    if use_json:
        payload = {"schema_version": "1", "total": total, "runs": rows}
        print(json.dumps(payload, ensure_ascii=False, indent=2))
    else:
        if not shown:
            print("无历史 run（%s 为空）" % paths.runs_dir())
        else:
            print(_render_table(shown))
            tail = "共 %d 个 run" % total
            if len(shown) < total:
                tail += "，显示前 %d 个（--limit 调整）" % len(shown)
            print(tail)
            print("详情：sweval analyze --run-id <RUN_ID>；删除：sweval gc --run-id <RUN_ID>")
    return exitcode.EXIT_OK
