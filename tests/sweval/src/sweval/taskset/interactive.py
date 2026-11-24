# Copyright (c) KylinSoft Co., Ltd. 2026.All rights reserved.
# sweval is licensed under MIT LICENSE.
# See LICENSE file for more details.

# -*- coding: utf-8 -*-
"""任务交互选择（标准库 termios + ANSI 自研，零第三方依赖）。

挂三类命令：
- `task add`：分级任务选择 pick_tasks（L1 仓库列表 → L2 滚动任务列表 →
  d 详情浮层，自 packtool 迁入；数据源为随仓数据集 records）；
- `task enable` / `task disable`（开关编辑）与 `task remove`（删除勾选）：
  activate 面向编排层自动调用（设计书 §4），不进交互，无参数维持缺省集语义
  （enabled && state∈{registered, active}）。

两种界面共用同一勾选循环（`_checkbox_loop`），仅初始勾选、行尾提示与键位
说明不同：
- enable/disable：初始勾选 = 各任务当前 enabled（勾 = 回车后启用），空格
  切换目标，回车后由调用方只写有变化的任务；
- remove：初始全不勾（安全缺省），空格勾选要删除的任务；回车时 0 勾选仅
  提示不退出；active 任务在无 --force 时不可勾（行尾注明，按键给出提示）。

约定：
- 仅当 stdin 与 stdout 均为 TTY 时进入交互（stdout 重定向时 ANSI 重绘会
  污染重定向目标，故一并拒绝）；非 TTY 由调用方走原逻辑（报错退出码 2）。
- 键位：↑/↓ 移动、空格切换勾选、a 全选/清空切换（仅作用于可勾项）、
  回车生效、q 或 Ctrl+C 取消（raw 模式下 ISIG 已关，Ctrl+C 以 \x03 字节
  读入，同样走取消路径）。
- raw 模式下终端不做输出后处理（ONLCR 关）：行分隔必须显写 \r\n，否则
  换行不回车，画面呈阶梯状错位。
- termios 属性在 finally 中必还原：任何退出路径（确认/取消/异常）终端状态
  与进入前一致。
- 交互只产出目标勾选集合，调用方拿到后走与显式传 ID 相同的路径。
"""

import os
import select
import shutil
import sys
import termios
import tty
from typing import Any, Dict, List, Optional, Tuple

from ..core import paths
from .dataset import repos_of, testbed_dir_of

_KEYS_HELP = "↑↓移动  空格切换开关  a 全选/清空  回车生效  q 取消"
_REMOVE_KEYS_HELP = "↑↓移动  空格勾选  a 全选/清空  回车确认  q 取消"
_ESC_TIMEOUT = 0.05  # 秒；单独按 Esc 时避免阻塞等待转义序列余字节


def is_interactive():
    # type: () -> bool
    """stdin 与 stdout 均为 TTY 才允许进入交互。"""
    try:
        return sys.stdin.isatty() and sys.stdout.isatty()
    except (AttributeError, ValueError):
        return False


def select_task_enabled(entries):
    # type: (List[Dict[str, Any]]) -> Optional[Dict[str, bool]]
    """弹出任务开关编辑列表；返回目标 enabled 映射（勾 = 启用），取消返回 None。

    entries 元素：{"id": instance_id, "enabled": 当前开关, "state": 任务状态}。
    目标与全部当前值一致时由调用方判为无变化。
    """
    return _select(
        entries,
        header_fn=lambda total, checked:
            "勾选要启用的任务（共 %d 个，已勾 %d）：" % (total, checked),
        hint_fn=_hint, footer=_KEYS_HELP,
        initial={e["id"]: bool(e["enabled"]) for e in entries})


def select_task_removal(entries, allow_active=False):
    # type: (List[Dict[str, Any]], bool) -> Optional[List[str]]
    """弹出任务删除勾选列表；返回勾选的 instance_id 列表，取消返回 None。

    entries 元素：{"id": instance_id, "state": 任务状态}。初始全不勾（安全
    缺省）；回车时 0 勾选仅提示不退出；allow_active=False（无 --force）时
    active 任务不可勾（行尾注明）。
    """
    target = _select(
        entries,
        header_fn=lambda total, checked:
            "勾选要删除的任务（共 %d 个，已勾 %d）：" % (total, checked),
        hint_fn=lambda entry, want: _remove_hint(entry, allow_active),
        footer=_REMOVE_KEYS_HELP,
        initial={e["id"]: False for e in entries},
        space_gate=None if allow_active else _active_gate,
        block_empty=True)
    if target is None:
        return None
    return [e["id"] for e in entries if target[e["id"]]]


