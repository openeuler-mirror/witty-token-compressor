#!/usr/bin/env bash
# Copyright (c) KylinSoft Co., Ltd. 2026.All rights reserved.
# witty-token-compressor is licensed under MIT LICENSE.
# See LICENSE file for more details.
# This file was modified by KylinSoft Co., Ltd. on 2026-11-06.

# Install the TokenCompressor plugin for goose.
#
# Deploys the adapter payload to ~/.agents/plugins/token-compressor, registers it in
# goose's config.yaml, wires GOOSE_SHELL, and lights up exactly those features
# the resolved token-compressor build actually supports (capability probe — see
# _common.sh). Idempotent: safe to re-run after upgrades; every mutation of an
# existing file is backed up first.
#
# Usage:
#   ./install.sh                       # full install (auto-detects everything)
#   ./install.sh --dry-run             # show what would change, touch nothing
#   ./install.sh --no-goose-shell      # skip the ~/.bashrc GOOSE_SHELL export
#   ./install.sh --no-mcp              # never register the retrieve MCP extension
#   ./install.sh --with-proxy-provider # also point a custom provider at the proxy
#   ./install.sh --token-compressor-bin PATH  # pin a specific token-compressor build
#
# Environment:
#   TOKEN_COMPRESSOR_INSTALL_PREFIX   install prefix (default ~/.local)
#   TOKEN_COMPRESSOR_SOURCE_DIR       source tree to build from if no binary is found
#   TOKEN_COMPRESSOR_SKIP_BUILD=1     do not attempt a cargo build
#   GOOSE_BIN / GOOSE_CONFIG_DIR / GOOSE_PLUGIN_DIR   path overrides
#   TOKEN_COMPRESSOR_PLUGIN_VERSION   version to stamp into plugin.json

set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
ADAPTER_DIR="$(cd "$SCRIPT_DIR/.." && pwd)"
# shellcheck source=./_common.sh
. "$SCRIPT_DIR/_common.sh"

PREFIX="${TOKEN_COMPRESSOR_INSTALL_PREFIX:-$HOME/.local}"
BINDIR="$PREFIX/bin"
DRY_RUN=0; WANT_GOOSE_SHELL=1; WANT_MCP=1; WANT_PROXY_PROVIDER=0; PINNED_BIN=""
PROXY_PORT="${TOKEN_COMPRESSOR_SCHEMA_PROXY_PORT:-8787}"

while [ $# -gt 0 ]; do
    case "$1" in
        --dry-run)              DRY_RUN=1 ;;
        --no-goose-shell)       WANT_GOOSE_SHELL=0 ;;
        --no-mcp)               WANT_MCP=0 ;;
        --with-proxy-provider)  WANT_PROXY_PROVIDER=1 ;;
        --token-compressor-bin)        PINNED_BIN="${2:-}"; shift ;;
        --token-compressor-bin=*)      PINNED_BIN="${1#*=}" ;;
        --non-interactive)      : ;;          # accepted for parity; we never prompt
        -h|--help)              sed -n '2,30p' "$0"; exit 0 ;;
        *) echo "[token-compressor] unknown option: $1" >&2; exit 2 ;;
    esac
    shift
done

say()  { printf '[token-compressor] %s\n' "$*"; }
run()  { if [ "$DRY_RUN" = 1 ]; then printf '[dry-run] %s\n' "$*"; else eval "$@"; fi; }
fail() { printf '[token-compressor] ERROR: %s\n' "$*" >&2; exit 1; }

PLUGIN_DIR="$(goose_plugin_dir)"
CONFIG_DIR="$(goose_config_dir)"

# ---------------------------------------------------------------------------
# Phase 0 — prerequisites
# ---------------------------------------------------------------------------
say "Phase 0: prerequisites"
GOOSE="$(goose_bin 2>/dev/null)" || GOOSE=""
if [ -z "$GOOSE" ]; then
    say "goose CLI not found — deploying the plugin payload only."
    say "Install goose, then re-run: $SCRIPT_DIR/install.sh"
else
    say "goose: $GOOSE ($("$GOOSE" --version 2>/dev/null | grep -oE '[0-9]+\.[0-9]+\.[0-9]+' | head -1))"
fi
command -v python3 >/dev/null 2>&1 || say "WARNING: python3 missing — the schema-compression proxy will not start (other legs unaffected)"
command -v jq      >/dev/null 2>&1 || say "WARNING: jq missing — env-check reporting degrades to raw JSON"

