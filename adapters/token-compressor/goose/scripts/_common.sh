#!/usr/bin/env bash
# _common.sh — shared helpers for the token-compressor **goose** adapter.
#
# Source this from the hook scripts, the GOOSE_SHELL wrapper and the
# install/detect/uninstall scripts:
#
#     SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
#     source "$SCRIPT_DIR/_common.sh"
#
# ---------------------------------------------------------------------------
# WHY THIS FILE EXISTS — version-agnostic capability model
# ---------------------------------------------------------------------------
# The token-compressor CLI ships in two flavours on a typical machine:
#
#   v0 (anolisa official, e.g. 0.7.4) — lossy-but-reversible compression.
#        `compress-response` truncates arrays/strings and *stashes* the dropped
#        content, leaving `<<token-compressor:HASH>>` markers. It also provides
#        `retrieve` and `mcp serve` so an agent can recover stashed payloads.
#
#   v1 (self-built, e.g. 0.7.1)       — semantics-preserving hard rules only.
#        It strips nulls/empties and NEVER truncates, so nothing is stashed and
#        no marker can ever appear. Consequently `retrieve`/`mcp` do not exist
#        in the v1 CLI at all (verified: 0 hits for mcp/retrieve/stash in
#        crates/**/*.rs).
#
# Hard-coding either flavour makes the adapter brittle. Instead every optional
# feature is gated on a *capability probe* of the binary that is actually going
# to be used. Adding a future token-compressor release therefore requires no change
# here: new subcommands are discovered, absent ones degrade gracefully.
#
# Capability names used across the adapter:
#   compress_response  compress_toon  compress_schema_batch
#   env_check_fix      stats_summary  rtk_rewrite
#   stash              retrieve       mcp
#
# The blob also carries the resolved subcommand *names* for the compression
# legs (`sub_schema=` / `sub_response=` / `sub_toon=`) — read them with
# token_compressor_subcmd(), because the canonical and legacy spellings coexist
# across builds (see the NAME resolution block in token_compressor_caps).
#
# Probes are cached under $TOKEN_COMPRESSOR_DATA_DIR keyed by (path,size,mtime) so the
# per-command GOOSE_SHELL hot path costs a stat, not a subprocess.

# ---- runtime dirs ----------------------------------------------------------
token_compressor_data_dir() {
    printf '%s\n' "${TOKEN_COMPRESSOR_DATA_DIR:-$HOME/.token-compressor}"
}

# Where payload backups live. MUST be outside goose's plugin scan directory
# ($GOOSE_PLUGIN_DIR, default ~/.agents/plugins): goose walks every sibling
# directory looking for skills/hooks, so a `token-compressor.bak-<ts>` left next to the
# live plugin gets scanned too and can shadow the real skill.
goose_backup_dir() {
    printf '%s\n' "$(token_compressor_data_dir)/goose-plugin-backups"
}

# goose_payload_backup <suffix> -> a fresh, non-colliding backup path
goose_payload_backup() {
    local d ts
    d="$(goose_backup_dir)"; ts="$(date +%Y%m%d-%H%M%S)"
    mkdir -p "$d" 2>/dev/null || true
    printf '%s\n' "$d/${1:-token-compressor}-$ts"
}

# ---- binary resolution ----------------------------------------------------
# Resolution order (first hit wins):
#   1. $TOKEN_COMPRESSOR_BIN                explicit override (install.sh writes this
#                                    into ~/.token-compressor/goose.env to pin a build)
#   2. ~/.token-compressor/goose.env        persisted adapter config (sourced once)
#   3. `token-compressor` on PATH           the version dispatcher — honours
#                                    $TOKEN_COMPRESSOR_VERSION (v1 is its default)
#   4. versioned names on PATH       token-compressor-v1 then token-compressor-v0
#   5. well-known install prefixes   ~/.local/bin, /usr/bin, anolisa libdirs
#
# Set TOKEN_COMPRESSOR_VERSION=v0|v1 to pick a flavour without editing anything; the
# dispatcher in ~/.local/bin/token-compressor implements it.
_token_compressor_source_env_once() {
    [ -n "${_TL_ENV_SOURCED:-}" ] && return 0
    _TL_ENV_SOURCED=1
    local f="$(token_compressor_data_dir)/goose.env"
    # shellcheck disable=SC1090
    [ -f "$f" ] && . "$f" 2>/dev/null || true
}

