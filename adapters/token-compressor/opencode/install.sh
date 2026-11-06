#!/usr/bin/env bash
# Copyright (c) KylinSoft Co., Ltd. 2026.All rights reserved.
# witty-token-compressor is licensed under MIT LICENSE.
# See LICENSE file for more details.

# ============================================================================
# TokenCompressor v1 + Opencode plugin — target-VM installer
#
# Installs:
#   ~/.local/bin/token-compressor-v1            (token-compressor 0.7.1 CLI, x86_64, glibc>=2.34)
#   ~/.local/bin/rtk                     (rtk 0.43.0, for shell-command rewriting)
#   ~/.local/share/token-compressor/opencode-plugin/
#       token-compressor-v1.plugin.ts           (opencode v1 file-plugin)
#       tool_categories.json             (required by the plugin, same dir)
#       schema_demo.plugin.ts            (OPTIONAL demo tool, NOT installed by default)
#       node_modules/zod                 (pinned zod 4.1.8 so the import always resolves)
#   ~/.local/share/token-compressor/log/         (plugin log dir; opencode-plugin.log lands here)
#
# Then merges the plugin entry into ~/.config/opencode/opencode.json
# (backup created first; requires python3 for the merge, otherwise prints
#  the snippet to add manually).
#
# Usage:  ./install.sh                   (default: WITHOUT schema_demo plugin)
#         ./install.sh --with-demo       (also install schema_demo.plugin.ts — it
#                                         prints an unconditional stderr line on
#                                         every opencode start, so it is meant for
#                                         the schema-compression demo only)
#         ./install.sh --no-demo         (same as default)
#
# Prerequisite (source-only repo — bin/ is NOT checked in):
#   From the repository root run:  just build-all && just package-opencode
#   This compiles the token-compressor CLI + rtk and places them into ./bin/
#   (also regenerates ./checksums.sha256 used by uninstall.sh ownership checks).
# ============================================================================
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
BIN_DIR="$HOME/.local/bin"
TOKEN_COMPRESSOR_DATA_ROOT="$HOME/.local/share/token-compressor"
PLUGIN_DIR="$TOKEN_COMPRESSOR_DATA_ROOT/opencode-plugin"
LOG_DIR="$TOKEN_COMPRESSOR_DATA_ROOT/log"
OPENCODE_CONFIG_DIR="$HOME/.config/opencode"
OPENCODE_CONFIG="$OPENCODE_CONFIG_DIR/opencode.jsonc"

# schema_demo.plugin.ts 每次 opencode 启动都会无条件往 stderr 打一行
# "[schema-demo] server() loaded; ..."(终端红字), 因此默认不安装。
WITH_DEMO=0
for a in "$@"; do
  case "$a" in
    --no-demo)  WITH_DEMO=0 ;;
    --with-demo) WITH_DEMO=1 ;;
    *) echo "unknown option: $a"; exit 2 ;;
  esac
done

# 社区版不随仓库分发预编译二进制 —— bin/ 由源码构建产生:
#   在仓库根目录执行:  just build-all && just package-opencode
if [ ! -f "$SCRIPT_DIR/bin/token-compressor-v1" ] || [ ! -f "$SCRIPT_DIR/bin/rtk" ]; then
  echo "ERROR: binaries not found under $SCRIPT_DIR/bin/" >&2
  echo "       This repo ships SOURCE ONLY. Build them first (repo root):" >&2
  echo "         just build-all          # needs rust toolchain, git, network (clones rtk)" >&2
  echo "         just package-opencode   # copies+renames artifacts into this bin/" >&2
  exit 1
fi

echo "== [1/5] installing binaries -> $BIN_DIR"
mkdir -p "$BIN_DIR"
install -m755 "$SCRIPT_DIR/bin/token-compressor-v1" "$BIN_DIR/token-compressor-v1"
install -m755 "$SCRIPT_DIR/bin/rtk"          "$BIN_DIR/rtk"

echo "== [2/5] installing plugin files -> $PLUGIN_DIR"
mkdir -p "$PLUGIN_DIR"
install -m644 "$SCRIPT_DIR/plugin/token-compressor-v1.plugin.ts" "$PLUGIN_DIR/"
install -m644 "$SCRIPT_DIR/plugin/tool_categories.json"   "$PLUGIN_DIR/"
if [ "$WITH_DEMO" = 1 ]; then
  install -m644 "$SCRIPT_DIR/plugin/schema_demo.plugin.ts" "$PLUGIN_DIR/"
else
  # 旧版本默认装过 demo 插件, 这里清掉, 避免升级后终端继续冒红字
  rm -f "$PLUGIN_DIR/schema_demo.plugin.ts"
fi
rm -rf "$PLUGIN_DIR/node_modules"
mkdir -p "$PLUGIN_DIR/node_modules"
cp -r "$SCRIPT_DIR/plugin/node_modules/zod" "$PLUGIN_DIR/node_modules/zod"

# 插件日志目录: 插件的所有诊断信息都写进这里, 不再输出到用户终端
mkdir -p "$LOG_DIR"
chmod 700 "$LOG_DIR"
echo "   log dir: $LOG_DIR"

echo "== [3/5] smoke test"
"$BIN_DIR/token-compressor-v1" --version
"$BIN_DIR/rtk" --version