# ---------------------------------------------------------------------------
# Phase 1 — token-compressor binary (resolve, else build from source)
# ---------------------------------------------------------------------------
say "Phase 1: token-compressor binary"
if [ -n "$PINNED_BIN" ]; then
    case "$PINNED_BIN" in \~*) PINNED_BIN="${PINNED_BIN/#\~/$HOME}" ;; esac
    { command -v "$PINNED_BIN" >/dev/null 2>&1 || [ -x "$PINNED_BIN" ]; } \
        || fail "--token-compressor-bin not executable: $PINNED_BIN"
    export TOKEN_COMPRESSOR_BIN="$(command -v "$PINNED_BIN" 2>/dev/null || printf '%s' "$PINNED_BIN")"
fi

TL="$(token_compressor_bin 2>/dev/null)" || TL=""
if [ -z "$TL" ]; then
    if [ "${TOKEN_COMPRESSOR_SKIP_BUILD:-0}" = "1" ]; then
        fail "no token-compressor binary and TOKEN_COMPRESSOR_SKIP_BUILD=1"
    fi
    SRCDIR="${TOKEN_COMPRESSOR_SOURCE_DIR:-}"
    if [ -z "$SRCDIR" ]; then
        # adapters/token-compressor/goose/scripts -> repo root is 4 levels up
        SRCDIR="$(cd "$SCRIPT_DIR/../../../.." 2>/dev/null && pwd || true)"
    fi
    [ -f "$SRCDIR/Cargo.toml" ] || fail "no token-compressor binary and no source tree at ${SRCDIR:-<none>}"
    say "building token-compressor from source: $SRCDIR"
    run "cd '$SRCDIR' && cargo build --release -p token-compressor-cli 2>&1 | tail -3"
    [ "$DRY_RUN" = 1 ] || {
        mkdir -p "$BINDIR"
        install -m755 "$SRCDIR/target/release/token-compressor" "$BINDIR/token-compressor"
    }
    TL="$BINDIR/token-compressor"
    export TOKEN_COMPRESSOR_BIN="$TL"
fi

TLV="$(token_compressor_version "$TL" 2>/dev/null || echo unknown)"
CAPS="$(token_compressor_caps "$TL" 2>/dev/null || true)"
say "binary: $TL (v$TLV)"
say "capabilities: ${CAPS:-<none detected>}"

RTK="$(rtk_bin 2>/dev/null)" || RTK=""
if [ -z "$RTK" ]; then
    say "WARNING: rtk not found — the shell-rewrite leg stays off; compression still works"
else
    say "rtk: $RTK ($("$RTK" --version 2>/dev/null | head -1))"
fi

# ---------------------------------------------------------------------------
# Phase 2 — deploy the plugin payload
# ---------------------------------------------------------------------------
say "Phase 2: deploy plugin payload -> $PLUGIN_DIR"
VERSION="${TOKEN_COMPRESSOR_PLUGIN_VERSION:-$TLV}"
[ "$VERSION" = "unknown" ] && VERSION="0.0.0"

# Backups go to ~/.token-compressor/goose-plugin-backups, NOT next to the plugin:
# goose scans every directory under ~/.agents/plugins for skills and hooks, so a
# sibling `token-compressor.bak-*` would be loaded as a second plugin and can shadow the
# real skill (observed: `goose skills list` resolved retrieve -> the .bak copy).
if [ -d "$PLUGIN_DIR" ] && [ "$DRY_RUN" = 0 ]; then
    BAK="$(goose_payload_backup token-compressor)"
    cp -a "$PLUGIN_DIR" "$BAK"
    say "existing plugin backed up: $BAK"
fi
# Migrate any legacy in-dir backups left by older versions of this installer.
if [ "$DRY_RUN" = 0 ]; then
    for legacy in "${PLUGIN_DIR}".bak-* "${PLUGIN_DIR}".uninstalled-*; do
        [ -d "$legacy" ] || continue
        dest="$(goose_backup_dir)/$(basename "$legacy")"
        mkdir -p "$(goose_backup_dir)" 2>/dev/null || true
        mv "$legacy" "$dest" 2>/dev/null \
            && say "moved stale in-plugins-dir backup out of goose's scan path: $dest"
    done
fi
run "mkdir -p '$PLUGIN_DIR/hooks' '$PLUGIN_DIR/scripts' '$PLUGIN_DIR/skills/retrieve'"

# 2a. manifest, stamped with the resolved version
if [ "$DRY_RUN" = 1 ]; then
    echo "[dry-run] write $PLUGIN_DIR/plugin.json (version=$VERSION)"
else
    sed "s/@VERSION@/$VERSION/g" "$ADAPTER_DIR/plugin.json.in" > "$PLUGIN_DIR/plugin.json"
    say "plugin.json (version $VERSION)"
