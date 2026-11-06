#!/usr/bin/env bash
# Copyright (c) KylinSoft Co., Ltd. 2026.All rights reserved.
# witty-token-compressor is licensed under MIT LICENSE.
# See LICENSE file for more details.
# This file was modified by KylinSoft Co., Ltd. on 2026-11-06.

# Detect whether goose and a usable token-compressor CLI are present, and report which
# token-compressor capabilities the goose adapter can actually light up.
#
# Contract (same shape as the other token-compressor adapters, so the adapter
# runner and manifest.json can treat goose uniformly):
#
#   {"installed": true, "version": "1.45.0", "path": "/usr/local/bin/goose", ...}
#   {"installed": false}
#
# Exit code is 0 either way — fail-open; activation is decided by capabilities.
#
# Environment:
#   GOOSE_BIN               override goose binary resolution
#   TOKEN_COMPRESSOR_BIN           override token-compressor binary resolution

set -uo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
# shellcheck source=./_common.sh
. "$SCRIPT_DIR/_common.sh"

emit() {  # emit <installed> [json-extra-fields]
    if command -v jq >/dev/null 2>&1; then
        jq -n "$@"
    else
        cat
    fi
}

GOOSE="$(goose_bin 2>/dev/null)" || GOOSE=""
if [ -z "$GOOSE" ]; then
    echo '{"installed": false, "reason": "goose binary not found"}'
    exit 0
fi

GOOSE_VERSION="$("$GOOSE" --version 2>/dev/null | grep -oE '[0-9]+\.[0-9]+\.[0-9]+' | head -1)"
[ -n "$GOOSE_VERSION" ] || GOOSE_VERSION="unknown"

TL="$(token_compressor_bin 2>/dev/null)" || TL=""
if [ -z "$TL" ]; then
    if command -v jq >/dev/null 2>&1; then
        jq -n --arg g "$GOOSE" --arg gv "$GOOSE_VERSION" \
          '{installed:true, version:$gv, path:$g, token_compressor_installed:false,
            note:"goose found but no token-compressor CLI; run install.sh to build/deploy it"}'
    else
        printf '{"installed": true, "version": "%s", "path": "%s", "token_compressor_installed": false}\n' \
            "$GOOSE_VERSION" "$GOOSE"
    fi
    exit 0
fi

CAPS="$(token_compressor_caps "$TL" 2>/dev/null)" || CAPS=""
TLV="$(token_compressor_version "$TL" 2>/dev/null)" || TLV="unknown"
RTK="$(rtk_bin 2>/dev/null)" || RTK=""
PLUGIN_DIR="$(goose_plugin_dir)"

has() { case " $CAPS " in *" $1 "*) echo true ;; *) echo false ;; esac; }

if command -v jq >/dev/null 2>&1; then
    jq -n \
        --arg g "$GOOSE" --arg gv "$GOOSE_VERSION" \
        --arg tl "$TL" --arg tlv "$TLV" --arg rtk "$RTK" \
        --arg pd "$PLUGIN_DIR" --arg caps "$CAPS" \
        --argjson plugin_deployed "$([ -f "$PLUGIN_DIR/plugin.json" ] && echo true || echo false)" \
        '{installed: true, version: $gv, path: $g,
          token_compressor_installed: true,
          token-compressor: {path: $tl, version: $tlv,
                      capabilities: ($caps|split(" ")|map(select(length>0)))},
          rtk: {installed: ($rtk|length>0), path: $rtk},
          plugin_dir: $pd, plugin_deployed: $plugin_deployed,
          gates: {
            schema_compression:  ($caps|test("compress_schema_batch")),
            response_compression:($caps|test("compress_response")),
            toon:                ($caps|test("compress_toon")),
            tool_ready_check:    ($caps|test("env_check_fix")),
            stats:               ($caps|test("stats_summary")),
            shell_rewrite:       ($caps|test("rtk_rewrite")),
            mcp_retrieve:        ($caps|test("\\bmcp\\b")),
            stash_markers:       ($caps|test("\\bstash\\b"))
          }}'
else
    printf '{"installed":true,"version":"%s","path":"%s","token-compressor":{"path":"%s","version":"%s","capabilities":"%s"},"rtk_installed":%s,"plugin_dir":"%s"}\n' \
        "$GOOSE_VERSION" "$GOOSE" "$TL" "$TLV" "$CAPS" \
        "$([ -n "$RTK" ] && echo true || echo false)" "$PLUGIN_DIR"
fi
exit 0
