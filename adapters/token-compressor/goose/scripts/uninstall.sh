#!/usr/bin/env bash
# Copyright (c) KylinSoft Co., Ltd. 2026.All rights reserved.
# witty-token-compressor is licensed under MIT LICENSE.
# See LICENSE file for more details.
# This file was modified by KylinSoft Co., Ltd. on 2026-11-06.

# Uninstall the TokenCompressor goose plugin.
#
# Reverses install.sh: deregisters the plugin and the MCP extension from
# config.yaml, removes the managed GOOSE_SHELL block from shell rc files, stops
# the schema proxy, and deletes the deployed payload. Nothing else is touched —
# the token-compressor/rtk binaries and ~/.token-compressor data (stats.db, logs) are kept,
# because other agents share them.
#
# Usage:
#   ./uninstall.sh                # uninstall, keep a backup of the payload
#   ./uninstall.sh --purge        # also delete the payload backup
#   ./uninstall.sh --keep-binaries  (default; binaries are never removed)
#   ./uninstall.sh --dry-run
set -uo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
# shellcheck source=./_common.sh
. "$SCRIPT_DIR/_common.sh"

DRY_RUN=0; PURGE=0
for a in "$@"; do
    case "$a" in
        --dry-run) DRY_RUN=1 ;;
        --purge)   PURGE=1 ;;
        --keep-binaries) : ;;
        -h|--help) sed -n '2,16p' "$0"; exit 0 ;;
        *) echo "[token-compressor] unknown option: $a" >&2; exit 2 ;;
    esac
done

say() { printf '[token-compressor] %s\n' "$*"; }
run() { if [ "$DRY_RUN" = 1 ]; then printf '[dry-run] %s\n' "$*"; else eval "$@"; fi; }

PLUGIN_DIR="$(goose_plugin_dir)"
CONFIG_DIR="$(goose_config_dir)"
RUNTIME_DIR="$(token_compressor_data_dir)"

say "1/5 stop schema proxy"
if [ -x "$PLUGIN_DIR/scripts/schema_proxy_ctl.sh" ]; then
    run "'$PLUGIN_DIR/scripts/schema_proxy_ctl.sh' stop" 
elif [ -x "$SCRIPT_DIR/schema_proxy_ctl.sh" ]; then
    run "'$SCRIPT_DIR/schema_proxy_ctl.sh' stop"
fi

say "2/5 deregister from $CONFIG_DIR/config.yaml"
if command -v python3 >/dev/null 2>&1 && [ -f "$SCRIPT_DIR/_goose_config.py" ]; then
    run "python3 '$SCRIPT_DIR/_goose_config.py' remove-plugin '$PLUGIN_DIR'"
    run "python3 '$SCRIPT_DIR/_goose_config.py' remove-extension token-compressor"
else
    say "python3/_goose_config.py unavailable — remove these by hand:"
    say "  plugins: '$PLUGIN_DIR'"
    say "  extensions: token-compressor"
fi

say "3/5 remove managed GOOSE_SHELL block from shell rc files"
for rc_file in "$HOME/.bashrc" "$HOME/.zshrc"; do
    [ -f "$rc_file" ] || continue
    if grep -q '>>> token-compressor-goose-shell >>>' "$rc_file" 2>/dev/null; then
        if [ "$DRY_RUN" = 1 ]; then
            echo "[dry-run] strip managed block from $rc_file"
        else
            cp -a "$rc_file" "$rc_file.bak-token-compressor-$(date +%Y%m%d-%H%M%S)"
            # delete from the open marker to the close marker (inclusive)
            sed -i '/^# >>> token-compressor-goose-shell >>>$/,/^# <<< token-compressor-goose-shell <<<$/d' "$rc_file"
            say "$rc_file: managed block removed (backup kept)"
        fi
    else
        say "$rc_file: no managed block"
    fi
    # also retire a stale unmanaged export pointing at our wrapper
    if grep -q "^export GOOSE_SHELL=.*token-compressor/scripts/rtk_shell_wrapper.sh" "$rc_file" 2>/dev/null; then
        if [ "$DRY_RUN" = 1 ]; then
            echo "[dry-run] strip unmanaged GOOSE_SHELL export from $rc_file"
        else
            cp -a "$rc_file" "$rc_file.bak-token-compressor-$(date +%Y%m%d-%H%M%S)"
            sed -i '/^export GOOSE_SHELL=.*token-compressor\/scripts\/rtk_shell_wrapper\.sh/d' "$rc_file"
            say "$rc_file: unmanaged GOOSE_SHELL export removed"
        fi
    fi
done

say "4/5 remove deployed payload $PLUGIN_DIR"
if [ -d "$PLUGIN_DIR" ]; then
    if [ "$DRY_RUN" = 1 ]; then
        echo "[dry-run] rm -rf $PLUGIN_DIR"
    else
        if [ "$PURGE" = 1 ]; then
            rm -rf "$PLUGIN_DIR"
            say "payload deleted (--purge)"
        else
            # Outside ~/.agents/plugins so goose never scans the retired payload.
            KEEP="$(goose_payload_backup token-compressor-uninstalled)"
            mkdir -p "$(dirname "$KEEP")" 2>/dev/null || true
            mv "$PLUGIN_DIR" "$KEEP"
            say "payload moved aside: $KEEP  (delete it to purge)"
        fi
    fi
else
    say "payload not present"
fi

say "5/5 drop cached capability probes"
run "rm -f '$RUNTIME_DIR'/.caps-* 2>/dev/null || true"

cat <<DONE

[token-compressor] goose adapter uninstalled.

Kept on purpose (shared with other agents / other token-compressor integrations):
  - the token-compressor and rtk binaries
  - $RUNTIME_DIR (stats.db, stash.db, logs, goose.env)
  - any custom provider JSON under $CONFIG_DIR/custom_providers/

If you pointed a provider's base_url at the schema proxy
(http://127.0.0.1:${TOKEN_COMPRESSOR_SCHEMA_PROXY_PORT:-8787}/...), set it back to the
direct upstream URL.

To disable without uninstalling, set enabled: false for the plugin path in
$CONFIG_DIR/config.yaml (or add "token-compressor" to disabledPlugins in
$CONFIG_DIR/settings.json).
DONE