def _select(entries, header_fn, hint_fn, footer, initial,
            space_gate=None, block_empty=False):
    # type: (List[Dict[str, Any]], Any, Any, str, Dict[str, bool], Any, bool) -> Optional[Dict[str, bool]]
    """共用勾选交互（termios/raw）；返回目标勾选映射，取消返回 None。

    - header_fn(total, checked) → 标题行；
    - hint_fn(entry, want) → 行尾说明；
    - space_gate(entry) → None 表示可勾；str 表示不可勾并作为提示文案；
    - block_empty：回车时 0 勾选仅提示重绘，不退出。
    """
    if not entries:
        return None
    fd = sys.stdin.fileno()
    saved = termios.tcgetattr(fd)  # type: List[Any]
    try:
        tty.setraw(fd)
        return _checkbox_loop(fd, entries, header_fn, hint_fn, footer,
                              initial, space_gate, block_empty)
    finally:
        termios.tcsetattr(fd, termios.TCSANOW, saved)
        sys.stdout.write("\r\n")
        sys.stdout.flush()


def _checkbox_loop(fd, entries, header_fn, hint_fn, footer, initial,
                   space_gate, block_empty):
    # type: (int, List[Dict[str, Any]], Any, Any, str, Dict[str, bool], Any, bool) -> Optional[Dict[str, bool]]
    ids = [e["id"] for e in entries]
    total = len(ids)
    target = dict(initial)
    pos = 0
    notice = ""
    drawn = 0
    out = sys.stdout
    while True:
        lines = _render_lines(entries, pos, target, notice,
                              header_fn, hint_fn, footer)
        if drawn:
            # 光标停在尾行行首（\r 后），回到 header 行需上移 drawn-1 行；
            # 上移 drawn 行会多清掉画面上方一行，画面逐帧上爬
            out.write("\r\x1b[%dA\x1b[J" % (drawn - 1))
        out.write("\r")
        out.write("\r\n".join(lines))
        out.flush()
        drawn = len(lines)

        key = _read_key(fd)
        if key == "up":
            pos = (pos - 1) % total
            notice = ""
        elif key == "down":
            pos = (pos + 1) % total
            notice = ""
        elif key == "space":
            iid = ids[pos]
            gate = space_gate(entries[pos]) if space_gate is not None else None
            if gate is not None:
                notice = gate
            else:
                target[iid] = not target[iid]
                notice = ""
        elif key == "all":
            free = [e["id"] for e in entries
                    if space_gate is None or space_gate(e) is None]
            if free:
                if all(target[iid] for iid in free):
                    for iid in free:
                        target[iid] = False
                else:
                    for iid in free:
                        target[iid] = True
            notice = ""
        elif key == "enter":
            if block_empty and not any(target[iid] for iid in ids):
                notice = "未勾选任何任务（空格勾选后回车确认）"
            else:
                return target
        elif key in ("quit", "esc"):
            return None


def _render_lines(entries, pos, target, notice, header_fn, hint_fn, footer):
    # type: (List[Dict[str, Any]], int, Dict[str, bool], str, Any, Any, str) -> List[str]
    checked_n = sum(1 for e in entries if target[e["id"]])
    header = header_fn(len(entries), checked_n)
    width = max(28, max(len(e["id"]) for e in entries))
    rows = []
    for i, entry in enumerate(entries):
        iid = entry["id"]
        mark = "[x]" if target[iid] else "[ ]"
        cursor = ">" if i == pos else " "
        rows.append("%s %s %-*s %s" % (cursor, mark, width, iid,
                                       hint_fn(entry, target[iid])))
    return [header] + rows + [notice or footer]


def _hint(entry, want):
    # type: (Dict[str, Any], bool) -> str
    """行尾说明：状态 · 当前开关（目标与当前不同时附「 → 目标」）。"""
    state = str(entry.get("state", "?"))
    now = bool(entry["enabled"])
    cur = "enabled" if now else "disabled"
    if want == now:
        return "%s · %s" % (state, cur)
    return "%s · %s → %s" % (state, cur, "enabled" if want else "disabled")


def _remove_hint(entry, allow_active):
    # type: (Dict[str, Any], bool) -> str
    """删除界面行尾说明：状态；active 标注回收方式。"""
    state = str(entry.get("state", "?"))
    if state == "active":
        if allow_active:
            return "active · 将先 release 再删除"
        return "active · 需先 release 或 --force"
    return state


def _active_gate(entry):
    # type: (Dict[str, Any]) -> Optional[str]
    """无 --force 时 active 任务的空格闸门（返回不可勾提示文案）。"""
    if entry.get("state") == "active":
        return "active 任务需先 sweval task release（或 remove --force）"
    return None