token_compressor_bin() {
    _token_compressor_source_env_once
    if [ -n "${TOKEN_COMPRESSOR_BIN:-}" ]; then
        if command -v "$TOKEN_COMPRESSOR_BIN" >/dev/null 2>&1; then
            command -v "$TOKEN_COMPRESSOR_BIN"; return 0
        fi
        [ -x "$TOKEN_COMPRESSOR_BIN" ] && { printf '%s\n' "$TOKEN_COMPRESSOR_BIN"; return 0; }
    fi
    local c
    for c in token-compressor token-compressor-v1 token-compressor-v0; do
        command -v "$c" >/dev/null 2>&1 && { command -v "$c"; return 0; }
    done
    for c in "$HOME/.local/bin/token-compressor" "$HOME/.local/bin/token-compressor-v1" \
             /usr/bin/token-compressor \
             "$HOME/.local/share/anolisa/token-compressor/token-compressor" \
             "$HOME/.local/lib/anolisa/token-compressor/token-compressor" \
             /usr/lib/anolisa/token-compressor/token-compressor \
             /usr/libexec/anolisa/token-compressor/token-compressor; do
        [ -x "$c" ] && { printf '%s\n' "$c"; return 0; }
    done
    return 1
}

rtk_bin() {
    _token_compressor_source_env_once
    if [ -n "${RTK_BIN:-}" ]; then
        command -v "$RTK_BIN" >/dev/null 2>&1 && { command -v "$RTK_BIN"; return 0; }
        [ -x "$RTK_BIN" ] && { printf '%s\n' "$RTK_BIN"; return 0; }
    fi
    command -v rtk >/dev/null 2>&1 && { command -v rtk; return 0; }
    local c
    for c in "$HOME/.local/bin/rtk" /usr/bin/rtk /usr/libexec/rtk; do
        [ -x "$c" ] && { printf '%s\n' "$c"; return 0; }
    done
    return 1
}

# ---- capability probing ---------------------------------------------------
# Prints the cache key for a binary: path|size|mtime. Any rebuild or path
# change invalidates the cached probe automatically.
_tl_cache_key() {
    local bin="$1" sz mt
    sz="$(stat -c %s "$bin" 2>/dev/null || echo 0)"
    mt="$(stat -c %Y "$bin" 2>/dev/null || echo 0)"
    printf '%s|%s|%s\n' "$bin" "$sz" "$mt"
}

