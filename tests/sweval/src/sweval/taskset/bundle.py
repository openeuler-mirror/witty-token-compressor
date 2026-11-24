# Copyright (c) KylinSoft Co., Ltd. 2026.All rights reserved.
# sweval is licensed under MIT LICENSE.
# See LICENSE file for more details.

"""bundle（<instance_id>.swebundle）只读工具：路径解析 / sha256 / 成员 / manifest。

成员顺序固定 manifest.json → testbed/ → image.tar：GNU tar 取完请求成员
即提前退出，read_manifest 不会读 image.tar（3G bundle 秒级）。
"""
import json
import logging
from pathlib import Path
from typing import Any, Dict, List, Optional

from ..core import paths, subproc

_SHA256_TIMEOUT_S = 3600      # 3~4G bundle 逐字节读
_LIST_TIMEOUT_S = 1800
_MANIFEST_TIMEOUT_S = 300


class BundleError(Exception):
    """bundle 不存在/损坏/结构非法。"""


def bundle_path(entry: Dict[str, Any]) -> Optional[Path]:
    """entry.bundle_path 相对数据根 → 绝对 Path；null 返回 None。"""
    raw = entry.get("bundle_path")
    if raw is None:
        return None
    p = Path(str(raw))
    if not p.is_absolute():
        p = paths.data_root() / p
    return p


def sha256_of(path: Path,
              logger: Optional[logging.Logger] = None) -> Optional[str]:
    """sha256sum；失败/超时返回 None（由调用方定级）。"""
    res = subproc.run(["sha256sum", str(path)], timeout=_SHA256_TIMEOUT_S,
                      logger=logger)
    if res.rc != 0 or res.timed_out:
        return None
    parts = res.stdout.split()
    return parts[0] if parts else None


def list_members(path: Path,
                 logger: Optional[logging.Logger] = None) -> List[str]:
    """tar -tf 成员列表（顺序即打包顺序）。"""
    res = subproc.run(["tar", "-tf", str(path)], timeout=_LIST_TIMEOUT_S,
                      logger=logger)
    if res.rc != 0 or res.timed_out:
        raise BundleError("tar -tf 失败：%s" % res.stderr.strip()[:200])
    return [ln for ln in res.stdout.splitlines() if ln]


def read_manifest(path: Path,
                  logger: Optional[logging.Logger] = None) -> Dict[str, Any]:
    """流式取 bundle 首成员 manifest.json（tar 提前退出，不读大文件）。"""
    res = subproc.run(["tar", "-xOf", str(path), "manifest.json"],
                      timeout=_MANIFEST_TIMEOUT_S, logger=logger)
    if res.rc != 0 or res.timed_out:
        raise BundleError("读取 manifest.json 失败：%s"
                          % res.stderr.strip()[:200])
    try:
        obj = json.loads(res.stdout)
    except ValueError as e:
        raise BundleError("manifest.json 解析失败：%s" % e)
    if not isinstance(obj, dict):
        raise BundleError("manifest.json 顶层应为对象")
    return obj


# ---- Step 2：解包与 testbed 还原 ----

_EXTRACT_TIMEOUT_S = 1800
_GIT_TIMEOUT_S = 300


class RestoreError(Exception):
    """testbed 还原失败（reset/clean 后仍不干净）。M4 捕获后标 env_error。"""


def extract_testbed(bundle: Path, dest: Path,
                    logger: Optional[logging.Logger] = None) -> None:
    """`tar -xf <bundle> -C <dest> testbed --strip-components=1`。

    GNU tar 提前退出，不会读 image.tar。dest 需事先清空该 testbed 目录
    （B4.3 由调用方先 rm -rf）。
    """
    dest.mkdir(parents=True, exist_ok=True)
    res = subproc.run(["tar", "-xf", str(bundle), "-C", str(dest),
                       "testbed", "--strip-components=1"],
                      timeout=_EXTRACT_TIMEOUT_S, logger=logger)
    if res.rc != 0 or res.timed_out:
        raise BundleError("testbed 解压失败：%s" % res.stderr.strip()[:200])


def ensure_safe_directory(testbed_dir: Path,
                          logger: Optional[logging.Logger] = None) -> None:
    """git 信任兜底：逐路径 safe.directory，不用 '*'（老 git 不识别通配）。"""
    real = str(testbed_dir.resolve())
    subproc.run(["git", "config", "--global", "--add", "safe.directory", real],
                timeout=_GIT_TIMEOUT_S, logger=logger)


def head_commit(testbed_dir: Path,
                logger: Optional[logging.Logger] = None) -> str:
    res = subproc.run(["git", "-C", str(testbed_dir), "rev-parse", "HEAD"],
                      timeout=_GIT_TIMEOUT_S, logger=logger)
    if res.rc != 0 or res.timed_out:
        raise BundleError("git rev-parse 失败：%s" % res.stderr.strip()[:200])
    return res.stdout.strip()


def is_clean(testbed_dir: Path,
             logger: Optional[logging.Logger] = None) -> bool:
    res = subproc.run(["git", "-C", str(testbed_dir), "status", "--porcelain"],
                      timeout=_GIT_TIMEOUT_S, logger=logger)
    return res.rc == 0 and not res.timed_out and not res.stdout.strip()


def verify_testbed(testbed_dir: Path, base_commit: str,
                   logger: Optional[logging.Logger] = None) -> None:
    """B4.5 完整性自检：HEAD == base_commit 且工作区干净。"""
    head = head_commit(testbed_dir, logger=logger)
    if head != base_commit:
        raise BundleError("testbed HEAD %s 与 manifest.base_commit %s 不符"
                          % (head[:12], base_commit[:12]))
    if not is_clean(testbed_dir, logger=logger):
        raise BundleError("testbed 工作区不干净（git status --porcelain 非空）")


def restore_testbed(testbed_dir: Path,
                    logger: Optional[logging.Logger] = None) -> None:
    """轮间还原（M4 硬依赖）：reset --hard + clean -fdx，porcelain 必须为空。

    用 git 还原而非重解 bundle：秒级且彻底（bundle 内 testbed 本就是
    干净 checkout），详见 M1 §4。
    """
    for argv in (["git", "-C", str(testbed_dir), "reset", "--hard", "HEAD"],
                 ["git", "-C", str(testbed_dir), "clean", "-fdx"]):
        res = subproc.run(argv, timeout=_GIT_TIMEOUT_S, logger=logger)
        if res.rc != 0 or res.timed_out:
            raise RestoreError("还原命令失败：%s" % argv[3:])
    if not is_clean(testbed_dir, logger=logger):
        raise RestoreError("reset --hard + clean -fdx 后仍有残留改动")
