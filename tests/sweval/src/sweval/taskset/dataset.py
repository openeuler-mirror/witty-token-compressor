# Copyright (c) KylinSoft Co., Ltd. 2026.All rights reserved.
# sweval is licensed under MIT LICENSE.
# See LICENSE file for more details.

# -*- coding: utf-8 -*-
"""随仓数据集直读（任务集管理重构设计 §3.2，D5 决策）。

数据集是任务元数据的唯一来源：SWE-bench_Lite_test.jsonl 随包分发于
taskset/data/ 下，所有命令（add / activate / info / list…）一律经本模块
读取与检索，禁止各处自行 open jsonl、禁止再设 catalog 之类的派生档。
镜像 image_id 属本机实测事实（数据集无此字段），归 index.json，不经
本模块。

校验语义（沿用 0.1.X packtool 实测口径）：
- 必填非空 str：instance_id / repo / version / image / eval_script /
  eval_type / log_parser / base_commit / test_patch /
  environment_setup_commit / problem_statement；
- 可选 str：created_at / difficulty（官方 300 行中 difficulty 2/3 为
  空串；缺失/非 str 归一为空串，不拒绝）；
- FAIL_TO_PASS / PASS_TO_PASS 必须为字符串列表（空列表合法）；
- instance_id 重复视为数据集异常。

防泄漏纪律（设计 §7.4）：
- EVAL_FIELDS 是 eval.jsonl 落盘白名单（不含 gold patch 与
  hints_text），只在本模块定义、别处引用；
- 会话 prompts/ 只写 problem_statement。

依赖约束（验收 10.3）：本模块只用标准库。
"""

import json
from pathlib import Path
from typing import Any, Dict, List, Optional

from .schema import TasksetError

DATASET_FILENAME = "SWE-bench_Lite_test.jsonl"

# eval.jsonl 落盘白名单（防泄漏：gold patch 与 hints_text 禁止入内）
EVAL_FIELDS = (
    "instance_id", "image", "repo", "version", "eval_script", "eval_type",
    "log_parser", "FAIL_TO_PASS", "PASS_TO_PASS", "base_commit", "test_patch",
)

# 必填非空 str（缺任一视为数据集异常）
REQUIRED_STR_FIELDS = (
    "instance_id", "repo", "version", "image", "eval_script", "eval_type",
    "log_parser", "base_commit", "test_patch", "environment_setup_commit",
    "problem_statement",
)
# 官方 300 行实测：created_at 全有值、difficulty 2/3 为空串；二者缺失或
# 非 str 归一为空串，不拒绝（空串本身原样保留）
OPTIONAL_STR_FIELDS = ("created_at", "difficulty")
LIST_FIELDS = ("FAIL_TO_PASS", "PASS_TO_PASS")  # 空 list 合法

_MAX_CANDIDATES = 20


def builtin_dataset_path():
    # type: () -> Optional[Path]
    """包内置数据集（基于 __file__ 定位，任意工作目录可用）。"""
    candidate = Path(__file__).resolve().parent / "data" / DATASET_FILENAME
    return candidate if candidate.is_file() else None


def resolve_dataset(explicit=None):
    # type: (Optional[str]) -> Path
    """--dataset 显式路径优先，否则包内置；两者皆无报错。"""
    if explicit:
        given = Path(explicit).expanduser()
        if not given.is_file():
            raise TasksetError("数据集不存在：%s" % given)
        return given
    builtin = builtin_dataset_path()
    if builtin is None:
        raise TasksetError(
            "包内置数据集缺失：%s（可用 --dataset 显式指定 jsonl 路径）"
            % (Path(__file__).resolve().parent / "data" / DATASET_FILENAME))
    return builtin


def load_dataset(path):
    # type: (Path) -> List[Dict[str, Any]]
    """逐行读 jsonl 并校验必备字段；instance_id 重复视为数据集异常。"""
    records = []  # type: List[Dict[str, Any]]
    seen = set()  # type: set
    try:
        fobj = open(str(path), encoding="utf-8")
    except OSError as exc:
        raise TasksetError("数据集读取失败：%s" % exc)
    with fobj:
        for lineno, line in enumerate(fobj, 1):
            if not line.strip():
                continue
            try:
                rec = json.loads(line)
            except ValueError as exc:
                raise TasksetError("数据集第 %d 行解析失败：%s" % (lineno, exc))
            if not isinstance(rec, dict):
                raise TasksetError("数据集第 %d 行应为对象" % lineno)
            _validate_record(rec, lineno)
            iid = rec["instance_id"]
            if iid in seen:
                raise TasksetError("数据集 instance_id 重复：%s" % iid)
            seen.add(iid)
            records.append(rec)
    if not records:
        raise TasksetError("数据集为空：%s" % path)
    return records


