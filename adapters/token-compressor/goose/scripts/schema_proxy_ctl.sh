#!/usr/bin/env bash
# Copyright (c) KylinSoft Co., Ltd. 2026.All rights reserved.
# witty-token-compressor is licensed under MIT LICENSE.
# See LICENSE file for more details.

# TokenCompressor goose adapter — SessionStart hook (2/2): schema-compression proxy.
#
# Usage: schema_proxy_ctl.sh {start|stop|status|caps}
#
# goose 1.45.x has no pre-model hook, so outgoing tool schemas cannot be
# rewritten from a hook. Instead a tiny loopback HTTP proxy sits between goose
# and the model endpoint and compresses the `tools` array of each request with
# `token-compressor schema-compress --batch`.
#
# "start" is wired to the SessionStart hook. It is idempotent (flock-guarded),
# fail-open, and never blocks the session; diagnostics go to stderr, which
# goose logs. The proxy binds 127.0.0.1 only.
#
# Overrides (also read from ~/.token-compressor/schema_proxy.env when present):
#   TOKEN_COMPRESSOR_SCHEMA_PROXY_DISABLE=1   do not start the proxy
#   TOKEN_COMPRESSOR_SCHEMA_PROXY_PORT        listen port (default 8787)
#   TOKEN_COMPRESSOR_SCHEMA_PROXY_UPSTREAM    upstream base URL (required by the proxy)
#   TOKEN_COMPRESSOR_SCHEMA_PROXY_AGENT_ID    agent id for schema-compress
# The token-compressor binary is resolved once here (see _common.sh) and handed to the
# proxy, so the proxy always compresses with the same build as the hooks and
# the GOOSE_SHELL wrapper.
set -uo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
# shellcheck source=./_common.sh
. "$SCRIPT_DIR/_common.sh"

ACTION="${1:-start}"
RUNTIME_DIR="$(token_compressor_data_dir)"
ENV_FILE="${RUNTIME_DIR}/schema_proxy.env"
PID_FILE="${RUNTIME_DIR}/schema_proxy.pid"
LOCK_FILE="${RUNTIME_DIR}/schema_proxy.lock"
LOG_FILE="${RUNTIME_DIR}/schema_proxy.log"

PORT="${TOKEN_COMPRESSOR_SCHEMA_PROXY_PORT:-8787}"
[ -f "$ENV_FILE" ] && . "$ENV_FILE" 2>/dev/null || true
PORT="${TOKEN_COMPRESSOR_SCHEMA_PROXY_PORT:-8787}"
HEALTH_URL="http://127.0.0.1:${PORT}/__token_compressor_health__"

# Pin the resolved binary for the proxy (env file may still override it).
if [ -z "${TOKEN_COMPRESSOR_SCHEMA_PROXY_TOKEN_COMPRESSOR_BIN:-}" ]; then
  _tb="$(token_compressor_bin 2>/dev/null)" && export TOKEN_COMPRESSOR_SCHEMA_PROXY_TOKEN_COMPRESSOR_BIN="$_tb"
fi

healthy() { curl -sf --max-time 2 "$HEALTH_URL" >/dev/null 2>&1; }

pid_alive() {
  [ -f "$PID_FILE" ] || return 1
  local pid; pid="$(cat "$PID_FILE" 2>/dev/null)"
  [ -n "$pid" ] && [ -d "/proc/${pid}" ]
}

wait_healthy() {
  local i=0
  while [ "$i" -lt 40 ]; do healthy && return 0; sleep 0.1; i=$((i + 1)); done
  return 1
}

do_start() {
  if [ "${TOKEN_COMPRESSOR_SCHEMA_PROXY_DISABLE:-}" = "1" ]; then
    printf '[token-compressor] schema proxy disabled (TOKEN_COMPRESSOR_SCHEMA_PROXY_DISABLE=1)\n' >&2
    return 0
  fi
  mkdir -p "$RUNTIME_DIR"
  healthy && return 0            # already running; stay quiet on every start

  if ! command -v python3 >/dev/null 2>&1; then
    printf '[token-compressor] schema proxy not started: python3 missing (schema compression off; everything else unaffected)\n' >&2
    return 0
  fi
  # The proxy needs schema-compress --batch (legacy alias: compress-schema);
  # without it there is nothing to do. The proxy resolves the spelling itself.
  if [ -n "${TOKEN_COMPRESSOR_SCHEMA_PROXY_TOKEN_COMPRESSOR_BIN:-}" ] &&
     ! token_compressor_has compress_schema_batch "${TOKEN_COMPRESSOR_SCHEMA_PROXY_TOKEN_COMPRESSOR_BIN}"; then
    printf '[token-compressor] schema proxy not started: %s lacks schema-compress --batch\n' \
      "${TOKEN_COMPRESSOR_SCHEMA_PROXY_TOKEN_COMPRESSOR_BIN}" >&2
    return 0
  fi

  (
    flock -n 9 || exit 0   # another session is starting it; wait_healthy below
    healthy && exit 0
    setsid nohup python3 "${SCRIPT_DIR}/schema_proxy.py" >>"$LOG_FILE" 2>&1 </dev/null &
    echo $! >"$PID_FILE"
  ) 9>"$LOCK_FILE"

  if wait_healthy; then
    printf '[token-compressor] schema proxy listening on http://127.0.0.1:%s (token-compressor=%s, v%s)\n' \
      "$PORT" "${TOKEN_COMPRESSOR_SCHEMA_PROXY_TOKEN_COMPRESSOR_BIN:-auto}" \
      "$(token_compressor_version "${TOKEN_COMPRESSOR_SCHEMA_PROXY_TOKEN_COMPRESSOR_BIN:-}" 2>/dev/null)" >&2
  else
    printf '[token-compressor] schema proxy failed to start; check %s\n' "$LOG_FILE" >&2
  fi
  return 0
}

do_stop() {
  if pid_alive; then
    kill "$(cat "$PID_FILE")" 2>/dev/null || true
    sleep 0.3
    pid_alive && kill -9 "$(cat "$PID_FILE")" 2>/dev/null || true
  fi
  rm -f "$PID_FILE"
  printf '[token-compressor] schema proxy stopped\n' >&2
  return 0
}

do_status() {
  if healthy; then
    curl -sf --max-time 2 "$HEALTH_URL" 2>/dev/null; printf '\n'
  elif pid_alive; then
    printf 'pidfile present but proxy not healthy (port %s)\n' "$PORT" >&2; return 1
  else
    printf 'schema proxy not running\n' >&2; return 1
  fi
}

case "$ACTION" in
  start) cat >/dev/null 2>&1 || true; do_start ;;   # drain hook stdin payload
  stop) do_stop ;;
  status) do_status ;;
  caps) token_compressor_report ;;
  *) printf 'usage: %s {start|stop|status|caps}\n' "$0" >&2; exit 2 ;;
esac
exit 0
