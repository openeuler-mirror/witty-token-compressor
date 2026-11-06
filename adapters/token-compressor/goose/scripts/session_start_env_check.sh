#!/usr/bin/env bash
# Copyright (c) KylinSoft Co., Ltd. 2026.All rights reserved.
# witty-token-compressor is licensed under MIT LICENSE.
# See LICENSE file for more details.

# TokenCompressor goose adapter — SessionStart hook (1/2): Tool-Ready environment check.
#
# Implements the Tool-Ready Lookup -> Check -> Fix cycle so missing
# token-compressor/rtk dependencies get auto-fixed before the session's first tool call.
#
# ---------------------------------------------------------------------------
# TIMING CONSTRAINT (measured, not assumed)
# ---------------------------------------------------------------------------
# hooks.json gives this hook a 20 s budget. On this component:
#     token-compressor env-check --all --json          ~25 ms   (read-only lookup)
#     token-compressor env-check --all --fix --json    ~45 s    (tries to install
#                                                        docker/uv etc.)
# A synchronous --fix therefore ALWAYS gets killed by goose's timeout and the
# report is lost. So the two phases are split:
#
#   phase 1 (sync, <1 s)  read-only `env-check --all --json`, reported to
#                         stderr where goose logs it -> the model/operator sees
#                         tool readiness immediately;
#   phase 2 (async)       `--fix` detached via setsid+nohup under its own
#                         `timeout`, logging to ~/.token-compressor/env_fix.log. The
#                         repaired environment benefits subsequent sessions and
#                         long-lived shells, and goose is never blocked.
#
# goose hooks are observation-only, so nothing here can or should block session
# start. Every path fails open (exit 0).
set -uo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
# shellcheck source=./_common.sh
. "$SCRIPT_DIR/_common.sh"

RUNTIME_DIR="$(token_compressor_data_dir)"
FIX_LOG="$RUNTIME_DIR/env_fix.log"
# phase-1 budget: stay far below the 20 s hook timeout.
CHECK_TIMEOUT="${TOKEN_COMPRESSOR_ENV_CHECK_TIMEOUT:-10}"
# phase-2 budget: detached, so it may be generous.
FIX_TIMEOUT="${TOKEN_COMPRESSOR_ENV_FIX_TIMEOUT:-180}"

TOKEN_COMPRESSOR_BIN="$(token_compressor_bin 2>/dev/null)" || TOKEN_COMPRESSOR_BIN=""
[ -n "$TOKEN_COMPRESSOR_BIN" ] || exit 0          # fail-open: no binary, no check

cat >/dev/null 2>&1 || true                # drain hook stdin payload

# ---- phase 1: fast read-only check ----------------------------------------
report="$(timeout "$CHECK_TIMEOUT" "$TOKEN_COMPRESSOR_BIN" env-check --all --json 2>/dev/null)" || report=""
ver="$(token_compressor_version "$TOKEN_COMPRESSOR_BIN")"

if [ -z "$report" ]; then
  printf '[token-compressor] env-check (v%s): no report (timed out or unsupported) — continuing\n' "$ver" >&2
  exit 0
fi

not_ready="$(printf '%s\n' "$report" \
  | jq -r 'select(.status != "READY" and .status != "UNKNOWN")
           | "\(.tool): \(.status)\(if .missing then " (missing: \(.missing|join(", ")))" else "" end)"' \
  2>/dev/null)"

if [ -z "$not_ready" ]; then
  printf '[token-compressor] env-check (v%s): all tools READY\n' "$ver" >&2
  exit 0
fi

printf '[token-compressor] env-check (v%s): tools not ready:\n%s\n' "$ver" "$not_ready" >&2

# ---- phase 2: detached auto-fix (never blocks the session) -----------------
if ! token_compressor_has env_check_fix "$TOKEN_COMPRESSOR_BIN"; then
  printf '[token-compressor] env-check: this build has no --fix; skipping auto-repair\n' >&2
  exit 0
fi
# Don't pile up concurrent fixes: one detached repair at a time.
mkdir -p "$RUNTIME_DIR" 2>/dev/null || exit 0
fix_lock="$RUNTIME_DIR/env_fix.lock"
# setsid+nohup fully detach the repair from goose's hook process group, so it
# survives the hook's exit (and goose's 20 s timeout kill) instead of being
# reaped with the parent. flock keeps it to one concurrent repair.
if command -v flock >/dev/null 2>&1 && command -v setsid >/dev/null 2>&1; then
  setsid nohup bash -c '
      exec 9>"$1"
      flock -n 9 || exit 0
      {
        printf "=== %s env-check --fix (detached) ===\n" "$(date -Is)"
        timeout "$2" "$3" env-check --all --fix --json 2>&1
        printf "=== exit %s ===\n" "$?"
      } >>"$4" 2>&1
    ' _ "$fix_lock" "$FIX_TIMEOUT" "$TOKEN_COMPRESSOR_BIN" "$FIX_LOG" \
    >/dev/null 2>&1 </dev/null &
else
  setsid nohup bash -c 'timeout "$1" "$2" env-check --all --fix --json >>"$3" 2>&1' _ \
    "$FIX_TIMEOUT" "$TOKEN_COMPRESSOR_BIN" "$FIX_LOG" >/dev/null 2>&1 </dev/null &
fi
disown 2>/dev/null || true
printf '[token-compressor] env-check: auto-fix running in background (log: %s)\n' "$FIX_LOG" >&2
exit 0
