# Copyright (c) KylinSoft Co., Ltd. 2026.All rights reserved.
# sweval is licensed under MIT LICENSE.
# See LICENSE file for more details.

"""index.json 原子读写与只读查询（写前自检；状态迁移一律经本模块）。

任务集两个存储事实源都在本模块：
- index.json（数据仓）：注册状态机（两态 registered|active）；
- task-img 镜像交付池（数据仓 image_pool_dir）：「目录即清单」——池内
  <iid>.tar 的在场性就是注册资格的证据（设计 §3.1），不设任何派生清单
  文件。add 下载与用户手动导入（mv）共用同一池路径。

命令层禁止直改 index 字段，只经本模块的迁移方法。
"""
import datetime
import hashlib
import json
import logging
from pathlib import Path
from typing import Any, Dict, List, Optional

from ..core import atomic, paths
from . import schema
from .schema import TasksetError

_TAR_SUFFIX = ".tar"


def _now() -> str:
    return datetime.datetime.now().astimezone().isoformat(timespec="seconds")


def empty_index() -> Dict[str, Any]:
    return {"schema_version": schema.INDEX_SCHEMA_VERSION,
            "updated_at": None, "tasks": {}}


def load_index() -> Dict[str, Any]:
    """读 index.json；不存在视为空态；解析失败/结构非法抛 TasksetError。"""
    path = paths.index_file()
    if not path.exists():
        return empty_index()
    try:
        with open(str(path), encoding="utf-8") as f:
            obj = json.load(f)
    except OSError as e:
        raise TasksetError("index.json 读取失败：%s" % e)
    except ValueError as e:
        raise TasksetError("index.json 解析失败：%s" % e)
    schema.validate_index(obj)
    return obj


def save_index(obj: Dict[str, Any]) -> None:
    """stamp + updated_at + 写前 validate 自检 + 原子写。"""
    out = dict(obj)
    out["schema_version"] = schema.INDEX_SCHEMA_VERSION
    out["updated_at"] = _now()
    schema.validate_index(out)
    atomic.write_json(paths.index_file(), out)


def list_tasks(state: Optional[str] = None) -> List[Dict[str, Any]]:
    """按 instance_id 排序的任务条目；state 过滤；非法 state 抛 TasksetError。"""
    if state is not None and state not in schema.VALID_STATES:
        raise TasksetError("非法 state %r（可选 %s）"
                           % (state, "/".join(schema.VALID_STATES)))
    entries = list(load_index()["tasks"].values())
    if state is not None:
        entries = [e for e in entries if e["state"] == state]
    entries.sort(key=lambda e: e["instance_id"])
    return entries


def log_audit(logger: Optional[logging.Logger], command: str, obj: str,
              result: str) -> None:
    """审计日志（时间戳 + 命令 + 对象 + 结果）→ logs/taskset.log 由调用方挂。"""
    if logger is not None:
        logger.info("cmd=%s obj=%s result=%s", command, obj, result)


# ---------------------------------------------------------------------------
# 镜像交付池（目录即清单，设计 §3.1；「目录 × 数据集 × docker 实测」
# 三源可全自动重建 index 条目，交付机空 index 起步可激活）

def image_pool_dir() -> Path:
    """镜像交付池目录：固定在数据仓（默认 ~/.local/share/sweval/task-img/，
    $SWEVAL_DATA_DIR 覆盖同步生效），与 cwd 无关。

    骨架由 task 命令族入口（cli._taskset_logger）随首个 task 命令落位，
    add 落盘前再兜底 mkdir；查询类调用方对空池按空集处理。
    """
    return paths.image_pool_dir()


def image_tar_path(pool_dir: Path, iid: str) -> Path:
    """池内某任务的镜像 tar 路径：<pool>/<instance_id>.tar。"""
    return Path(pool_dir) / (iid + _TAR_SUFFIX)


def pool_ids(pool_dir: Path) -> List[str]:
    """池内已有镜像 tar 的 instance_id 列表（排序；目录即清单）。"""
    root = Path(pool_dir)
    return sorted(p.name[:-len(_TAR_SUFFIX)] for p in root.glob("*" + _TAR_SUFFIX)
                  if p.is_file())


# ---------------------------------------------------------------------------
# 状态机迁移（两态 registered|active；命令层禁止直改 index 字段）

_MAX_CANDIDATES = 20


def _entry(index: Dict[str, Any], iid: str) -> Dict[str, Any]:
    tasks = index["tasks"]
    if iid not in tasks:
        raise TasksetError("任务 %s 不在 index 中" % iid)
    return tasks[iid]


def _fmt_candidates(ids: List[str]) -> str:
    shown = ids[:_MAX_CANDIDATES]
    text = "、".join(shown)
    if len(ids) > _MAX_CANDIDATES:
        text += "（共 %d 个，仅列前 %d 个）" % (len(ids), len(shown))
    return text


