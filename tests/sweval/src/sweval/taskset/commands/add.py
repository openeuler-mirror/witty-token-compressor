# Copyright (c) KylinSoft Co., Ltd. 2026.All rights reserved.
# sweval is licensed under MIT LICENSE.
# See LICENSE file for more details.

# -*- coding: utf-8 -*-
"""`sweval task add`：从官方数据集选任务入交付池（流程 A'，设计 §5.2）。

外网机执行，逐任务：
1. 数据集解析元数据（image 名 jsonl 自带；选择器 ID/--repo/--search，
   无参且 TTY 时分级 picker，非 TTY 报错）；
2. `docker pull`（进度 stdout 直通；失败按 stderr 网络分类——疑似不可达
   记 rc=5 迹象、单任务失败不弃整批；本地已有镜像默认跳过 pull）；
3. `docker save` → 数据仓交付池 `<iid>.tar`（tmp + os.replace 原子落盘；
   池路径固定，用户手动导入镜像 tar 时 mv 到同一目录即等价）；
4. `docker image inspect {{.Id}}` 实测指纹；
5. `store.register`（registered + image/image_id 快照，整批结束统一原子写）；
6. 默认 `rmi` 回收本次新拉镜像（`--keep-image` 保留；非本次拉的不动——
   可能是 activate 载入的在役镜像）。

旧 packtool 千行打包线退役：无 manifest / 介质 index / testbed 导出 /
sha256——池内 tar 在场性即交付凭证（目录即清单，D5）。
"""
import argparse
import logging
import sys
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from ...core import exitcode
from .. import dataset, imgctl, store
from ..imgctl import ImageError, NetError
from ..interactive import is_interactive, pick_tasks
from ..schema import TasksetError

_GIB = 1073741824.0


def build_arg_parser() -> argparse.ArgumentParser:
    """add 参数定义（cli.py p_add 经 argparse parents 复用）。"""
    p = argparse.ArgumentParser(add_help=False)
    p.add_argument("ids", nargs="*", metavar="ID",
                   help="任务 instance_id 或前缀（可多个；0/多命中报错）")
    p.add_argument("--repo", metavar="R",
                   help="按仓库过滤（全名 org/name 或末段名，如 django）")
    p.add_argument("--search", metavar="W",
                   help="instance_id / problem_statement 子串过滤")
    p.add_argument("--out", metavar="DIR",
                   help="镜像交付池目录（默认数据仓 "
                        "~/.local/share/sweval/task-img/）")
    p.add_argument("--dataset", metavar="PATH",
                   help="数据集 jsonl 路径（默认包内置 "
                        "data/SWE-bench_Lite_test.jsonl）")
    p.add_argument("--dry-run", action="store_true",
                   help="只打印将入库的任务与去向，不执行 docker 不写 index")
    p.add_argument("--force", action="store_true",
                   help="池内同名 tar 已存在时重下重存（默认跳过）")
    p.add_argument("--keep-image", dest="keep_image", action="store_true",
                   help="入库后保留本地镜像（连加多任务省重复 pull）")
    p.add_argument("--skip-pull", dest="skip_pull", action="store_true",
                   help="绝不联网：本地无该镜像时直接报错")
    p.add_argument("--pull", action="store_true",
                   help="强制重新 pull（即使本地已有镜像）")
    return p


def run(args: argparse.Namespace, logger: Any) -> int:
    try:
        rc, obj = _run_impl(args, logger)
    except KeyboardInterrupt:
        sys.stderr.write("已中断（本次新拉镜像与半成品 tar 已清理）\n")
        rc, obj = exitcode.EXIT_FAIL, _obj_of(args)
    except TasksetError as exc:
        sys.stderr.write("add 失败：%s\n" % exc)
        rc, obj = exitcode.EXIT_FAIL, _obj_of(args)
    store.log_audit(logger, "add", obj, "rc=%d" % rc)
    return rc