echo "== [4/5] registering plugin in $OPENCODE_CONFIG"
mkdir -p "$OPENCODE_CONFIG_DIR"
if command -v python3 >/dev/null 2>&1; then
  python3 - "$OPENCODE_CONFIG" "$OPENCODE_CONFIG_DIR" "$PLUGIN_DIR" "$BIN_DIR" "$WITH_DEMO" <<'PYEOF'
import json, os, sys, shutil, time, re
target_path, cfg_dir, plugin_dir, bin_dir, with_demo = \
    sys.argv[1], sys.argv[2], sys.argv[3], sys.argv[4], sys.argv[5] == "1"

# Source: try target .jsonc first, then fallback to legacy .json
source_path = target_path
if not os.path.exists(source_path):
    legacy = os.path.join(cfg_dir, "opencode.json")
    if os.path.exists(legacy):
        source_path = legacy
        print(f"   migrating config from {legacy}")

cfg = {}
if os.path.exists(source_path):
    bak = f"{target_path}.bak-token-compressor-{time.strftime('%Y%m%d-%H%M%S')}"
    shutil.copy2(source_path, bak)
    print(f"   backup: {bak}")
    with open(source_path, encoding="utf-8") as f:
        text = re.sub(r'(?m)^\s*//.*$', '', f.read())
        text = re.sub(r',(\s*[}\]])', r'\1', text)
        cfg = json.loads(text)

plugins = cfg.get("plugin", [])
if not isinstance(plugins, list):
    plugins = []
# drop any previous token-compressor entries (idempotent re-install)
def is_token_compressor(e):
    p = e[0] if isinstance(e, (list, tuple)) and e else e
    return isinstance(p, str) and ("token-compressor" in p or "schema_demo" in p)
plugins = [e for e in plugins if not is_token_compressor(e)]
main = [os.path.join(plugin_dir, "token-compressor-v1.plugin.ts"),
        {"toon_compression": True,
         "verbose": False,
         "path": os.path.join(bin_dir, "token-compressor-v1"),
         "rtk_path": os.path.join(bin_dir, "rtk")}]
plugins.append(main)
if with_demo:
    plugins.append(os.path.join(plugin_dir, "schema_demo.plugin.ts"))
cfg["plugin"] = plugins
if "permission" not in cfg:
    cfg["permission"] = {"bash": {"rtk*": "allow"}}
with open(target_path, "w", encoding="utf-8") as f:
    json.dump(cfg, f, indent=2, ensure_ascii=False)
    f.write("\n")
print(f"   plugin entries written to {target_path}")
PYEOF
else
  echo "   !! python3 not found — config NOT auto-merged."
  echo "   Add this to the \"plugin\" array in $OPENCODE_CONFIG (replace \$HOME):"
  echo
  echo "   [\"$PLUGIN_DIR/token-compressor-v1.plugin.ts\","
  echo "    { \"toon_compression\": true,"
  echo "      \"verbose\": false,"
  echo "      \"path\": \"$BIN_DIR/token-compressor-v1\","
  echo "      \"rtk_path\": \"$BIN_DIR/rtk\" }]"
  [ "$WITH_DEMO" = 1 ] && echo "   ,\"$PLUGIN_DIR/schema_demo.plugin.ts\""
  echo
  echo "   If upgrading from an older install, also migrate old entries from"
  echo "   opencode.json to opencode.jsonc manually."
fi

echo "== [5/5] done"
cat <<DONE

Installed:
  $BIN_DIR/token-compressor-v1   ($("$BIN_DIR/token-compressor-v1" --version 2>&1 | head -1))
  $BIN_DIR/rtk            ($("$BIN_DIR/rtk" --version 2>&1 | head -1))
  $PLUGIN_DIR/token-compressor-v1.plugin.ts
  $LOG_DIR/                       (plugin log dir)

Plugin log — the plugin prints NOTHING to your terminal:
  $LOG_DIR/opencode-plugin.log
  Without TOKEN_COMPRESSOR_ENABLED=1 the plugin is completely inert (no log, no hooks).
  With it enabled, all diagnostics go to the file above — they are NOT written to
  stderr and NOT written to ~/.local/share/opencode/log/opencode.log.

Next steps:
  1. Enable the plugin and run opencode once, then verify it loaded:
       TOKEN_COMPRESSOR_ENABLED=1 opencode run "say hello"
       grep 'token-compressor:plugin' $LOG_DIR/opencode-plugin.log | tail
     Expect an INFO line "token-compressor-v1已正常加载 (server() started)" plus step 0
     lines showing the resolved binaries, e.g.
       [token-compressor:plugin] step 0: token-compressor -> $BIN_DIR/token-compressor-v1
  2. Verbose step-by-step DEBUG logging (off by default) — pick either:
       a) env var, no config edit needed:
            TOKEN_COMPRESSOR_ENABLED=1 TOKEN_COMPRESSOR_VERBOSE=1 opencode run "..."
       b) set "verbose": true in the plugin options inside $OPENCODE_CONFIG
     Mirror the log to the terminal too (dev troubleshooting ONLY — this is the
     only way to see red plugin text again):
       TOKEN_COMPRESSOR_ENABLED=1 TOKEN_COMPRESSOR_DEBUG_STDERR=1 opencode run "..."
  3. Exercise the four features in a session (rtk command rewrite / response
     compression / TOON compression / schema compression — the last one needs
     the demo plugin: ./install.sh --with-demo), watching the log file above.
  4. Check savings afterwards:  $BIN_DIR/token-compressor-v1 stats summary
DONE
