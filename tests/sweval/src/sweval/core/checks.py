# Copyright (c) KylinSoft Co., Ltd. 2026.All rights reserved.
# sweval is licensed under MIT LICENSE.
# See LICENSE file for more details.

"""检查结果公共结构与渲染：checkout 与 task doctor 共用。

设计偏离说明：M2 设计把 CheckResult/渲染放 env/report.py，但 task doctor
（M1）也要同一结构与输出格式；上移到 core 使 M1/M2 都只依赖 M0，
符合总纲依赖图（env/report.py 职责并入本文件）。

输出行格式（任务集管理设计 §5 流程 E，两条命令一致）：
    [OK]   #1  docker CLI —— 24.0.7
    [WARN] #21 rtk —— 未找到可执行文件 —— 修复：token-compressor-v1 plugin install -r opencode
末尾一行汇总。FAIL 与 WARN 必须给修复指引，OK 不给。
"""
import json
from dataclasses import dataclass
from typing import Dict, List, Optional

LEVEL_OK = "ok"
LEVEL_WARN = "warn"
LEVEL_FAIL = "fail"
LEVEL_SKIP = "skip"

_LEVEL_TAG = {
    LEVEL_OK: "[OK]",
    LEVEL_WARN: "[WARN]",
    LEVEL_FAIL: "[FAIL]",
    LEVEL_SKIP: "[SKIP]",
}


@dataclass
class CheckResult:
    id: int
    name: str          # snake_case 短名（--json 字段名）
    level: str         # ok / warn / fail / skip
    detail: str
    fix: Optional[str] = None


def count_levels(results: List[CheckResult]) -> Dict[str, int]:
    counts = {LEVEL_OK: 0, LEVEL_WARN: 0, LEVEL_FAIL: 0, LEVEL_SKIP: 0}
    for r in results:
        counts[r.level] = counts.get(r.level, 0) + 1
    return counts


def has_fail(results: List[CheckResult]) -> bool:
    return any(r.level == LEVEL_FAIL for r in results)


def render_text(results: List[CheckResult]) -> str:
    lines = []
    for r in results:
        line = "%-7s#%-2d %-18s —— %s" % (
            _LEVEL_TAG[r.level], r.id, r.name.replace("_", " "), r.detail)
        if r.fix:
            line += " —— 修复：%s" % r.fix
        lines.append(line)
    counts = count_levels(results)
    summary = "汇总：%d 项通过 / %d 项 WARN / %d 项 FAIL" % (
        counts[LEVEL_OK], counts[LEVEL_WARN], counts[LEVEL_FAIL])
    if counts[LEVEL_SKIP]:
        summary += " / %d 项 SKIP" % counts[LEVEL_SKIP]
    lines.append(summary)
    return "\n".join(lines)


def render_json(results: List[CheckResult]) -> str:
    counts = count_levels(results)
    payload = {
        "schema_version": "1",
        "items": [
            {"id": r.id, "name": r.name, "level": r.level,
             "detail": r.detail, "fix": r.fix}
            for r in results
        ],
        "ok": counts[LEVEL_OK],
        "warn": counts[LEVEL_WARN],
        "fail": counts[LEVEL_FAIL],
        "skip": counts[LEVEL_SKIP],
    }
    return json.dumps(payload, ensure_ascii=False, indent=2)