fi

# 2b. hooks — hook points are part of the adapter contract; deployed verbatim
run "install -m644 '$ADAPTER_DIR/hooks/hooks.json' '$PLUGIN_DIR/hooks/hooks.json'"

# 2c. runtime scripts (+ the shared resolver the hooks source)
for f in _common.sh session_start_env_check.sh session_end_stats.sh \
         schema_proxy_ctl.sh schema_proxy.py rtk_shell_wrapper.sh token-compressor-caps; do
    run "install -m755 '$SCRIPT_DIR/$f' '$PLUGIN_DIR/scripts/$f'"
done

# 2d. skill — variant chosen by the capability probe, so a lossless build never
#     pays context tokens for retrieve instructions it can never use.
if printf '%s' " $CAPS " | grep -q ' stash ' && [ -f "$ADAPTER_DIR/skills/retrieve/SKILL.stash.md" ]; then
    SKILL_SRC="$ADAPTER_DIR/skills/retrieve/SKILL.stash.md"
    say "skill: stash/retrieve variant (build can emit <<token-compressor:HASH>> markers)"
else
    SKILL_SRC="$ADAPTER_DIR/skills/retrieve/SKILL.md"
    say "skill: lossless variant (build never truncates -> no markers to retrieve)"
fi
run "install -m644 '$SKILL_SRC' '$PLUGIN_DIR/skills/retrieve/SKILL.md'"

# 2e. docs + hygiene: ship the adapter README next to the payload, and drop any
#     stale bytecode left behind by an older deploy (schema_proxy.py is re-copied).
[ -f "$ADAPTER_DIR/README.md" ] && run "install -m644 '$ADAPTER_DIR/README.md' '$PLUGIN_DIR/README.md'"
run "rm -rf '$PLUGIN_DIR/scripts/__pycache__'"

# ---------------------------------------------------------------------------
# Phase 3 — register with goose
# ---------------------------------------------------------------------------
say "Phase 3: register in $CONFIG_DIR/config.yaml"
if [ ! -d "$CONFIG_DIR" ]; then
    say "config dir absent — creating $CONFIG_DIR"
    run "mkdir -p '$CONFIG_DIR'"
fi
run "python3 '$SCRIPT_DIR/_goose_config.py' enable-plugin '$PLUGIN_DIR'"

# 3a. MCP retrieve extension — only when a stash-capable build can serve it.
#     A registered-but-broken extension makes goose spawn a failing process on
#     every session, so when no capable build exists we actively remove it.
# Look for any build that can serve retrieve, so the leg survives a lossless
# default (e.g. v1 compresses, v0 serves retrieve). Shared resolver: the same
# answer is what `token-compressor-caps` reports, so the two never disagree.
MCP_BIN=""
if [ "$WANT_MCP" = 1 ]; then
    MCP_BIN="$(token_compressor_mcp_bin 2>/dev/null)" || MCP_BIN=""
    if [ -n "$MCP_BIN" ] && [ "$MCP_BIN" != "$TL" ]; then
        say "retrieve leg: using $MCP_BIN (the default build has no \`mcp serve\`)"
    fi
fi

if [ -n "$MCP_BIN" ]; then
    run "python3 '$SCRIPT_DIR/_goose_config.py' set-extension token-compressor '$MCP_BIN' mcp serve --env TOKEN_COMPRESSOR_AGENT_ID=goose"
    say "MCP retrieve extension: ENABLED (tool: token_compressor__token_compressor_retrieve)"
else
    run "python3 '$SCRIPT_DIR/_goose_config.py' remove-extension token-compressor"
    say "MCP retrieve extension: not registered (no stash-capable build; nothing to retrieve)"
fi

# ---------------------------------------------------------------------------
# Phase 4 — GOOSE_SHELL (the rewrite + response-compression leg)
# ---------------------------------------------------------------------------
if [ "$WANT_GOOSE_SHELL" = 1 ]; then
    say "Phase 4: GOOSE_SHELL"
    WRAPPER="$PLUGIN_DIR/scripts/rtk_shell_wrapper.sh"
    for rc_file in "$HOME/.bashrc" "$HOME/.zshrc"; do
        [ -f "$rc_file" ] || continue
        if grep -q '>>> token-compressor-goose-shell >>>' "$rc_file" 2>/dev/null; then
            say "$rc_file: managed block already present"
            continue
        fi
        # Retire a stale hand-added export pointing at the same wrapper, so the
        # managed block becomes the single source of truth.
        if [ "$DRY_RUN" = 0 ] && grep -q '^export GOOSE_SHELL=' "$rc_file" 2>/dev/null; then
            cp -a "$rc_file" "$rc_file.bak-token-compressor-$(date +%Y%m%d-%H%M%S)"
            sed -i '/^export GOOSE_SHELL=/d' "$rc_file"
            say "$rc_file: replaced unmanaged GOOSE_SHELL export (backup kept)"
        fi
        if [ "$DRY_RUN" = 1 ]; then
            echo "[dry-run] append managed GOOSE_SHELL block to $rc_file"
        else
            cat >> "$rc_file" <<RCEOF