# token_compressor_caps [bin] -> space-separated capability list (empty on failure)
token_compressor_caps() {
    local bin="${1:-$(token_compressor_bin 2>/dev/null)}"
    [ -n "$bin" ] && [ -x "$bin" ] || { printf '\n'; return 1; }

    local cache_dir key cache
    cache_dir="$(token_compressor_data_dir)"
    key="$(_tl_cache_key "$bin")"
    cache="$cache_dir/.caps-$(printf '%s' "$key" | cksum | awk '{print $1}')"

    if [ -f "$cache" ] && [ "$(head -1 "$cache" 2>/dev/null)" = "$key" ]; then
        sed -n '2p' "$cache"; return 0
    fi

    local caps="" top sub_cs sub_cr sub_ec sub_st
    local n_schema="" n_response="" n_toon=""
    top="$("$bin" --help 2>&1)" || top=""

    # ---- subcommand NAME resolution (never hard-coded) --------------------
    # The CLI renamed its compression subcommands to noun-first form
    #   compress-schema   -> schema-compress
    #   compress-response -> response-compress
    #   compress-toon     -> toon
    # and keeps the old names as *visible aliases for exactly one release*, so
    # both spellings can be live on the same machine: a self-built v1 may speak
    # the new names while the anolisa-official v0 build next to it only speaks
    # the old ones. Probe canonical-first, fall back to the legacy alias, and
    # cache the winner inside the capability blob as `sub_<kind>=<name>` — the
    # GOOSE_SHELL hot path then pays a cache read, not two extra subprocesses.
    # Callers must go through token_compressor_subcmd(), never a literal name.
    if "$bin" schema-compress --help >/dev/null 2>&1; then n_schema="schema-compress"
    elif "$bin" compress-schema --help >/dev/null 2>&1; then n_schema="compress-schema"; fi
    if "$bin" response-compress --help >/dev/null 2>&1; then n_response="response-compress"
    elif "$bin" compress-response --help >/dev/null 2>&1; then n_response="compress-response"; fi
    if "$bin" toon --help >/dev/null 2>&1; then n_toon="toon"
    elif "$bin" compress-toon --help >/dev/null 2>&1; then n_toon="compress-toon"; fi

    # Capabilities first (legible order); the resolved names ride along at the
    # end of the blob, so `caps:` output reads like a feature list.
    [ -n "$n_response" ] && caps="$caps compress_response"
    [ -n "$n_toon" ]     && caps="$caps compress_toon"

    sub_cs=""; [ -n "$n_schema" ]   && { sub_cs="$("$bin" "$n_schema" --help 2>&1)"   || sub_cs=""; }
    sub_cr=""; [ -n "$n_response" ] && { sub_cr="$("$bin" "$n_response" --help 2>&1)" || sub_cr=""; }
    sub_ec="$("$bin" env-check --help 2>&1)" || sub_ec=""
    sub_st="$("$bin" stats --help 2>&1)" || sub_st=""

    printf '%s' "$sub_cs" | grep -q -- '--batch'         && caps="$caps compress_schema_batch"
    printf '%s' "$sub_ec" | grep -q -- '--fix'           && caps="$caps env_check_fix"
    printf '%s' "$sub_st" | grep -qE '^\s*summary'       && caps="$caps stats_summary"
    # v0-only legs. `stash` is inferred from the reversible-truncation flags:
    # a build that can stash is a build whose output may carry markers.
    printf '%s' "$sub_cr" | grep -q -- '--no-stash'      && caps="$caps stash"
    printf '%s' "$top" | grep -qE '^\s*retrieve'         && caps="$caps retrieve"
    printf '%s' "$top" | grep -qE '^\s*mcp'              && caps="$caps mcp"
    rtk_bin >/dev/null 2>&1                              && caps="$caps rtk_rewrite"
    [ -n "$n_schema" ]                                   && caps="$caps sub_schema=$n_schema"
    [ -n "$n_response" ]                                 && caps="$caps sub_response=$n_response"
    [ -n "$n_toon" ]                                     && caps="$caps sub_toon=$n_toon"

    caps="$(printf '%s' "$caps" | sed 's/^ *//')"

    mkdir -p "$cache_dir" 2>/dev/null && {
        printf '%s\n%s\n' "$key" "$caps" >"$cache" 2>/dev/null
        chmod 600 "$cache" 2>/dev/null
    }
    printf '%s\n' "$caps"
}

# token_compressor_subcmd <schema|response|toon> [bin]
#   -> the subcommand name the resolved build actually accepts (canonical name
#      when the build has it, legacy alias otherwise). Returns 1 when the build
#      offers neither, i.e. when that compression leg must be skipped entirely.
token_compressor_subcmd() {
    local kind="$1" bin="${2:-}" caps name
    caps="$(token_compressor_caps ${bin:+"$bin"} 2>/dev/null)" || return 1
    name="$(printf '%s' "$caps" | tr ' ' '\n' | sed -n "s/^sub_${kind}=//p" | head -1)"
    [ -n "$name" ] || return 1
    printf '%s\n' "$name"
}

# token_compressor_has <capability> [bin]
token_compressor_has() {
    local want="$1" bin="${2:-}" caps
    caps="$(token_compressor_caps ${bin:+"$bin"})" || return 1
    case " $caps " in *" $want "*) return 0 ;; esac
    return 1
}

# ---- small helpers --------------------------------------------------------
token_compressor_version() {
    local bin="${1:-$(token_compressor_bin 2>/dev/null)}"
    [ -n "$bin" ] || { printf 'none\n'; return 1; }
    "$bin" --version 2>/dev/null | grep -oE '[0-9]+\.[0-9]+\.[0-9]+' | head -1
}

