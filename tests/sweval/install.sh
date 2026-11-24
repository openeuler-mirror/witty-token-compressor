#!/usr/bin/env bash
# Copyright (c) KylinSoft Co., Ltd. 2026.All rights reserved.
# sweval is licensed under MIT LICENSE.
# See LICENSE file for more details.

# sweval 安装：setuptools → sweval → swebench（在线 pip）→ 冒烟。
# 用法：bash install.sh（换版本时先运行 bash uninstall.sh）
set -eu

SRC_DIR="$(cd "$(dirname "$0")" && pwd)"

if python3 -m pip show sweval >/dev/null 2>&1; then
    echo "[!] 已存在 sweval 安装，建议先运行：bash $SRC_DIR/uninstall.sh"
fi

# swebench 需要 Python 3.10+
if ! python3 -c 'import sys; sys.exit(0 if sys.version_info >= (3, 10) else 1)'; then
    echo "[X] swebench 需要 Python 3.10+，当前 $(python3 --version 2>&1)" >&2
    exit 1
fi

echo "== 1/4 安装构建依赖 =="
python3 -m pip install "setuptools==84.0.0"

echo "== 2/4 可编辑安装 sweval =="
python3 -m pip install -e "$SRC_DIR" --no-build-isolation

echo "== 3/4 在线安装 swebench =="
DATA_DIR="${SWEVAL_DATA_DIR:-$HOME/.local/share/sweval}"
DATA_DIR="${DATA_DIR/#\~/$HOME}"
PKG_LIST="$DATA_DIR/install/swebench-packages.txt"
if python3 -m pip show swebench >/dev/null 2>&1; then
    echo "pip 已注册 swebench，跳过安装"
else
    STAGE="$(mktemp -d)"
    trap 'rm -rf "$STAGE"' EXIT
    # 记录安装前后包差异，供 uninstall.sh 卸载 swebench 及其本次新增的依赖
    python3 -m pip list --format=freeze 2>/dev/null | LC_ALL=C sort \
        > "$STAGE/pkgs-before.txt"
    python3 -m pip install swebench
    python3 -m pip list --format=freeze 2>/dev/null | LC_ALL=C sort \
        > "$STAGE/pkgs-after.txt"
    # 归一为纯包名：去掉 ==版本 / @file:// 尾部，滤掉注释与空行
    # （comm 必须与 sort 同用 LC_ALL=C，否则非 C locale 下判定文件未排序）
    NEW_PKGS="$(LC_ALL=C comm -13 "$STAGE/pkgs-before.txt" "$STAGE/pkgs-after.txt" \
        | sed -E 's/[ =@].*//' | grep -vE '^(#|$)' || true)"
    mkdir -p "$DATA_DIR/install"
    printf '%s\n' "$NEW_PKGS" > "$PKG_LIST"
    echo "新增 $(grep -c . "$PKG_LIST" || true) 个包，卸载清单：$PKG_LIST"
    trap - EXIT
    rm -rf "$STAGE"
fi

echo "== 4/4 冒烟 =="
sweval --version || {
    echo "[X] sweval --version 失败（若 command not found：确认 ~/.local/bin 在 PATH）" >&2
    exit 1
}
sweval task list || { echo "[X] sweval task list 失败" >&2; exit 1; }
python3 -c 'import swebench; print("swebench", swebench.__version__, "import OK")' \
    || { echo "[X] swebench import 失败" >&2; exit 1; }
echo "安装完成：$(command -v sweval)"
