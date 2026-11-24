#!/usr/bin/env bash
# Copyright (c) KylinSoft Co., Ltd. 2026.All rights reserved.
# sweval is licensed under MIT LICENSE.
# See LICENSE file for more details.

# sweval 彻底卸载：swebench 及其安装时新增的依赖 + pip 注册项 + 源码树构建产物 + 数据目录。
# 用法：bash uninstall.sh [--keep-data]
#   --keep-data  保留数据目录（index / tasks / work / logs），其余照删
set -u

SRC_DIR="$(cd "$(dirname "$0")" && pwd)"
KEEP_DATA=0
if [ "${1:-}" = "--keep-data" ]; then
    KEEP_DATA=1
elif [ $# -gt 0 ]; then
    echo "用法：bash $0 [--keep-data]" >&2
    exit 2
fi

FAIL=0
DATA_DIR="${SWEVAL_DATA_DIR:-$HOME/.local/share/sweval}"
DATA_DIR="${DATA_DIR/#\~/$HOME}"
PKG_LIST="$DATA_DIR/install/swebench-packages.txt"

echo "== 1/4 卸载 swebench 及其依赖 =="
if [ -f "$PKG_LIST" ]; then
    N=0
    while IFS= read -r pkg; do
        [ -n "$pkg" ] || continue
        if python3 -m pip uninstall -y "$pkg" >/dev/null 2>&1; then
            N=$((N + 1))
        else
            echo "[!] 未卸载：$pkg（可能已被移除）"
        fi
    done < "$PKG_LIST"
    echo "已按安装清单卸载 $N 个包"
elif python3 -m pip show swebench >/dev/null 2>&1; then
    echo "无安装清单，仅卸载 swebench 本体（依赖保留）"
    python3 -m pip uninstall -y swebench || { echo "[X] 卸载 swebench 失败"; FAIL=1; }
else
    echo "pip 未注册 swebench，跳过"
fi
rm -f "$PKG_LIST"
rmdir --ignore-fail-on-non-empty "$DATA_DIR/install" 2>/dev/null || true

echo "== 2/4 卸载 pip 包 sweval =="
if python3 -m pip show sweval >/dev/null 2>&1; then
    python3 -m pip uninstall -y sweval \
        || { echo "[X] pip uninstall 失败（用与安装时相同的用户，或加 sudo）"; FAIL=1; }
else
    echo "pip 未注册 sweval，跳过"
fi

echo "== 3/4 清理源码树构建产物 =="
rm -rf "$SRC_DIR/src/sweval.egg-info" "$SRC_DIR/sweval.egg-info" "$SRC_DIR/build"
find "$SRC_DIR/src" -name __pycache__ -type d -prune -exec rm -rf {} + 2>/dev/null
find "$SRC_DIR/src" -name '*.pyc' -delete 2>/dev/null
echo "已清理：egg-info / build / __pycache__ / *.pyc"

echo "== 4/4 清理数据目录 =="
if [ "$KEEP_DATA" = "1" ]; then
    echo "--keep-data：保留 $DATA_DIR"
else
    rm -rf "$DATA_DIR"
    echo "已删除：$DATA_DIR"
fi

echo "== 卸载校验 =="
if python3 -m pip show sweval >/dev/null 2>&1; then
    echo "[X] pip 仍注册 sweval"; FAIL=1
else
    echo "[OK] pip 无 sweval 注册"
fi
if command -v sweval >/dev/null 2>&1; then
    echo "[X] sweval 命令仍在：$(command -v sweval)"; FAIL=1
else
    echo "[OK] sweval 命令已移除"
fi
if (cd / && PYTHONPATH= python3 -c "import sweval" 2>/dev/null); then
    echo "[X] 仍可 import sweval（site-packages 残留）"; FAIL=1
else
    echo "[OK] import sweval 失败（预期）"
fi
if (cd / && PYTHONPATH= python3 -c "import swebench" 2>/dev/null); then
    echo "[X] 仍可 import swebench（site-packages 残留）"; FAIL=1
else
    echo "[OK] import swebench 失败（预期）"
fi
if [ "$KEEP_DATA" = "0" ] && [ -e "$DATA_DIR" ]; then
    echo "[X] 数据目录仍存在：$DATA_DIR"; FAIL=1
fi
case ":${PYTHONPATH:-}:" in
    *":$SRC_DIR/src:"*) echo "[!] 当前 PYTHONPATH 含 $SRC_DIR/src，测试前请 unset" ;;
esac

if [ "$FAIL" = "0" ]; then
    echo "卸载完成"
    exit 0
else
    echo "存在残留，见上方 [X] 行" >&2
    exit 1
fi