goose_bin() {
    if [ -n "${GOOSE_BIN:-}" ] && command -v "$GOOSE_BIN" >/dev/null 2>&1; then
        command -v "$GOOSE_BIN"; return 0
    fi
    local c
    for c in goose /usr/local/bin/goose /usr/bin/goose "$HOME/.local/bin/goose"; do
        command -v "$c" >/dev/null 2>&1 && { command -v "$c"; return 0; }
    done
    for c in /usr/local/bin/goose /usr/bin/goose "$HOME/.local/bin/goose"; do
        [ -x "$c" ] && { printf '%s\n' "$c"; return 0; }
    done
    return 1
}

goose_config_dir() { printf '%s\n' "${GOOSE_CONFIG_DIR:-$HOME/.config/goose}"; }
goose_plugin_dir() { printf '%s\n' "${GOOSE_PLUGIN_DIR:-$HOME/.agents/plugins/token-compressor}"; }

# Human-readable capability report (used by scripts/token-compressor-caps).
# Resolve a build that can actually serve `mcp serve` (the retrieve leg).
# Order: the primary build when capable, then any sibling build that is — so a
# lossless default (v1 compresses) can still offer retrieve via v0.
# Prints nothing and returns 1 when no capable build exists; callers must then
# NOT register the extension, because goose would spawn a dying process on every
# session. Override the fallback search with TOKEN_COMPRESSOR_MCP_BIN.
token_compressor_mcp_bin() {
    local bin cand
    bin="$(token_compressor_bin 2>/dev/null)" || bin=""
    if [ -n "$bin" ] && token_compressor_has mcp "$bin" 2>/dev/null; then
        printf '%s\n' "$bin"; return 0
    fi
    for cand in "${TOKEN_COMPRESSOR_MCP_BIN:-}" \
                "$HOME/.local/bin/token-compressor-v0" \
                /usr/local/bin/token-compressor-v0 /usr/bin/token-compressor-v0; do
        [ -n "$cand" ] || continue
        [ -x "$cand" ] || continue
        if token_compressor_has mcp "$cand" 2>/dev/null; then
            printf '%s\n' "$cand"; return 0
        fi
    done
    return 1
}

token_compressor_report() {
    local bin caps ver
    bin="$(token_compressor_bin 2>/dev/null)" || bin=""
    if [ -z "$bin" ]; then
        printf 'token-compressor binary : NOT FOUND\n'; return 1
    fi
    ver="$(token_compressor_version "$bin")"
    caps="$(token_compressor_caps "$bin")"
    printf 'token-compressor binary : %s\n' "$bin"
    printf 'version          : %s\n' "${ver:-unknown}"
    # Flavour is derived from the probe, never from the file name or the
    # version number (v1 reports 0.7.1 < v0's 0.7.4, so version ordering is
    # meaningless here).
    case " $caps " in
        *" stash "*) printf 'flavour          : v0-style (reversible truncation + stash + MCP retrieve)\n' ;;
        *)           printf 'flavour          : v1-style (lossless hard rules, never truncates)\n' ;;
    esac
    printf 'capabilities     :\n'
    local c
    for c in compress_response compress_toon compress_schema_batch env_check_fix \
             stats_summary rtk_rewrite stash retrieve mcp; do
        case " $caps " in
            *" $c "*) printf '  [x] %s\n' "$c" ;;
            *)        printf '  [ ] %s\n' "$c" ;;
        esac
    done
    printf '\nfeature gates derived from the probe:\n'
    local mcpbin=""
    mcpbin="$(token_compressor_mcp_bin 2>/dev/null)" || mcpbin=""
    if [ -n "$mcpbin" ] && [ "$mcpbin" = "$bin" ]; then
        printf '  MCP retrieve extension : ENABLE  (token_compressor__token_compressor_retrieve via %s)\n' "$mcpbin"
    elif [ -n "$mcpbin" ]; then
        printf '  MCP retrieve extension : ENABLE  (primary build has no `mcp serve`; retrieve served by %s)\n' "$mcpbin"
    else
        printf '  MCP retrieve extension : SKIP    (no build with `mcp serve`; v1 never stashes)\n'
    fi
    case " $caps " in *" stash "*)
        printf '  retrieve skill         : ENABLE  (markers <<token-compressor:HASH>> may appear)\n' ;;
    *)  printf '  retrieve skill         : INSTALL (lossless build: kept as documentation only)\n' ;; esac
}