def _read_key(fd):
    # type: (int) -> str
    """键位解析（两界面共用超集：勾选界面用其子集，未识别键返回 "" 空转）。"""
    ch = os.read(fd, 1)
    if ch == b"\x1b":
        ready, _, _ = select.select([fd], [], [], _ESC_TIMEOUT)
        if not ready:
            return "esc"
        seq = os.read(fd, 2)
        if seq == b"[A":
            return "up"
        if seq == b"[B":
            return "down"
        if seq == b"[C":
            return "right"
        if seq == b"[D":
            return "left"
        return "esc"
    if ch in (b"\r", b"\n"):
        return "enter"
    if ch == b" ":
        return "space"
    if ch in (b"a", b"A"):
        return "all"
    if ch in (b"d", b"D"):
        return "detail"
    if ch in (b"j", b"J"):
        return "down"
    if ch in (b"k", b"K"):
        return "up"
    if ch in (b"q", b"Q", b"\x03"):  # q / Ctrl+C（raw 下 ISIG 关，字节读入）
        return "quit"
    return ""


# ---------------------------------------------------------------------------
# 分级任务选择（task add；自 packtool 迁入。池语义：目录即清单——
# pool_ids 为交付池内已有 <iid>.tar 的任务，行尾标 ✓已入库）

def pick_tasks(records, pool_ids):
    # type: (List[Dict[str, Any]], List[str]) -> Optional[List[Dict[str, Any]]]
    """分级交互选任务：L1 仓库列表（空格勾整仓）→ L2 滚动任务列表（空格勾、
    a 全选本仓、d 详情浮层）→ 回车确认。取消返回 None。

    勾选不受已入库限制（调用方按池在场性默认跳过，--force 重下）。
    """
    if not records:
        return None
    fd = sys.stdin.fileno()
    saved = termios.tcgetattr(fd)  # type: List[Any]
    try:
        tty.setraw(fd)
        return _picker_loop(fd, records, pool_ids)
    finally:
        termios.tcsetattr(fd, termios.TCSANOW, saved)
        sys.stdout.write("\r\n")
        sys.stdout.flush()


def _picker_loop(fd, records, pool_ids):
    # type: (int, List[Dict[str, Any]], List[str]) -> Optional[List[Dict[str, Any]]]
    groups = []  # type: List[Tuple[str, List[Dict[str, Any]]]]
    for repo in repos_of(records):
        groups.append((repo, [r for r in records if r["repo"] == repo]))
    selected = set()  # type: set
    repo_pos = 0
    task_pos = 0
    level = "repos"
    drawn = 0
    notice = ""
    out = sys.stdout
    _, rows = shutil.get_terminal_size()
    while True:
        if level == "repos":
            lines = _render_l1(groups, repo_pos, selected, notice)
        else:
            lines = _render_l2(groups[repo_pos], task_pos, selected,
                               pool_ids, notice, rows)
        if drawn:
            out.write("\r\x1b[%dA\x1b[J" % (drawn - 1))
        out.write("\r")
        out.write("\r\n".join(lines))
        out.flush()
        drawn = len(lines)

        key = _read_key(fd)
        repo, tasks = groups[repo_pos]
        iids = [t["instance_id"] for t in tasks]
        if level == "repos":
            if key == "up":
                repo_pos = (repo_pos - 1) % len(groups)
                notice = ""
            elif key == "down":
                repo_pos = (repo_pos + 1) % len(groups)
                notice = ""
            elif key == "space":
                if all(i in selected for i in iids):
                    selected.difference_update(iids)  # 已全勾 → 取消整仓
                else:
                    selected.update(iids)             # 否则勾上整仓
                notice = ""
            elif key in ("right", "enter"):
                level = "tasks"
                task_pos = 0
                notice = ""
            elif key in ("quit", "esc"):
                return None
        else:
            total = len(tasks)
            if key == "up":
                task_pos = (task_pos - 1) % total
                notice = ""
            elif key == "down":
                task_pos = (task_pos + 1) % total
                notice = ""
            elif key == "space":
                iid = iids[task_pos]
                if iid in selected:
                    selected.remove(iid)
                else:
                    selected.add(iid)
                notice = ""
            elif key == "all":
                if all(i in selected for i in iids):
                    selected.difference_update(iids)
                else:
                    selected.update(iids)
                notice = ""
            elif key == "detail":
                _show_detail(fd, tasks[task_pos], pool_ids)
                out.write("\x1b[H\x1b[2J")
                drawn = 0
                notice = ""
            elif key in ("left", "esc"):
                level = "repos"
                notice = ""
            elif key == "quit":
                level = "repos"
                notice = ""
            elif key == "enter":
                if not selected:
                    notice = "未勾选任何任务：空格勾选，或 q 返回"
                else:
                    return [r for r in records
                            if r["instance_id"] in selected]


