# Copyright (c) KylinSoft Co., Ltd. 2026.All rights reserved.
# sweval is licensed under MIT LICENSE.
# See LICENSE file for more details.

# -*- coding: utf-8 -*-
"""`sweval task remove`：删除任务并回收磁盘（任务集管理设计 §5.4 流程 D）。

交互（Step 4）：无参数且 TTY 时进入删除勾选界面
（`interactive.select_task_removal`，初始全不勾；active 任务无 --force 时
不可勾）；显式 ID 走同一路径。删除前展示释放量预览（镜像 unique size +
`--purge` 时的池 tar），再 y/n 二次确认（用户决策：列清单 + y/n，
替代逐字输入 instance_id）；`-y` 跳过；非 TTY 无 `-y` 报错 rc=2（防管道
误读）。

执行（--force 时对 active 任务先内联流程 C'，按任务外科手术式——删容器
→ 引用计数 → rmi → to_registered，不动同会话其他任务）：
rmi（镜像在本地才做；被其他 active 会话引用则跳过）→ `--purge` 连带
删池 tar（交付机回收空间；无 --purge 时池 tar 常驻，D3）→ 全部步骤
成功才从 index 删条目；index 只在循环结束后原子写一次。部分失败不
回滚已删项，失败任务条目保留（dirty，交 `doctor --fix` / 重试 remove
收尾）。

清理只按 index 记录的精确镜像名 rmi，禁任何 prune（§7.6）；
`docker system df -v` 仅只读查询 unique size；数据集与池内其他文件
（非本任务 tar）一律不动。
"""

import shutil
import sys
from typing import Any, Dict, List, Optional, Tuple

from ...core import exitcode, paths, subproc
from .. import imgctl, interactive, store
from ..schema import TasksetError

_DF_TIMEOUT_S = 60
_DOCKER_SIZE_SUFFIXES = (      # docker system df 十进制单位（kB=10^3，MB=10^6…）
    ("TB", 10 ** 12), ("GB", 10 ** 9), ("MB", 10 ** 6),
    ("kB", 10 ** 3), ("KB", 10 ** 3), ("B", 1))


def _fmt_bytes(n):
    # type: (int) -> str
    if n <= 0:
        return "-"
    if n >= (1 << 30):
        return "%.2fG" % (n / (1 << 30))
    if n >= (1 << 20):
        return "%.1fM" % (n / (1 << 20))
    return "%dB" % n


def _parse_docker_size(tok):
    # type: (str) -> Optional[int]
    for suffix, mult in _DOCKER_SIZE_SUFFIXES:
        if tok.endswith(suffix):
            try:
                return int(float(tok[:-len(suffix)]) * mult)
            except ValueError:
                return None
    return None


def _docker_unique_sizes(logger):
    # type: (Any) -> Optional[Dict[str, int]]
    """`docker system df -v` 一次调用 → {repo:tag: unique size 字节}。

    只读查询（§7.6 只禁 prune 类删除）。docker 不可用返回 None（调用方
    WARN 并按 0 估算）。行解析从行尾倒数：CONTAINERS=t[-1]（纯整数）、
    UNIQUE SIZE=t[-2]、SHARED SIZE=t[-3]、SIZE=t[-4]，CREATED 列（如
    “2 months ago”）占多个 token 不影响倒数解析。
    """
    res = subproc.run(["docker", "system", "df", "-v"],
                      timeout=_DF_TIMEOUT_S, logger=logger)
    if res.rc != 0 or res.timed_out:
        return None
    sizes = {}    # type: Dict[str, int]
    in_images = False
    for line in res.stdout.splitlines():
        stripped = line.strip()
        if stripped.startswith("Images space usage"):
            in_images = True
            continue
        if stripped.startswith("Containers space usage") \
                or stripped.startswith("Local Volumes space usage") \
                or stripped.startswith("Build cache usage"):
            in_images = False
            continue
        if not in_images or not stripped or stripped.startswith("REPOSITORY"):
            continue
        tokens = line.split()
        if len(tokens) < 8 or not tokens[-1].isdigit():
            continue
        unique = _parse_docker_size(tokens[-2])
        shared = _parse_docker_size(tokens[-3])
        size = _parse_docker_size(tokens[-4])
        if unique is None or shared is None or size is None:
            continue
        key = "%s:%s" % (tokens[0], tokens[1])
        if key not in sizes or unique > sizes[key]:
            sizes[key] = unique     # 同 repo 多 tag 行取最大（保守估算）
    return sizes


