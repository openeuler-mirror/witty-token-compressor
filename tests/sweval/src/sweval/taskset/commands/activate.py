# Copyright (c) KylinSoft Co., Ltd. 2026.All rights reserved.
# sweval is licensed under MIT LICENSE.
# See LICENSE file for more details.

# -*- coding: utf-8 -*-
"""`sweval task activate`：会话激活（流程 B'，设计 §5.3）。

容器路线五步（旧流程 B 的 testbed 导出 / conda 环境提取 / bundle
sha256 校验全退役——环境随镜像整体交付）：
1. 数据集解析 + 数据仓交付池 `<iid>.tar` 在场确认（目录即清单，§3.2；
   index 缺条目则激活时自动补注册 registered——交付机空 index 起步可激
   活；match_ids 纪律：0/多命中报错列候选，绝不静默取第一个）；
2. 预检：docker 可用（#1/#2）、磁盘余量 ≥ 待 load tar×1.15 + 300MB/任务；
3. `docker load`（幂等：本地镜像 inspect {{.Id}} == index 指纹则跳过；
   load 后断言镜像 tag == 数据集期望 image 名，换包即拒绝）；
4. 实测 image_id 更新 index 快照，原子写 work/<sid>/ 三件套
   （tasks.json 瘦身字段 / eval.jsonl 数据集白名单 / prompts/）；
5. index → active + active_session。

中止清理（_Abort / TasksetError / Ctrl-C）保留骨架但语义收窄：半成品
会话目录清删；已 load 镜像**保留**（不再 rmi 回滚），孤儿交 doctor #14
兜底——index 未写 active，不留半激活状态。

旧 `--skip-verify` 退役（sha256/testbed 介质已不存在），旧 CLI 接线
传入时静默忽略（c10 更新注册点前保持兼容）。
"""
import argparse
import datetime
import json
import math
import secrets
import shutil
import sys
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from ... import __version__
from ...core import atomic, exitcode, paths
from ...core.checks import LEVEL_FAIL
from ...env import checks as env_checks
from .. import dataset, imgctl, store
from ..schema import TasksetError

_LOAD_FACTOR = 1.15                        # docker load 层解压展开系数
_PER_TASK_HEADROOM_BYTES = 300 * (1 << 20)  # 每任务工作余量（设计 §5.3）
_PRECHECK_IDS = (1, 2, 4)                  # docker CLI / daemon / 磁盘


class _Abort(Exception):
    """激活中止（携带退出码）。"""

    def __init__(self, rc: int, message: str) -> None:
        Exception.__init__(self, message)
        self.rc = rc
        self.message = message


def _new_session_id() -> str:
    """<UTC:%Y%m%dT%H%M%S>-<6位小写十六进制>（沿旧版式）。"""
    stamp = datetime.datetime.utcnow().strftime("%Y%m%dT%H%M%S")
    return "%s-%s" % (stamp, secrets.token_hex(3))


def build_arg_parser() -> argparse.ArgumentParser:
    """activate 参数定义（cli.py p_activate 经 argparse parents 复用）。"""
    p = argparse.ArgumentParser(add_help=False)
    p.add_argument("ids", nargs="*", metavar="ID",
                   help="任务 instance_id 或 repo 前缀（可多个；0/多命中"
                        "报错列候选）")
    p.add_argument("--only", nargs="+", metavar="ID",
                   help="同位置参数（写全 instance_id 列表）")
    p.add_argument("--all", action="store_true",
                   help="激活交付池内全部任务（目录即清单，不看 enabled）")
    p.add_argument("--session", metavar="SID",
                   help="显式会话号（默认自动生成；目录已存在则报错）")
    p.add_argument("--from", dest="from_dir", metavar="DIR",
                   help="镜像交付池目录（默认数据仓 "
                        "~/.local/share/sweval/task-img/）")
    p.add_argument("--dataset", metavar="PATH",
                   help="数据集 jsonl 路径（默认包内置 "
                        "data/SWE-bench_Lite_test.jsonl）")
    p.add_argument("--json", action="store_true",
                   help="以 JSON 输出 session_id / work / tasks")
    return p


