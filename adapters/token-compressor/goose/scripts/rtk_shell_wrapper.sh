#!/usr/bin/env bash
# Copyright (c) KylinSoft Co., Ltd. 2026.All rights reserved.
# witty-token-compressor is licensed under MIT LICENSE.
# See LICENSE file for more details.

# GOOSE_SHELL wrapper for the token-compressor goose adapter.
#
# ---------------------------------------------------------------------------
# WHY A SHELL WRAPPER (and not a hook)
# ---------------------------------------------------------------------------
# goose hooks are *observation-only*: only PreToolUse may block a call, and no
# hook can rewrite a tool's input or its output. Both token-compressor optimizations
# need rewriting, so they are implemented here instead. goose spawns this
# script exactly like a shell — `wrapper -c "<command>"` — via the GOOSE_SHELL
# environment variable, which puts us on both sides of the exchange:
#
#   1. INPUT   — ask `rtk rewrite` for the token-saving equivalent command.
#   2. OUTPUT  — run large stdout through `token-compressor response-compress`, then
#                offer the result to `token-compressor toon` (parity with the
#                opencode plugin's TOON stage); whichever is shortest wins.
#   3. ATTRIBUTION — after a successful rewrite, write
#                ~/.token-compressor/.rewrite-context so the rewrite stats row rtk
#                records is attributed to agent "goose".
#
# ---------------------------------------------------------------------------
# WHAT THE OUTPUT STAGE DOES — depends on the installed token-compressor build
# ---------------------------------------------------------------------------
# The adapter probes capabilities (see _common.sh) rather than assuming a
# version, because the two builds behave differently *by design*:
#
#   v1 (lossless)  response-compress applies semantics-preserving hard rules
#                  only — it strips nulls/empty strings/empty arrays and NEVER
#                  truncates. Tool-result semantics are therefore unchanged and
#                  nothing needs recovering. Measured on a 58 KB shell payload:
#                  58289 -> 37497 B (-36 %).
#
#   v0 (reversible) response-compress also truncates arrays/strings and
#                  *stashes* the dropped content, leaving `<<token-compressor:HASH>>`
#                  markers recoverable via `token-compressor retrieve` / the
#                  `token_compressor_retrieve` MCP tool. Same payload:
#                  58289 -> 9801 B (-83 %).
#
# This wrapper is correct for both: it simply keeps whichever candidate is
# smaller. Only the *log wording* differs, and the retrieve skill/MCP leg is
# enabled by install.sh solely when the probe finds `stash`+`mcp`.
#
# ---------------------------------------------------------------------------
# STREAMING DESIGN
# ---------------------------------------------------------------------------
# The payload never passes through a Bash variable. The wrapped command's
# stdout is spooled to a temp file, its size is pre-checked with stat, and only
# when it falls inside [MIN_COMPRESS_BYTES, MAX_COMPRESS_BYTES] is it handed to
# token-compressor via pipe redirection (`< file`). Each stage writes to its own temp
# file and stages are compared by stat size, so the compressor only ever
# receives bounded data (<= 5 MB by default) and large outputs never get copied
# into shell memory. The winner is streamed back with `cat`.
#
# ---------------------------------------------------------------------------
# EXIT-CODE PROTOCOLS
# ---------------------------------------------------------------------------
# rtk rewrite (rtk rewrite_cmd.rs):
#   0 = rewrite available (Allow) ; 1 = no RTK equivalent (passthrough) ;
#   2 = deny rule (refuse)        ; 3 = Ask/Default (valid rewrite, usable).
# token-compressor response-compress:  0 = compressed (or original echoed when there
#                                   was nothing to save) ; 2 = not JSON.
# token-compressor toon:               0 = encoded to TOON ; 2 = not JSON (skip).
# (Subcommand names are resolved per build — older builds only know the legacy
#  aliases `compress-response` / `compress-toon`; see _common.sh::token_compressor_subcmd.)
#
# Fail-open by design: if rtk/token-compressor is missing, times out, or errors, the
# original command/output is used unchanged. The wrapped command's exit code and
# stderr are ALWAYS preserved.
#
# NOTE ON THE HOT PATH: this script runs once per developer-shell command, so it
# deliberately does only binary *resolution* (a `command -v`), never a live
# capability probe. Probing is cached elsewhere and used by install.sh/hooks;
# the subcommand-name lookup below reads that same cache and happens only inside
# the size gate, i.e. never for the common small-output command.

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" 2>/dev/null && pwd)"
if [ -n "${SCRIPT_DIR:-}" ] && [ -f "$SCRIPT_DIR/_common.sh" ]; then
    # shellcheck source=./_common.sh
    . "$SCRIPT_DIR/_common.sh"
    _tl_resolved="$(token_compressor_bin 2>/dev/null)" || _tl_resolved=""
    _rtk_resolved="$(rtk_bin 2>/dev/null)" || _rtk_resolved=""