def _validate_record(rec, lineno):
    # type: (Dict[str, Any], int) -> None
    for field in REQUIRED_STR_FIELDS:
        value = rec.get(field)
        if not isinstance(value, str) or not value:
            raise TasksetError("数据集第 %d 行缺少字段 %s（或非非空字符串）"
                               % (lineno, field))
    for field in OPTIONAL_STR_FIELDS:
        if not isinstance(rec.get(field), str):
            rec[field] = ""
    for field in LIST_FIELDS:
        value = rec.get(field)
        if not isinstance(value, list) \
                or not all(isinstance(x, str) for x in value):
            raise TasksetError("数据集第 %d 行的 %s 应为字符串列表"
                               % (lineno, field))


# ---------------------------------------------------------------------------
# 任务选择（ID 模式 / 仓库过滤 / 子串过滤；picker 的数据源）

def match_records(records, patterns):
    # type: (List[Dict[str, Any]], List[str]) -> List[Dict[str, Any]]
    """ID 模式解析：精确 instance_id 或前缀。0/多命中报错列候选（同
    store.match_ids 语义，绝不静默取第一个）；保持输入顺序，去重。"""
    known = sorted(r["instance_id"] for r in records)
    by_iid = {r["instance_id"]: r for r in records}
    resolved = []  # type: List[Dict[str, Any]]
    resolved_iids = set()  # type: set
    for pat in patterns:
        hits = [k for k in known if k == pat or k.startswith(pat)]
        if not hits:
            raise TasksetError("没有匹配 %r 的任务。可选任务共 %d 个"
                               % (pat, len(known)))
        if len(hits) > 1:
            raise TasksetError("%r 匹配到 %d 个任务，请写全 instance_id：%s"
                               % (pat, len(hits), _fmt_candidates(hits)))
        iid = hits[0]
        if iid not in resolved_iids:
            resolved_iids.add(iid)
            resolved.append(by_iid[iid])
    return resolved


def _fmt_candidates(ids):
    # type: (List[str]) -> str
    shown = ids[:_MAX_CANDIDATES]
    text = "、".join(shown)
    if len(ids) > _MAX_CANDIDATES:
        text += "（共 %d 个，仅列前 %d 个）" % (len(ids), len(shown))
    return text


def repos_of(records):
    # type: (List[Dict[str, Any]]) -> List[str]
    """数据集内仓库全名列表（保持首现顺序；picker L1 分组用）。"""
    repos = []  # type: List[str]
    for rec in records:
        if rec["repo"] not in repos:
            repos.append(rec["repo"])
    return repos


def filter_repo(records, repo):
    # type: (List[Dict[str, Any]], str) -> List[Dict[str, Any]]
    """--repo：repo 全名（org/name）或末段名（如 django → django/django）。

    命中 0 个 repo 报错列出全部候选；命中多个报错列候选。"""
    repos = repos_of(records)
    hits = [r for r in repos if r == repo or r.endswith("/" + repo)]
    if not hits:
        raise TasksetError("没有匹配 %r 的仓库。可选：%s"
                           % (repo, "、".join(repos)))
    if len(hits) > 1:
        raise TasksetError("%r 匹配到 %d 个仓库，请写全 org/name：%s"
                           % (repo, len(hits), "、".join(hits)))
    return [r for r in records if r["repo"] == hits[0]]


def filter_search(records, word):
    # type: (List[Dict[str, Any]], str) -> List[Dict[str, Any]]
    """--search：instance_id 或 problem_statement 子串匹配。"""
    hits = [r for r in records
            if word in r["instance_id"] or word in r["problem_statement"]]
    if not hits:
        raise TasksetError("没有 instance_id / problem_statement 含 %r 的任务"
                           % word)
    return hits


def testbed_dir_of(image):
    # type: (str) -> str
    """swebench/sweb.eval.x86_64.django_1776_django-12708:latest →
    django_1776_django-12708（设计 §1.2）。"""
    if "sweb.eval." not in image:
        raise TasksetError("镜像名不含 sweb.eval. 段：%s" % image)
    part = image.split("sweb.eval.")[1].split(":", 1)[0]
    if "." not in part:
        raise TasksetError("镜像名无法解析 testbed_dir：%s" % image)
    return part.split(".", 1)[1]