def _tar_size(pool_dir, iid):
    # type: (Any, str) -> int
    """池 tar 字节数；tar 不在场计 0（--purge 预览/释放共用）。"""
    tar = store.image_tar_path(pool_dir, iid)
    try:
        return tar.stat().st_size
    except OSError:
        return 0


def _preview_rows(index, targets, pool_dir, sizes, purge):
    # type: (Dict[str, Any], List[str], Any, Dict[str, int], bool) -> List[Tuple[str, int, int, int]]
    """预览行 (iid, tar, image, 小计)；tar 仅 --purge 计入释放。"""
    rows = []    # type: List[Tuple[str, int, int, int]]
    for iid in targets:
        entry = index["tasks"].get(iid)
        if entry is None:
            continue
        tar_sz = _tar_size(pool_dir, iid) if purge else 0
        image_sz = sizes.get(str(entry.get("image") or ""), 0)
        rows.append((iid, tar_sz, image_sz, tar_sz + image_sz))
    return rows


def _confirm(targets_count):
    # type: (int) -> bool
    """y/n 确认（用户决策）。仅 y/Y/yes 确认；回车/n/其他输入取消。"""
    if not sys.stdin.isatty():
        sys.stderr.write("stdin 非终端，无法二次确认；"
                         "确要删除请加 -y\n")
        return False
    try:
        answer = input("确认删除以上 %d 个任务？[y/N] " % targets_count)
    except EOFError:
        answer = ""
    return answer.strip().lower() in ("y", "yes")