# >>> token-compressor-goose-shell >>>
# Route goose's developer shell through the token-compressor wrapper so shell commands
# are rewritten (rtk) and their stdout compressed (response-compress + TOON).
# goose hooks are observation-only and cannot rewrite tool I/O; GOOSE_SHELL can.
# Managed by the token-compressor goose adapter — edit ~/.token-compressor/goose.env instead.
export GOOSE_SHELL="$WRAPPER"
# <<< token-compressor-goose-shell <<<
RCEOF
            say "$rc_file: GOOSE_SHELL -> $WRAPPER"
        fi
    done
else
    say "Phase 4: skipped (--no-goose-shell)"
fi

# ---------------------------------------------------------------------------
# Phase 5 — optional: point a provider at the schema-compression proxy
# ---------------------------------------------------------------------------
if [ "$WANT_PROXY_PROVIDER" = 1 ]; then
    say "Phase 5: proxy provider"
    say "goose has no pre-model hook, so schema compression needs the provider's"
    say "base_url pointed at the loopback proxy: http://127.0.0.1:$PROXY_PORT/<upstream path>"
    say "Edit \$GOOSE_CONFIG_DIR/custom_providers/<name>.json -> \"base_url\", or add a"
    say "dedicated provider. Not modified automatically (it reroutes model traffic)."
    say "Template: $ADAPTER_DIR/config/provider-proxy.json"
fi

# ---------------------------------------------------------------------------
# Phase 6 — verify
# ---------------------------------------------------------------------------
say "Phase 6: verify"
if [ "$DRY_RUN" = 0 ]; then
    for f in plugin.json hooks/hooks.json scripts/rtk_shell_wrapper.sh \
             scripts/schema_proxy.py scripts/_common.sh skills/retrieve/SKILL.md; do
        [ -f "$PLUGIN_DIR/$f" ] || fail "missing after install: $PLUGIN_DIR/$f"
    done
    python3 -c "import json;json.load(open('$PLUGIN_DIR/plugin.json'))" 2>/dev/null \
        || fail "plugin.json is not valid JSON"
    python3 -c "import json;json.load(open('$PLUGIN_DIR/hooks/hooks.json'))" 2>/dev/null \
        || fail "hooks/hooks.json is not valid JSON"
    bash -n "$PLUGIN_DIR/scripts/rtk_shell_wrapper.sh" || fail "wrapper failed syntax check"
    say "payload verified"
    # Hook smoke test: both SessionStart hooks + SessionEnd must exit 0 fast.
    for h in session_start_env_check.sh "schema_proxy_ctl.sh start" session_end_stats.sh; do
        # shellcheck disable=SC2086
        if echo '{}' | timeout 25 "$PLUGIN_DIR/scripts/"$h >/dev/null 2>&1; then
            say "hook ok: $h"
        else
            say "WARNING: hook returned non-zero: $h (fail-open; session unaffected)"
        fi
    done
    if [ -n "$GOOSE" ]; then
        say "goose skills list (token-compressor entries):"
        timeout 60 "$GOOSE" skills list 2>/dev/null | grep -iE 'retrieve|token-compressor' | sed 's/^/    /' || true
    fi
fi

cat <<DONE

[token-compressor] goose adapter installed.

  plugin dir   : $PLUGIN_DIR
  token-compressor    : $TL (v$TLV)
  capabilities : ${CAPS:-<none>}
  hook points  : SessionStart(env-check), SessionStart(schema-proxy), SessionEnd(stats)

Next steps:
  1. Start a NEW shell (or: export GOOSE_SHELL="$PLUGIN_DIR/scripts/rtk_shell_wrapper.sh")
     so goose inherits GOOSE_SHELL. Verify:  echo "\$GOOSE_SHELL"
  2. Schema compression needs the provider base_url pointed at the proxy
     (http://127.0.0.1:$PROXY_PORT/...). See $ADAPTER_DIR/README.md.
  3. Inspect what is active:  $PLUGIN_DIR/scripts/token-compressor-caps
  4. Watch the savings:      $TL stats summary
DONE