def register(index: Dict[str, Any], iid: str, image: str,
             image_id: str) -> Dict[str, Any]:
    """absent/registered → registered（add / activate 补注册 / list 池同步）。

    整条目写入：image 取自数据集期望并断言在场。image_id 有两个等价来源
    （c11 实证：add 的 inspect 实测指纹 == tar 派生指纹）：activate 走
    `docker image inspect` 实测，list 池同步走 tar manifest 的 config
    内容寻址摘要（离线，不启动 docker）。旧条目存在时保留其 enabled
    （重注册不重置用户开关）；active 拒绝（先 release）。
    """
    old = index["tasks"].get(iid)
    old_state = old["state"] if old is not None else "absent"
    if old_state == "active":
        raise TasksetError("任务 %s 处于 active，不能重新注册（请先 task "
                           "release）" % iid)
    new = {
        "instance_id": iid,
        "state": "registered",
        "enabled": True,
        "image": image,
        "image_id": image_id,
        "active_session": None,
    }
    if old is not None and isinstance(old.get("enabled"), bool):
        new["enabled"] = old["enabled"]
    index["tasks"][iid] = new
    return new


def set_enabled(index: Dict[str, Any], iid: str, enabled: bool) -> None:
    """enabled 与 state 正交，任何状态都可切换。"""
    _entry(index, iid)["enabled"] = bool(enabled)


def to_active(index: Dict[str, Any], iid: str, session_id: str) -> None:
    """registered → active（task activate，设计 §5.3 末步）。"""
    entry = _entry(index, iid)
    if entry["state"] != "registered":
        raise TasksetError("任务 %s 状态为 %s，仅 registered 可激活"
                           % (iid, entry["state"]))
    entry["state"] = "active"
    entry["active_session"] = session_id


def to_registered(index: Dict[str, Any], iid: str, session_id: str) -> None:
    """active → registered（task release，设计 §5.4）；会话号必须匹配。"""
    entry = _entry(index, iid)
    if entry["state"] != "active":
        raise TasksetError("任务 %s 状态为 %s，仅 active 可回收"
                           % (iid, entry["state"]))
    if entry.get("active_session") != session_id:
        raise TasksetError("任务 %s 的 active_session 为 %r，与回收会话 %s 不符"
                           % (iid, entry.get("active_session"), session_id))
    entry["state"] = "registered"
    entry["active_session"] = None


def update_image_id(index: Dict[str, Any], iid: str, image_id: str) -> None:
    """实测指纹回填（activate load 后更新；doctor #9 跨会话比对的基准）。"""
    _entry(index, iid)["image_id"] = image_id


def remove_entry(index: Dict[str, Any], iid: str) -> Dict[str, Any]:
    """registered → absent（task remove）；返回被删条目供调用方回收文件。"""
    entry = _entry(index, iid)
    if entry["state"] == "active":
        raise TasksetError("任务 %s 处于 active，请先 task release" % iid)
    del index["tasks"][iid]
    return entry


def referenced_images(index: Dict[str, Any], exclude_sid: Optional[str]) -> set:
    """其他 active 会话正在占用的镜像集合（release / remove 引用计数共用）。

    index 是唯一真相源。exclude_sid 为 None 时不排除任何会话。
    """
    refs = set()
    for entry in index["tasks"].values():
        if entry["state"] == "active" \
                and entry.get("active_session") != exclude_sid:
            refs.add(entry["image"])
    return refs


def match_ids(known_ids: List[str], patterns: List[str]) -> List[str]:
    """ID 模式解析（§4）：精确 instance_id 或 repo 前缀。

    命中 0 个或多个时报错并列出候选，绝不静默取第一个；保持输入顺序，去重。
    """
    known = sorted(known_ids)
    known_set = set(known)
    resolved: List[str] = []
    for pat in patterns:
        if pat in known_set:
            hits = [pat]
        else:
            hits = [k for k in known if k.startswith(pat)]
        if not hits:
            raise TasksetError("没有匹配 %r 的任务。已知任务：%s"
                               % (pat, _fmt_candidates(known) or "（无）"))
        if len(hits) > 1:
            raise TasksetError("%r 匹配到 %d 个任务，请写全 instance_id：%s"
                               % (pat, len(hits), _fmt_candidates(hits)))
        if hits[0] not in resolved:
            resolved.append(hits[0])
    return resolved


def taskset_hash(index: Dict[str, Any]) -> str:
    """任务集内容指纹：enabled 任务按 iid 排序，每行 <iid>:<image_id> 取
    sha256（bundle_sha256 已随 bundle 体系退役，实测镜像指纹承替）。"""
    lines = []
    for iid in sorted(index["tasks"]):
        entry = index["tasks"][iid]
        if entry.get("enabled"):
            lines.append("%s:%s" % (iid, entry.get("image_id", "")))
    data = "\n".join(lines)
    if data:
        data += "\n"
    return hashlib.sha256(data.encode("utf-8")).hexdigest()