else
    _tl_resolved=""; _rtk_resolved=""
fi

RTK_BIN="${RTK_BIN:-${_rtk_resolved:-rtk}}"
TOKEN_COMPRESSOR_BIN="${TOKEN_COMPRESSOR_BIN:-${_tl_resolved:-token-compressor}}"
AGENT_ID="${TOKEN_COMPRESSOR_AGENT_ID:-goose}"
LOG="${TOKEN_COMPRESSOR_GOOSE_REWRITE_LOG:-$HOME/.token-compressor/goose_shell_rewrite.log}"
REAL_SHELL="${TOKEN_COMPRESSOR_REAL_SHELL:-bash}"
MIN_COMPRESS_BYTES="${TOKEN_COMPRESSOR_COMPRESS_MIN_BYTES:-1536}"
# Upper bound of the size gate: anything above this never enters the pipe.
MAX_COMPRESS_BYTES="${TOKEN_COMPRESSOR_COMPRESS_MAX_BYTES:-5242880}"
COMPRESS_TIMEOUT="${TOKEN_COMPRESSOR_COMPRESS_TIMEOUT:-5}"
REWRITE_TIMEOUT="${TOKEN_COMPRESSOR_REWRITE_TIMEOUT:-2}"

# --- file-size pre-check via stat (content is never read) -------------------
file_size() { stat -c %s "$1" 2>/dev/null || wc -c <"$1"; }

log_line() { printf '%s | %s\n' "$(date -Is)" "$1" >>"$LOG" 2>/dev/null || true; }

# --- split argv: everything before/after the command that follows -c --------
pre_args=(); cmd=""; post_args=(); seen_c=0
for arg in "$@"; do
    if [ "$seen_c" -eq 0 ] && [ "$arg" = "-c" ]; then pre_args+=("$arg"); seen_c=1; continue; fi
    if [ "$seen_c" -eq 1 ] && [ -z "$cmd" ]; then cmd="$arg"; continue; fi
    if [ "$seen_c" -eq 0 ]; then pre_args+=("$arg"); else post_args+=("$arg"); fi
done

# No -c command (interactive use, scripts, ...) -> pass through untouched.
if [ -z "$cmd" ]; then
    exec "$REAL_SHELL" "$@"
fi

# --- ask rtk for a rewrite (bounded, fail-open) -----------------------------
rewritten=""; rc=1
if command -v "$RTK_BIN" >/dev/null 2>&1; then
    rewritten="$(timeout "$REWRITE_TIMEOUT" "$RTK_BIN" rewrite "$cmd" 2>/dev/null)"
    rc=$?
fi

final_cmd="$cmd"
case "$rc" in
    2)
        log_line "DENY: $cmd"
        echo "[token-compressor/goose-shell] command blocked by RTK deny rule: $cmd" >&2
        exit 126
        ;;
    0|3)
        if [ -n "$rewritten" ] && [ "$rewritten" != "$cmd" ]; then
            log_line "REWRITE: $cmd -> $rewritten"
            final_cmd="$rewritten"
            # Attribution bridge:
            # when the rewritten command executes below, rtk records the
            # rewrite-command stats row and reads ~/.token-compressor/.rewrite-context
            # (3 lines: agent/session/tool_use_id) for attribution. goose's
            # GOOSE_SHELL layer has no session/tool identifiers, so those lines
            # stay empty. Fail-open: ignore any write error.
            tl_dir="$(token_compressor_data_dir 2>/dev/null || echo "$HOME/.token-compressor")"
            if mkdir -p "$tl_dir" 2>/dev/null; then
                ctx_tmp="$(mktemp "$tl_dir/.rewrite-context.XXXXXX" 2>/dev/null)" && {
                    printf '%s\n\n\n' "$AGENT_ID" >"$ctx_tmp"
                    chmod 600 "$ctx_tmp" 2>/dev/null
                    mv -f "$ctx_tmp" "$tl_dir/.rewrite-context" 2>/dev/null
                }
            fi
        fi
        ;;
esac

