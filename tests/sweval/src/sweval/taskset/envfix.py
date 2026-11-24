# Copyright (c) KylinSoft Co., Ltd. 2026.All rights reserved.
# sweval is licensed under MIT LICENSE.
# See LICENSE file for more details.

# -*- coding: utf-8 -*-
"""shebang 修正：conda 环境搬出容器后的可重定位关键（E-plan §4.3）。

conda 环境内 `bin/*` 入口脚本（python/pytest/pip 等）首行是容器内绝对
路径（`#!/opt/miniconda3/envs/testbed/bin/python`），搬到宿主机
`work/<sid>/envs/` 后失效。本模块遍历修正为宿主机新路径——纯标准库实现。

修正规则：
- 只处理首行以 `#!` 开头且命中旧根前缀的文件（二进制读前 512B 判断，
  绝不把二进制误当文本重写）；
- 新 shebang = 新根 + 原路径后缀（`#!/opt/miniconda3/envs/testbed/bin/
  python` → `#!<new_root>/envs/testbed/bin/python`）；
- 原子重写：写临时文件再 replace，mode 保留；
- 跳过 symlink（指向的实体文件自身会被遍历到）；
- 只处理 ≤1MB 的常规文件（巨型文件不可能是入口脚本）。

失败语义：单个文件读写失败仅记入返回的 failures 列表（调用方 WARNING），
不抛异常——修正不到位的影响由烟测（§4.4）兜底暴露。
"""
import os
import tempfile
from pathlib import Path
from typing import List, Optional, Tuple

_HEAD_LIMIT = 512      # 首行判断窗口（字节）
_MAX_FILE_BYTES = 1 << 20  # 1MB：入口脚本上限

# 已知容器内 conda 根前缀（探测到的 conda_root 会插到最前，优先匹配）
_DEFAULT_OLD_PREFIXES = (b"#!/opt/miniconda3", b"#!/opt/conda")


def fix_shebangs(env_root: Path, conda_root: Optional[str] = None
                 ) -> Tuple[int, List[str]]:
    """遍历 env_root 下 conda bin 目录修正 shebang；返回 (修正数, 失败清单)。

    env_root：宿主机上解出的 conda 根（即 <work>/envs/<name>/miniconda3）。
    conda_root：容器内的原根（如 /opt/miniconda3）；None 时仅用默认前缀。

    遍历范围：env_root/bin 与 env_root/envs/*/bin（递归深度 1，不含
    嵌套 env——conda 不嵌套）。
    """
    prefixes = list(_DEFAULT_OLD_PREFIXES)
    if conda_root:
        prefixes.insert(0, ("#!%s" % conda_root).encode("utf-8"))
    new_root = str(env_root).encode("utf-8")

    fixed = 0
    failures = []  # type: List[str]
    bin_dirs = _collect_bin_dirs(env_root)
    for bin_dir in bin_dirs:
        try:
            entries = sorted(p for p in bin_dir.iterdir())
        except OSError as e:
            failures.append("列目录 %s 失败：%s" % (bin_dir, e))
            continue
        for path in entries:
            try:
                if path.is_symlink():
                    continue
                if not path.is_file():
                    continue
                if path.stat().st_size > _MAX_FILE_BYTES:
                    continue
            except OSError as e:
                failures.append("stat %s 失败：%s" % (path, e))
                continue
            try:
                if _fix_one(path, prefixes, new_root):
                    fixed += 1
            except OSError as e:
                failures.append("重写 %s 失败：%s" % (path, e))
    return fixed, failures


def _collect_bin_dirs(env_root: Path) -> List[Path]:
    """env_root/bin + env_root/envs/*/bin（存在才收集）。"""
    dirs = []  # type: List[Path]
    base_bin = env_root / "bin"
    if base_bin.is_dir():
        dirs.append(base_bin)
    envs = env_root / "envs"
    if envs.is_dir():
        for child in sorted(envs.iterdir()):
            sub = child / "bin"
            if sub.is_dir():
                dirs.append(sub)
    return dirs


def _fix_one(path: Path, prefixes, new_root: bytes) -> bool:
    """单文件修正：命中前缀则原子重写首行；返回是否实际修改。

    读写均以二进制进行——shebang 行可能紧邻二进制内容（preamble），
    绝不能按文本解码整文件。OSError 由调用方捕获记 failures。
    """
    with open(str(path), "rb") as f:
        head = f.read(_HEAD_LIMIT)
    if not head.startswith(b"#!"):
        return False
    line_end = head.find(b"\n")
    first_line = head if line_end < 0 else head[:line_end]
    for prefix in prefixes:
        if first_line.startswith(prefix):
            break
    else:
        return False
    old_shebang = first_line
    # 前缀含 "#!" 整体替换：#!/opt/miniconda3/rest → #!<new_root>/rest
    new_shebang = b"#!" + new_root + old_shebang[len(prefix):]
    rest = b"" if line_end < 0 else head[line_end:]

    # 原子重写：同目录临时文件 + mode 保留 + os.replace
    st = path.stat()
    fd, tmp = tempfile.mkstemp(dir=str(path.parent),
                               prefix="._sweval_fix_")
    try:
        with os.fdopen(fd, "wb") as out:
            out.write(new_shebang)
            with open(str(path), "rb") as src:
                src.seek(len(old_shebang))
                while True:
                    chunk = src.read(1 << 20)
                    if not chunk:
                        break
                    out.write(chunk)
        os.chmod(tmp, st.st_mode & 0o7777)
        os.replace(tmp, str(path))
    except OSError:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise
    return True