def run(args, logger):
    # type: (Any, Any) -> int
    ids = list(getattr(args, "ids", []) or [])
    assume_yes = bool(getattr(args, "yes", False))
    force = bool(getattr(args, "force", False))
    purge = bool(getattr(args, "purge", False))    # 连带删池 tar（交付机回收）

    index = store.load_index()

    # ---- 选任务：无参数且 TTY → 勾选界面；非 TTY → rc=2（不设 --all 批量入口）
    if not ids:
        if not index["tasks"]:
            print("任务集为空，无任务可删除")
            store.log_audit(logger, "remove", "tasks", "empty")
            return exitcode.EXIT_OK
        if not interactive.is_interactive():
            sys.stderr.write("无参数删除需要终端交互（勾选界面）；"
                             "请给出任务 ID（支持 repo 前缀）\n")
            return exitcode.EXIT_ARGS
        entries = [{"id": iid, "state": str(e.get("state", "?"))}
                   for iid, e in sorted(index["tasks"].items())]
        picked = interactive.select_task_removal(entries, allow_active=force)
        if picked is None:
            print("已取消")
            store.log_audit(logger, "remove", "interactive", "cancelled")
            return exitcode.EXIT_OK
        if not picked:
            print("未勾选任何任务")
            return exitcode.EXIT_OK
        targets = picked
    else:
        targets = store.match_ids(sorted(index["tasks"]), ids)

    # ---- D.1 active 预检（无 --force 拒绝）
    if not force:
        actives = [iid for iid in targets
                   if index["tasks"][iid].get("state") == "active"]
        if actives:
            sys.stderr.write("以下任务处于 active，需先 sweval task release"
                             "（或 remove --force）：\n  %s\n"
                             % "\n  ".join(actives))
            store.log_audit(logger, "remove", "、".join(actives),
                            "rejected-active")
            return exitcode.EXIT_FAIL

    # ---- D.2 释放量预览（tar 列仅 --purge；池为数据仓固定路径）
    pool_dir = store.image_pool_dir()
    sizes = _docker_unique_sizes(logger)
    if sizes is None:
        print("WARN：docker system df -v 不可用，镜像占用按 0 估算")
        sizes = {}
    rows = _preview_rows(index, targets, pool_dir, sizes, purge)
    total = sum(r[3] for r in rows)
    print("将删除 %d 个任务，预计释放 %s%s："
          % (len(rows), _fmt_bytes(total),
             "（--purge 含池 tar）" if purge else "（池 tar 常驻不动）"))
    for iid, tar_sz, img_sz, _sub in rows:
        print("  %s：%s、镜像 %s"
              % (iid, _fmt_bytes(tar_sz) if purge else "tar 保留",
                 _fmt_bytes(img_sz)))

    # ---- D.3 二次确认（-y 跳过；非 TTY 无 -y → rc=2 防管道误读）
    if not assume_yes:
        if not sys.stdin.isatty():
            sys.stderr.write("stdin 非终端，无法二次确认；"
                             "确要删除请加 -y\n")
            return exitcode.EXIT_ARGS
        if not _confirm(len(rows)):
            print("已取消")
            store.log_audit(logger, "remove", "、".join(targets), "cancelled")
            return exitcode.EXIT_OK

    # ---- D.4 执行（逐任务；全部结束后 index 只写一次）
    data_root = paths.data_root()
    try:
        before = shutil.disk_usage(str(data_root))    # type: Optional[Any]
    except OSError:
        before = None

    failures = []    # type: List[str]
    removed = []     # type: List[str]
    tar_sum = image_sum = 0

    for iid, _tar, _img, _sub in rows:
        entry = index["tasks"].get(iid)
        if entry is None:
            continue
        errs = []     # type: List[str]
        image = str(entry.get("image") or "")
        active_sid = entry.get("active_session")

        # rmi：存在才做；被其他 active 会话引用则跳过（引用计数共用 release）
        image_freed = 0
        if image:
            exclude = active_sid if entry.get("state") == "active" else None
            if image in store.referenced_images(index, exclude):
                print("跳过 rmi（镜像 %s 被其他 active 会话引用）：%s"
                      % (image, iid))
            elif imgctl.image_exists(image, logger=logger):
                if imgctl.remove_image_fully(image, logger=logger):
                    image_freed = sizes.get(image, 0)
                else:
                    errs.append("docker rmi %s 失败（任务保持现状，"
                                "可重试 remove 或先 release）" % image)
            else:
                print("镜像未在本地（跳过 rmi）：%s" % iid)

        # --force 内联流程 C'：active → registered（rmi 成功或被引用跳过才回写）
        if entry.get("state") == "active" and not errs:
            try:
                store.to_registered(index, iid, str(active_sid or ""))
            except TasksetError as exc:
                errs.append(str(exc))

        # --purge 删池 tar（数据集与池内其他文件不动）
        tar_freed = 0
        if purge:
            tar_path = store.image_tar_path(pool_dir, iid)
            if tar_path.is_file():
                try:
                    tar_freed = tar_path.stat().st_size
                    tar_path.unlink()
                    print("已删除池 tar：%s" % tar_path)
                except OSError as e:
                    tar_freed = 0
                    errs.append("删除池 tar %s 失败：%s" % (tar_path, e))

        if errs:
            failures.append("%s：%s" % (iid, "；".join(errs)))
            continue    # 条目保留（dirty），交 doctor --fix / 重试 remove
        store.remove_entry(index, iid)
        removed.append(iid)
        tar_sum += tar_freed
        image_sum += image_freed
        print("已删除：%s" % iid)

    if removed:
        store.save_index(index)

    # ---- D.5 实际释放量（df 前后差值 + 各项明细）
    delta = None    # type: Optional[int]
    if before is not None:
        try:
            after = shutil.disk_usage(str(data_root))
            delta = after.free - before.free
        except OSError:
            delta = None
    note = "" if delta is None else "；数据根可用空间差值 %s" % _fmt_bytes(delta)
    print("实际释放合计 %s（池 tar %s、镜像 %s%s）"
          % (_fmt_bytes(tar_sum + image_sum),
             _fmt_bytes(tar_sum), _fmt_bytes(image_sum), note))

    if failures:
        sys.stderr.write("删除失败清单（任务条目已保留，可重试 remove 或"
                         "doctor --fix 收尾）：\n  %s\n" % "\n  ".join(failures))
        store.log_audit(logger, "remove", "、".join(removed),
                        "partial n=%d fail=%d" % (len(removed), len(failures)))
        return exitcode.EXIT_FAIL

    store.log_audit(logger, "remove", "、".join(removed),
                    "n=%d freed=%dB%s" % (len(removed),
                                          tar_sum + image_sum,
                                          " purge" if purge else ""))
    return exitcode.EXIT_OK