# --- only spool through temp files when compression is even possible --------
if [ "${TOKEN_COMPRESSOR_COMPRESS_DISABLE:-0}" = "1" ] || ! command -v "$TOKEN_COMPRESSOR_BIN" >/dev/null 2>&1; then
    exec "$REAL_SHELL" "${pre_args[@]}" "$final_cmd" "${post_args[@]}"
fi

out_file="$(mktemp)" && err_file="$(mktemp)" || {
    exec "$REAL_SHELL" "${pre_args[@]}" "$final_cmd" "${post_args[@]}"
}
comp_file=""; toon_file=""
trap 'rm -f "$out_file" "$err_file" "$comp_file" "$toon_file"' EXIT

"$REAL_SHELL" "${pre_args[@]}" "$final_cmd" "${post_args[@]}" >"$out_file" 2>"$err_file"
exit_code=$?

# --- size pre-check (stat): only outputs within [MIN, MAX] enter the pipe ---
out_bytes=$(file_size "$out_file")
best_file="$out_file"
best_bytes="$out_bytes"

if [ "$out_bytes" -ge "$MIN_COMPRESS_BYTES" ] && [ "$out_bytes" -le "$MAX_COMPRESS_BYTES" ]; then
    # Skip binary output: NUL bytes within the first 512 bytes.
    if ! head -c 512 "$out_file" | od -An -c | grep -q '\\0'; then
        # Resolve which spelling of the compression subcommands THIS build
        # accepts: canonical (`response-compress` / `toon`) when present, the
        # one-release legacy alias (`compress-response` / `compress-toon`)
        # otherwise. Reads the cached capability probe; when the cache/helper is
        # unavailable we keep the legacy spelling, which every shipped build
        # still accepts as a visible alias.
        SUB_RESPONSE="compress-response"; SUB_TOON="compress-toon"
        if command -v token_compressor_subcmd >/dev/null 2>&1; then
            _n="$(token_compressor_subcmd response "$TOKEN_COMPRESSOR_BIN" 2>/dev/null)" && [ -n "$_n" ] && SUB_RESPONSE="$_n"
            _n="$(token_compressor_subcmd toon "$TOKEN_COMPRESSOR_BIN" 2>/dev/null)"     && [ -n "$_n" ] && SUB_TOON="$_n"
        fi
        # Stage 1 — response compression (JSON in -> shorter JSON out).
        # Payload streams file -> pipe -> token-compressor -> pipe -> file; it never
        # lands in a Bash variable.
        comp_file="$(mktemp)" || comp_file=""
        if [ -n "$comp_file" ] &&
            timeout "$COMPRESS_TIMEOUT" "$TOKEN_COMPRESSOR_BIN" "$SUB_RESPONSE" --agent-id "$AGENT_ID" \
                <"$out_file" >"$comp_file" 2>/dev/null; then
            comp_bytes=$(file_size "$comp_file")
            if [ -s "$comp_file" ] && [ "$comp_bytes" -lt "$best_bytes" ]; then
                log_line "COMPRESS: $cmd (${out_bytes}B -> ${comp_bytes}B)"
                best_file="$comp_file"; best_bytes="$comp_bytes"
            fi
        fi
        # Stage 2 — TOON encoding, kept only if strictly shorter. One
        # deliberate extension over the opencode plugin: opencode skips TOON
        # when response-compress found no savings, but uniform JSON tables are
        # exactly TOON's strength, so TOON is still tried on the original
        # output — which falls out naturally because best_file is still
        # out_file at that point. TOKEN_COMPRESSOR_TOON_DISABLE=1 keeps stage 1 only.
        if [ "${TOKEN_COMPRESSOR_TOON_DISABLE:-0}" != "1" ]; then
            toon_file="$(mktemp)" || toon_file=""
            if [ -n "$toon_file" ] &&
                timeout "$COMPRESS_TIMEOUT" "$TOKEN_COMPRESSOR_BIN" "$SUB_TOON" --agent-id "$AGENT_ID" \
                    <"$best_file" >"$toon_file" 2>/dev/null; then
                toon_bytes=$(file_size "$toon_file")
                if [ -s "$toon_file" ] && [ "$toon_bytes" -lt "$best_bytes" ]; then
                    log_line "TOON: $cmd (${best_bytes}B -> ${toon_bytes}B)"
                    best_file="$toon_file"; best_bytes="$toon_bytes"
                fi
            fi
        fi
    fi
fi

# --- stream the result back out (cat: nothing buffered in variables) --------
cat "$err_file" >&2
cat "$best_file"
exit "$exit_code"