def _render_l1(groups, pos, selected, notice):
    # type: (List[Tuple[str, List[Dict[str, Any]]]], int, set, str) -> List[str]
    total = sum(len(ts) for _, ts in groups)
    lines = ["选择仓库（空格勾整仓 →/回车查看任务，q 取消）："
             "共 %d 任务，已勾 %d" % (total, len(selected))]
    for i, (repo, tasks) in enumerate(groups):
        mark = "[x]" if all(t["instance_id"] in selected for t in tasks) \
            else ("[~]" if any(t["instance_id"] in selected
                               for t in tasks) else "[ ]")
        cursor = ">" if i == pos else " "
        picked = sum(1 for t in tasks if t["instance_id"] in selected)
        lines.append("%s %s %-28s %4d 个任务%s" % (
            cursor, mark, repo, len(tasks),
            "  勾 %d" % picked if picked else ""))
    lines.append(notice or "↑↓移动  空格勾整仓（[~] 部分勾）  →/回车进入  q 取消")
    return lines


def _render_l2(group, pos, selected, pool_ids, notice, term_rows):
    # type: (Tuple[str, List[Dict[str, Any]]], int, set, List[str], str, int) -> List[str]
    repo, tasks = group
    picked = sum(1 for t in tasks if t["instance_id"] in selected)
    lines = ["%s：%d 个任务，本仓勾 %d，总勾 %d（←/q 返回仓库列表）"
             % (repo, len(tasks), picked, len(selected))]
    width = max(30, min(46, max(len(t["instance_id"]) for t in tasks)))
    height = max(3, term_rows - 4)
    start = max(0, min(pos - height // 2, len(tasks) - height))
    for i in range(start, min(start + height, len(tasks))):
        t = tasks[i]
        iid = t["instance_id"]
        mark = "[x]" if iid in selected else "[ ]"
        cursor = ">" if i == pos else " "
        pooled = "  ✓已入库" if iid in pool_ids else ""
        lines.append("%s %s %-*s %6s  F%d/P%d  %s%s" % (
            cursor, mark, width, iid, str(t["version"])[:6],
            len(t["FAIL_TO_PASS"]), len(t["PASS_TO_PASS"]),
            str(t.get("created_at", ""))[:10], pooled))
    lines.append(notice or "（%d/%d）↑↓移动 空格勾 a 全选本仓 d 详情 "
                           "回车开始下载 ←/q 返回" % (pos + 1, len(tasks)))
    return lines


def _show_detail(fd, rec, pool_ids):
    # type: (int, Dict[str, Any], List[str]) -> None
    """详情浮层：任意键返回（返回后调用方清屏重绘列表）。"""
    out = sys.stdout
    out.write("\x1b[H\x1b[2J")
    cols, _rows = shutil.get_terminal_size()
    cut = max(40, cols - 2)

    def clip(text, limit):
        # type: (str, int) -> List[str]
        return [ln[:cut] for ln in text.splitlines()[:limit] if ln.strip()]

    lines = ["任务详情", ""]
    iid = rec["instance_id"]
    for label, value in (("instance_id", iid), ("repo", rec["repo"]),
                         ("version", rec["version"]),
                         ("image", rec["image"]),
                         ("testbed_dir", testbed_dir_of(rec["image"])),
                         ("created_at", rec.get("created_at") or "（无）"),
                         ("difficulty", rec.get("difficulty") or "（无）"),
                         ("已入库", "是（回车默认跳过，--force 重下）"
                          if iid in pool_ids else "否")):
        lines.append("  %-13s %s" % (label + " :", str(value)[:cut]))
    f2p = rec["FAIL_TO_PASS"]
    p2p = rec["PASS_TO_PASS"]
    lines.append("  %-13s FAIL_TO_PASS %d 个 / PASS_TO_PASS %d 个"
                 % ("测试 :", len(f2p), len(p2p)))
    for t in f2p[:5]:
        lines.append("      F %s" % t[:cut - 6])
    for t in p2p[:5]:
        lines.append("      P %s" % t[:cut - 6])
    ps = rec["problem_statement"]
    lines.append("  problem_statement（%d 字节，头 15 行）：" % len(ps))
    lines.extend("    " + ln for ln in clip(ps, 15))
    tp = rec["test_patch"]
    lines.append("  test_patch（%d 字节，头 10 行）：" % len(tp))
    lines.extend("    " + ln for ln in clip(tp, 10))
    lines.append("  %-13s %s（镜像约 3~4 GiB）"
                 % ("产物 :", paths.image_pool_dir() / (iid + ".tar")))
    lines.append("")
    lines.append("按任意键返回列表")
    out.write("\r\n".join(lines))
    out.flush()
    _read_key(fd)  # 任意键返回（含转义序列完整消费，未识别键不再空转）