def run(args: Any, logger: Any) -> int:
    ids = list(getattr(args, "ids", None) or []) \
        + list(getattr(args, "only", None) or [])
    all_tasks = bool(getattr(args, "all", False))
    want_sid = getattr(args, "session", None)
    as_json = bool(getattr(args, "json", False))

    if ids and all_tasks:
        sys.stderr.write("参数错误：ID 与 --all 互斥\n")
        return exitcode.EXIT_ARGS

    # ---- 步骤 1：数据集解析 + 交付池 + 目标选择 ----
    try:
        records = dataset.load_dataset(
            dataset.resolve_dataset(getattr(args, "dataset", None)))
    except TasksetError as exc:
        sys.stderr.write("参数错误：%s\n" % exc)
        return exitcode.EXIT_ARGS
    records_by_iid = {rec["instance_id"]: rec for rec in records}

    pool_dir = _resolve_pool(args)
    if pool_dir is None:
        sys.stderr.write("参数错误：--from 目录不存在：%s\n"
                         % getattr(args, "from_dir", None))
        return exitcode.EXIT_ARGS

    try:
        index = store.load_index()
        targets = _select_targets(index, store.pool_ids(pool_dir), ids,
                                  all_tasks)
    except TasksetError as exc:
        sys.stderr.write("参数错误：%s\n" % exc)
        return exitcode.EXIT_ARGS
    if not targets:
        if not store.pool_ids(pool_dir):
            sys.stderr.write(
                "没有可激活的任务：交付池为空（%s 无 tar；task add 下载，"
                "或将镜像 tar 手动 mv 至该目录）\n" % pool_dir)
        else:
            sys.stderr.write("没有可激活的任务：给 ID / --all，或 task "
                             "enable 后重试\n")
        return exitcode.EXIT_ARGS

    # 在场确认（不猜：缺什么列什么）
    stale = [iid for iid in targets if iid not in records_by_iid]
    if stale:
        sys.stderr.write("以下任务不在数据集中（index 陈旧）：%s\n"
                         % "、".join(stale))
        return exitcode.EXIT_FAIL
    missing = [iid for iid in targets
               if not store.image_tar_path(pool_dir, iid).is_file()]
    if missing:
        sys.stderr.write("以下任务池内无 tar（介质不在场）：%s\n"
                         % "、".join(missing))
        return exitcode.EXIT_FAIL

    active, pending = _classify(index, targets)
    if active and pending:
        sys.stderr.write(
            "任务 %s 已属于会话 %s，其余任务未激活；请先 task release 再"
            "整体激活\n"
            % ("、".join(active),
               "、".join(sorted({index["tasks"][i]["active_session"]
                                 for i in active}))))
        return exitcode.EXIT_FAIL
    if active and not pending:
        # 幂等复用：全部已 active 且同一会话 → 不重复 load
        sids = {index["tasks"][i]["active_session"] for i in active}
        if len(sids) != 1:
            sys.stderr.write("任务分属多个会话（%s），状态混乱，请逐个 "
                             "release\n"
                             % "、".join(sorted(str(s) for s in sids)))
            return exitcode.EXIT_FAIL
        sid = str(sids.pop())
        if want_sid is not None and want_sid != sid:
            sys.stderr.write("--session %s 与在役会话 %s 不符\n"
                             % (want_sid, sid))
            return exitcode.EXIT_ARGS
        sys.stderr.write("会话 %s 已处于激活状态，复用（不重复 load）\n" % sid)
        _print_result(sid, paths.work_dir(sid), active, True, as_json)
        store.log_audit(logger, "activate", sid, "reused n=%d" % len(active))
        return exitcode.EXIT_OK

    # ---- 步骤 2：预检 ----
    err = _precheck(pending, index, pool_dir, records_by_iid, logger)
    if err is not None:
        sys.stderr.write("%s\n" % err)
        store.log_audit(logger, "activate", "tasks", "precheck_failed")
        return exitcode.EXIT_FAIL

    # ---- 步骤 3~5：建会话 → 逐任务 → 三件套 → active ----
    sid = want_sid if want_sid is not None else _new_session_id()
    session_dir = paths.work_dir(sid)
    if session_dir.exists():
        sys.stderr.write("会话目录已存在：%s（换 --session 或复用在役会话）\n"
                         % session_dir)
        return exitcode.EXIT_ARGS
    paths.ensure(session_dir)

    items = []  # type: List[Dict[str, Any]]
    try:
        for iid in pending:
            items.append(_activate_one(iid, records_by_iid[iid], index,
                                       pool_dir, logger))
        _write_session_files(session_dir, sid, index, items, records_by_iid)
        for item in items:
            store.to_active(index, item["iid"], sid)
        store.save_index(index)
    except _Abort as exc:
        _report_abort(session_dir, logger, exc.message, "rc=%d" % exc.rc)
        store.log_audit(logger, "activate", sid, "aborted rc=%d" % exc.rc)
        return exc.rc
    except TasksetError as exc:
        _report_abort(session_dir, logger, str(exc), "rc=1")
        store.log_audit(logger, "activate", sid, "aborted rc=1")
        return exitcode.EXIT_FAIL
    except KeyboardInterrupt:
        _report_abort(session_dir, logger, None, "interrupted")
        store.log_audit(logger, "activate", sid, "interrupted")
        raise SystemExit(130)

    _print_result(sid, session_dir, [i["iid"] for i in items], False, as_json)
    store.log_audit(logger, "activate", sid, "n=%d" % len(items))
    return exitcode.EXIT_OK