def _run_impl(args: argparse.Namespace,
              logger: Optional[logging.Logger]) -> Tuple[int, str]:
    # 参数与数据集阶段（选择器 0/多命中、交集为空、数据集缺失 → ARGS）
    try:
        dataset_path = dataset.resolve_dataset(
            getattr(args, "dataset", None))
        records = dataset.load_dataset(dataset_path)
    except TasksetError as exc:
        sys.stderr.write("参数错误：%s\n" % exc)
        return exitcode.EXIT_ARGS, _obj_of(args)

    pool_dir = _resolve_pool(args)
    in_pool = store.pool_ids(pool_dir)

    try:
        chosen = _select(records, args, in_pool)
    except TasksetError as exc:
        sys.stderr.write("参数错误：%s\n" % exc)
        return exitcode.EXIT_ARGS, _obj_of(args)
    if not chosen:
        sys.stdout.write("未选择任何任务，结束。\n")
        return exitcode.EXIT_OK, "<interactive-cancel>"

    skip_ids = set() if args.force \
        else {r["instance_id"] for r in chosen} & set(in_pool)
    todo = [r for r in chosen if r["instance_id"] not in skip_ids]

    if args.dry_run:
        sys.stdout.write(
            "dry-run：将入库 %d 个任务（跳过已入库 %d 个），池目录 %s%s：\n"
            % (len(todo), len(skip_ids), pool_dir,
               "，--force 重下" if skip_ids else ""))
        for rec in todo:
            sys.stdout.write("  %-40s %s\n"
                             % (rec["instance_id"], rec["image"]))
        sys.stdout.write(
            "  每任务：pull → save 原子落 <iid>.tar → inspect 实测 image_id"
            " → index 注册 registered → rmi\n"
            "dry-run 结束：未执行 docker，未写 index。\n")
        return exitcode.EXIT_OK, _obj_of(args)

    # 主流程：index 一次读入，整批结束统一原子写（注册成功即随批落账）
    index = store.load_index()
    failed = []  # type: List[Tuple[str, str]]
    net_failed = False
    for rec in todo:
        iid = rec["instance_id"]
        sys.stdout.write("入库 %s：%s\n" % (iid, rec["image"]))
        try:
            tar_path, image_id = _add_one(rec, pool_dir, args, index, logger)
            sys.stdout.write(
                "  完成 %s（%.2f GiB）image_id=%s…\n"
                % (tar_path.name, tar_path.stat().st_size / _GIB,
                   image_id[:12]))
        except NetError as exc:
            sys.stderr.write("  失败 %s：%s\n" % (iid, exc))
            failed.append((iid, "网络：" + str(exc)))
            net_failed = True
        except (ImageError, TasksetError) as exc:
            sys.stderr.write("  失败 %s：%s\n" % (iid, exc))
            failed.append((iid, str(exc)))
    store.save_index(index)

    sys.stdout.write("汇总：成功 %d / 跳过 %d / 失败 %d；池目录 %s\n"
                     % (len(todo) - len(failed), len(skip_ids), len(failed),
                        pool_dir))
    if skip_ids:
        sys.stdout.write("跳过（池内已有 tar，--force 重下）：%s\n"
                         % "、".join(sorted(skip_ids)))
    if failed:
        sys.stdout.write("失败清单：\n")
        for iid, msg in failed:
            sys.stdout.write("  %s：%s\n" % (iid, msg.splitlines()[0]))
        rc = exitcode.EXIT_NETWORK if net_failed else exitcode.EXIT_FAIL
        return rc, _obj_of(args)
    return exitcode.EXIT_OK, _obj_of(args)


def _resolve_pool(args: argparse.Namespace) -> Path:
    """交付池目录：--out 显式覆盖 > 固定数据仓 image_pool_dir()。"""
    explicit = getattr(args, "out", None)
    if explicit:
        return Path(explicit)
    return store.image_pool_dir()


def _select(records: List[Dict[str, Any]], args: argparse.Namespace,
            in_pool: List[str]) -> List[Dict[str, Any]]:
    """A0 参数化选择：ID... ∩ --repo ∩ --search；三者皆无 → TTY 交互 /
    非 TTY 报错。用户取消返回 []（非错误）。"""
    if args.ids or args.repo or args.search:
        chosen = dataset.match_records(records, list(args.ids)) if args.ids \
            else list(records)
        if args.repo:
            keep = {r["instance_id"] for r in
                    dataset.filter_repo(records, args.repo)}
            chosen = [r for r in chosen if r["instance_id"] in keep]
            if not chosen:
                raise TasksetError("--repo %r 与其他条件无交集" % args.repo)
        if args.search:
            keep = {r["instance_id"] for r in
                    dataset.filter_search(records, args.search)}
            chosen = [r for r in chosen if r["instance_id"] in keep]
            if not chosen:
                raise TasksetError("--search %r 与其他条件无交集" % args.search)
        return chosen
    if is_interactive():
        picked = pick_tasks(records, in_pool)
        return picked if picked is not None else []
    raise TasksetError("未指定任务：给 ID / --repo / --search，或在终端交互"
                       "选择（非 TTY 环境不支持交互）")


def _add_one(rec: Dict[str, Any], pool_dir: Path, args: argparse.Namespace,
             index: Dict[str, Any],
             logger: Optional[logging.Logger]) -> Tuple[Path, str]:
    """单任务入库：pull → save 原子 → 实测指纹 → register。

    失败/中断不留半成品（tar 由 save_image 原子性保证；本次新拉镜像在
    finally 回收）；注册失败（active 拒绝）同样回收后向上抛。
    """
    iid = rec["instance_id"]
    image = rec["image"]
    tar_path = store.image_tar_path(pool_dir, iid)
    existed = imgctl.image_exists(image, logger)
    pulled_here = False
    try:
        if args.skip_pull and not existed:
            raise ImageError("本地无镜像且 --skip-pull（绝不联网）：%s" % image)
        elif existed and not args.pull:
            sys.stdout.write("  镜像已在本地，跳过 pull\n")
        else:
            imgctl.pull(image, logger)   # NetError / ImageError 向上抛
            pulled_here = not existed
        if not imgctl.save_image(image, tar_path, logger):
            raise ImageError("docker save 失败：%s → %s" % (image, tar_path))
        image_id = imgctl.image_id(image, logger)
        if image_id is None:
            raise ImageError("save 后 inspect 不到镜像：%s" % image)
        store.register(index, iid, image, image_id)
        return tar_path, image_id
    finally:
        if pulled_here and not args.keep_image:
            # 只回收本次拉下的镜像；rmi 失败不遮业务结果（孤儿交 doctor）
            if not imgctl.rmi(image, logger) and logger is not None:
                logger.warning("入库后 rmi 失败（留孤儿镜像，doctor 兜底）：%s",
                               image)


def _obj_of(args: argparse.Namespace) -> str:
    """审计对象摘要（选择器表述）。"""
    ids = list(getattr(args, "ids", []) or [])
    if ids:
        return " ".join(ids)
    if getattr(args, "repo", None):
        return "--repo %s" % args.repo
    if getattr(args, "search", None):
        return "--search %s" % args.search
    return "<interactive>"