def _resolve_pool(args: Any) -> Optional[Path]:
    """交付池目录：--from 显式覆盖 > 固定数据仓。--from 目录不存在返回
    None（调用方报错）；数据仓池目录不在场不算错——空池由目标选择段
    给出「交付池为空」的明确指引。"""
    explicit = getattr(args, "from_dir", None)
    if explicit:
        given = Path(explicit)
        return given if given.is_dir() else None
    return store.image_pool_dir()


def _select_targets(index: Dict[str, Any], pool: List[str], ids: List[str],
                    all_tasks: bool) -> List[str]:
    """显式 ID（池 ∪ index 为已知集）> --all（池全量，目录即清单）>
    默认（enabled 且 registered/active——含 active 以支持裸命令幂等复用）。"""
    if ids:
        known = sorted(set(pool) | set(index["tasks"]))
        return store.match_ids(known, ids)
    if all_tasks:
        return list(pool)
    return sorted(iid for iid, e in index["tasks"].items()
                  if e["state"] in ("registered", "active") and e.get("enabled"))


def _classify(index: Dict[str, Any],
              targets: List[str]) -> Tuple[List[str], List[str]]:
    """分拣：已 active / 待激活（registered 或 index 缺条目——后者激活时
    自动补注册，§4「未注册而 tar 在场」）。"""
    active, pending = [], []
    for iid in targets:
        entry = index["tasks"].get(iid)
        if entry is not None and entry["state"] == "active":
            active.append(iid)
        else:
            pending.append(iid)
    return active, pending


def _precheck(pending: List[str], index: Dict[str, Any], pool_dir: Path,
              records_by_iid: Dict[str, Dict[str, Any]],
              logger: Any) -> Optional[str]:
    """步骤 2：docker 可用（#1/#2）+ 磁盘余量（#4）。通过返回 None。

    磁盘阈值 = 待 load tar 总量×1.15 + 300MB/任务；幂等可跳过的任务
    （本地镜像 Id == index 指纹）不计入 load 量。
    """
    load_bytes = 0
    for iid in pending:
        entry = index["tasks"].get(iid)
        expected = entry.get("image_id") if entry is not None else None
        image = records_by_iid[iid]["image"]
        if expected is None or imgctl.image_id(image, logger) != expected:
            load_bytes += store.image_tar_path(pool_dir, iid).stat().st_size
    need = load_bytes * _LOAD_FACTOR + len(pending) * _PER_TASK_HEADROOM_BYTES
    need_gib = int(math.ceil(need / (1 << 30)))
    results = env_checks.run_checks(min_disk_gib=need_gib, logger=logger,
                                    only=_PRECHECK_IDS)
    fails = [r for r in results if r.level == LEVEL_FAIL]
    if not fails:
        return None
    lines = ["[FAIL] #%d %s —— %s" % (r.id, r.name, r.detail) for r in fails]
    lines.append("预检未通过（磁盘阈值 %d GiB = 待load tar×%.2f + %d 任务"
                 "余量），激活中止" % (need_gib, _LOAD_FACTOR, len(pending)))
    return "\n".join(lines)


def _activate_one(iid: str, rec: Dict[str, Any], index: Dict[str, Any],
                  pool_dir: Path, logger: Any) -> Dict[str, Any]:
    """步骤 3~4 单任务：幂等跳过 / load + 换包拒绝 + 实测指纹 + 注册。

    数据集是 image 名唯一来源；index image_id 是本机实测快照——本地镜像
    Id 与快照一致则跳过 load（幂等），否则从池 tar 重新 load 并以实测 Id
    回填快照；tag 断言兜底身份（tar 内容 ≠ 数据集期望即换包拒绝）。
    """
    image = rec["image"]
    entry = index["tasks"].get(iid)
    if entry is not None and entry.get("image") != image:
        raise _Abort(exitcode.EXIT_FAIL,
                     "任务 %s 的 index 镜像名 %r 与数据集期望 %r 不符"
                     "（数据集或 index 陈旧）"
                     % (iid, entry.get("image"), image))
    tar_path = store.image_tar_path(pool_dir, iid)
    expected_id = entry.get("image_id") if entry is not None else None
    actual_id = imgctl.image_id(image, logger)
    if expected_id is not None and actual_id == expected_id:
        print("镜像已在本地且指纹一致，跳过 load：%s" % image)
    else:
        print("加载镜像 %s（docker load，分钟级 IO）..." % image)
        if not imgctl.load_from_tar(tar_path, logger):
            raise _Abort(exitcode.EXIT_FAIL,
                         "docker load 失败：%s" % tar_path)
        actual_id = imgctl.image_id(image, logger)
        if actual_id is None:
            raise _Abort(exitcode.EXIT_FAIL,
                         "换包拒绝：%s load 后未见期望镜像 %s（tar 内容与"
                         "数据集不符）" % (tar_path, image))
        if entry is None:
            store.register(index, iid, image, actual_id)
        elif actual_id != expected_id:
            store.update_image_id(index, iid, actual_id)
    print("就绪 %s image_id=%s…" % (iid, (actual_id or "?")[:12]))
    return {"iid": iid, "image": image, "image_id": actual_id}


def _write_session_files(session_dir: Path, sid: str, index: Dict[str, Any],
                         items: List[Dict[str, Any]],
                         records_by_iid: Dict[str, Dict[str, Any]]) -> None:
    """步骤 4：tasks.json + eval.jsonl + prompts/<iid>.txt（原子写）。

    tasks.json 字段瘦身（§3.4）：instance_id / image / image_id / prompt
    ——workdir / env / image_loaded 消亡（容器路线无宿主环境概念）；
    eval.jsonl 为数据集 EVAL_FIELDS 白名单（防泄漏：gold patch 禁入）；
    prompts 内容 = 数据集 problem_statement。
    """
    prompts_dir = session_dir / "prompts"
    tasks_meta = []
    for item in items:
        iid = item["iid"]
        prompt_rel = "prompts/%s.txt" % iid
        atomic.write_text(prompts_dir / ("%s.txt" % iid),
                          records_by_iid[iid]["problem_statement"])
        tasks_meta.append({
            "instance_id": iid,
            "image": item["image"],
            "image_id": item["image_id"],
            "prompt": prompt_rel,
        })
    started_at = datetime.datetime.utcnow().strftime("%Y-%m-%dT%H:%M:%SZ")
    atomic.write_json(session_dir / "tasks.json", {
        "session_id": sid,
        "started_at": started_at,
        "sweval_version": __version__,
        "taskset_hash": store.taskset_hash(index),
        "tasks": tasks_meta,
    })
    lines = [json.dumps({f: records_by_iid[item["iid"]].get(f)
                         for f in dataset.EVAL_FIELDS},
                        ensure_ascii=False)
             for item in items]
    atomic.write_text(session_dir / "eval.jsonl", "\n".join(lines) + "\n")


def _report_abort(session_dir: Path, logger: Any, message: Optional[str],
                  tag: str) -> None:
    """中止统一汇报：清删半成品会话目录（镜像保留，doctor 孤儿兜底）。"""
    try:
        shutil.rmtree(str(session_dir))
        cleanup_err = None
    except OSError as e:
        cleanup_err = "删除 %s 失败：%s" % (session_dir, e)
        if logger is not None:
            logger.warning("清删会话目录失败：%s", e)
    if message is not None:
        sys.stderr.write("ERROR: %s\n" % message)
    if cleanup_err is not None:
        sys.stderr.write("中止清理未完成：%s\n" % cleanup_err)
    if message is not None:
        sys.stderr.write("已中止激活并清删会话目录（已 load 镜像保留，"
                         "doctor 兜底）\n")
    else:
        sys.stderr.write("收到 Ctrl-C，已回收本会话\n")


def _print_result(sid: str, session_dir: Path, iids: List[str],
                  reused: bool, as_json: bool) -> None:
    if as_json:
        print(json.dumps({"session_id": sid, "work": str(session_dir),
                          "tasks": iids, "reused": reused},
                         ensure_ascii=False, indent=2))
    else:
        print("session_id=%s" % sid)
        print("work=%s" % session_dir)
        print("tasks=%d：%s" % (len(iids), "、".join(iids)))
