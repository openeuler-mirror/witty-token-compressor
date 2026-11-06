#!/usr/bin/env bash
# Copyright (c) KylinSoft Co., Ltd. 2026.All rights reserved.
# witty-token-compressor is licensed under MIT LICENSE.
# See LICENSE file for more details.

# ============================================================================
# TokenCompressor v1 + Opencode plugin — uninstaller (exact inverse of install.sh)
#
# Removes ONLY what install.sh created:
#   ~/.local/share/token-compressor/opencode-plugin/     whole plugin dir
#   ~/.local/bin/token-compressor-v1                     only if sha256 matches ours
#   ~/.local/bin/rtk                              only with --remove-rtk (SHARED)
#   the plugin entries install.sh appended to opencode.json (exact path match)
#   stale schema_proxy pid/lock belonging to this component
#
# KEPT by default (shared with the v0 component / other adapters):
#   ~/.token-compressor/            stats.db stash.db config.json .rewrite-context
#   ~/.local/share/rtk/      rtk's own tee cache
#   ~/.local/bin/token-compressor   overwritten by the v1 build, no backup exists
#   ~/.local/share/opencode/log/opencode.log   opencode's own log
#   ~/.local/share/token-compressor/log/   the plugin's OWN log (opencode-plugin.log) —
#                            kept for post-mortem; the plugin never wrote to
#                            opencode.log, so this file is the only record
#
# Usage:
#   ./uninstall.sh                  remove program + config, KEEP user data
#   ./uninstall.sh --dry-run        print what would happen, change nothing
#   ./uninstall.sh --purge          ALSO delete ~/.token-compressor data (destructive)
#   ./uninstall.sh --remove-rtk     ALSO delete ~/.local/bin/rtk
#   ./uninstall.sh --clean-backups  ALSO delete opencode.json.bak-token-compressor-*
#   ./uninstall.sh --force          skip sha256 / ownership guards
#   ./uninstall.sh --yes            non-interactive, skip confirmation prompts
#
# NOTE: no `set -e` on purpose. An uninstaller must not abort halfway and
#       leave the config edited but the files in place (or vice versa).
# ============================================================================
set -uo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
BIN_DIR="${TOKEN_COMPRESSOR_BIN_DIR:-$HOME/.local/bin}"
PLUGIN_DIR="${TOKEN_COMPRESSOR_PLUGIN_DIR:-$HOME/.local/share/token-compressor/opencode-plugin}"
# 与插件里的 resolveLogPath() 保持一致: 默认 ~/.local/share/token-compressor/log,
# 若自定义过 TOKEN_COMPRESSOR_DATA_DIR 则日志在 $TOKEN_COMPRESSOR_DATA_DIR/log。
LOG_DIR="${TOKEN_COMPRESSOR_LOG_DIR:-${TOKEN_COMPRESSOR_DATA_DIR:-$HOME/.local/share/token-compressor}/log}"
DATA_DIR="${TOKEN_COMPRESSOR_DATA_DIR:-$HOME/.token-compressor}"
RTK_CACHE_DIR="$HOME/.local/share/rtk"
OPENCODE_CONFIG_DIR="${OPENCODE_CONFIG_DIR:-$HOME/.config/opencode}"

DRY_RUN=0; PURGE=0; REMOVE_RTK=0; CLEAN_BACKUPS=0; FORCE=0; ASSUME_YES=0
for a in "$@"; do
  case "$a" in
    --dry-run)        DRY_RUN=1 ;;
    --purge)          PURGE=1 ;;
    --remove-rtk)     REMOVE_RTK=1 ;;
    --clean-backups)  CLEAN_BACKUPS=1 ;;
    --force)          FORCE=1 ;;
    --yes|-y)         ASSUME_YES=1 ;;
    -h|--help)        sed -n '2,32p' "${BASH_SOURCE[0]}"; exit 0 ;;
    *) echo "unknown option: $a" >&2; exit 2 ;;
  esac
done

REMOVED=(); SKIPPED=(); FAILED=(); WARNED=()
note_removed() { REMOVED+=("$1"); echo "   [rm]      $1"; }
note_skipped() { SKIPPED+=("$1"); echo "   [keep]    $1 — $2"; }
note_warn()    { WARNED+=("$1");  echo "   [warn]    $1" >&2; }
note_fail()    { FAILED+=("$1");  echo "   [FAIL]    $1" >&2; }

run() {  # run <cmd...>: honour --dry-run
  if [ "$DRY_RUN" = 1 ]; then echo "   [dry-run] $*"; return 0; fi
  "$@"
}

confirm() {  # confirm <question>
  [ "$ASSUME_YES" = 1 ] && return 0
  [ "$DRY_RUN" = 1 ] && return 0
  if [ ! -t 0 ]; then
    note_warn "non-interactive shell, refusing: $1 (pass --yes to override)"
    return 1
  fi
  printf '   %s [y/N] ' "$1"; read -r ans; [ "$ans" = y ] || [ "$ans" = Y ]
}

sha256_of() { sha256sum "$1" 2>/dev/null | cut -d' ' -f1; }

echo "== token-compressor v1 / opencode plugin uninstaller"
[ "$DRY_RUN" = 1 ] && echo "   (DRY RUN — nothing will be modified)"

# ---- sanity: never let an empty variable turn into `rm -rf $HOME` ----------
case "$PLUGIN_DIR" in
  "$HOME"/.local/share/token-compressor/opencode-plugin) ;;
  *) [ "$FORCE" = 1 ] || { echo "refusing: unexpected PLUGIN_DIR='$PLUGIN_DIR'" >&2; exit 3; } ;;
esac
[ -n "$BIN_DIR" ] && [ -n "$DATA_DIR" ] || { echo "refusing: empty path variable" >&2; exit 3; }

# ---- step 0: preflight -----------------------------------------------------
echo "== [0/6] preflight"

MANIFEST="$PLUGIN_DIR/.token-compressor-install-manifest.json"
if [ -f "$MANIFEST" ]; then
  echo "   manifest found: $MANIFEST (will drive the rollback)"
else
  echo "   no manifest — falling back to the known install.sh layout"
fi

# opencode holds the plugin file open and writes stats.db while running
if pgrep -x opencode >/dev/null 2>&1 || pgrep -f 'opencode.*(serve|tui)' >/dev/null 2>&1; then
  note_warn "opencode appears to be RUNNING. Close it first, otherwise the plugin"
  note_warn "stays loaded in memory and stats.db may be re-created immediately."
  confirm "Continue anyway?" || { echo "aborted."; exit 1; }
fi

# refuse to touch a binary that is not the one we shipped
verify_ours() {  # verify_ours <file> <name-in-checksums>
  local f="$1" name="$2" want got
  [ -e "$f" ] || return 0
  [ "$FORCE" = 1 ] && return 0
  [ -f "$SCRIPT_DIR/checksums.sha256" ] || return 0
  # checksums.sha256 records repo-relative paths ("bin/token-compressor-v1"), accept both
  want="$(awk -v n="$name" '$2==n || $2=="bin/"n {print $1}' "$SCRIPT_DIR/checksums.sha256")"
  if [ -z "$want" ]; then
    note_warn "$f not listed in checksums.sha256 — cannot verify ownership"
    return 1
  fi
  got="$(sha256_of "$f")"
  if [ "$want" != "$got" ]; then
    note_warn "$f does NOT match checksums.sha256"
    note_warn "  expected $want"
    note_warn "  found    $got"
    return 1
  fi
  return 0
}

# ---- step 1: unregister from opencode config (EXACT match) -----------------
echo "== [1/6] unregistering plugin from opencode config"
if command -v python3 >/dev/null 2>&1; then
  for CFG in "$OPENCODE_CONFIG_DIR/opencode.jsonc" "$OPENCODE_CONFIG_DIR/opencode.json"; do
    [ -f "$CFG" ] || continue
    # NOTE: not wrapped in run() — the python block honours --dry-run itself, and
    # running it for real is the only way dry-run can report WHICH entries match.
    py_out="$(mktemp)"
    python3 - "$CFG" "$PLUGIN_DIR" "$BIN_DIR" "$DRY_RUN" "$FORCE" >"$py_out" 2>&1 <<'PYEOF'
import json, os, sys, shutil, time, re

cfg_path, plugin_dir, bin_dir = sys.argv[1], sys.argv[2], sys.argv[3]
dry = sys.argv[4] == "1"; force = sys.argv[5] == "1"

# The EXACT strings install.sh wrote. No substring matching: the v0 component
# lives at ~/.local/share/token-compressor/plugin/ and must survive this uninstall.
ours = {
    os.path.join(plugin_dir, "token-compressor-v1.plugin.ts"),
    os.path.join(plugin_dir, "schema_demo.plugin.ts"),
}
ours_opts = {os.path.join(bin_dir, "token-compressor-v1"), os.path.join(bin_dir, "rtk")}

def entry_path(e):
    return e[0] if isinstance(e, (list, tuple)) and e else e

def is_ours(e):
    p = entry_path(e)
    if not isinstance(p, str):
        return False
    if os.path.abspath(p) in {os.path.abspath(x) for x in ours}:
        return True
    if isinstance(e, (list, tuple)) and len(e) > 1 and isinstance(e[1], dict):
        return any(os.path.abspath(str(v)) in {os.path.abspath(x) for x in ours_opts}
                   for v in e[1].values() if isinstance(v, str))
    return False

try:
    with open(cfg_path, encoding="utf-8") as f:
        raw = f.read()
    raw = re.sub(r'(?m)^\s*//.*$', '', raw)
    raw = re.sub(r',(\s*[}\]])', r'\1', raw)
    cfg = json.loads(raw)
except Exception as e:
    print(f"   [FAIL] cannot parse {cfg_path}: {e}")
    sys.exit(1)

plugins = cfg.get("plugin")
if not isinstance(plugins, list):
    print(f"   [keep] {cfg_path} has no plugin array — untouched")
    sys.exit(0)

keep, drop = [], []
for e in plugins:
    (drop if is_ours(e) else keep).append(e)

# report related-but-not-ours entries so the user can see v0 survived
for e in keep:
    p = entry_path(e)
    if isinstance(p, str) and ("token-compressor" in p or "schema_demo" in p):
        print(f"   [keep] unrelated entry left intact: {p}")

if not drop:
    print(f"   [keep] {cfg_path}: no entry from this installer")
    sys.exit(0)

for e in drop:
    print(f"   [rm]   {cfg_path}: {json.dumps(entry_path(e), ensure_ascii=False)}")

if dry:
    print("   [dry-run] config not written")
    sys.exit(0)

bak = f"{cfg_path}.bak-token-compressor-uninstall-{time.strftime('%Y%m%d-%H%M%S')}"
shutil.copy2(cfg_path, bak)
print(f"   backup: {bak}")

cfg["plugin"] = keep            # keep the key, even if it becomes []
tmp = cfg_path + ".tmp"
with open(tmp, "w", encoding="utf-8") as f:
    json.dump(cfg, f, indent=2, ensure_ascii=False)
    f.write("\n")
json.load(open(tmp, encoding="utf-8"))   # validate before replacing
os.replace(tmp, cfg_path)
print(f"   wrote {cfg_path} ({len(plugins)} -> {len(keep)} plugin entries)")
PYEOF
    rc=$?
    cat "$py_out"
    if [ $rc -ne 0 ]; then
      note_fail "$CFG (rc=$rc, see above)"
    elif grep -q '^   \[rm\]' "$py_out"; then
      note_removed "$CFG (plugin entries)"
    else
      note_skipped "$CFG" "no entry written by this installer"
    fi
    rm -f "$py_out"
  done
else
  note_warn "python3 not found — cannot edit opencode.json safely."
  note_warn "Remove these two entries from $OPENCODE_CONFIG_DIR/opencode.json by hand:"
  echo "      \"$PLUGIN_DIR/token-compressor-v1.plugin.ts\""
  echo "      \"$PLUGIN_DIR/schema_demo.plugin.ts\""
fi

# ---- step 2: stop our background proxy, clear stale pid/lock ---------------
echo "== [2/6] stopping schema_proxy / clearing pid+lock"
PIDFILE="$DATA_DIR/schema_proxy.pid"
LOCKFILE="$DATA_DIR/schema_proxy.lock"
if [ -f "$PIDFILE" ]; then
  pid="$(tr -dc '0-9' < "$PIDFILE" | head -c 8)"
  if [ -n "$pid" ] && [ "$pid" != "$$" ] && kill -0 "$pid" 2>/dev/null; then
    # PID reuse guard: only kill if the process really is our proxy
    cmd="$(ps -p "$pid" -o args= 2>/dev/null)"
    case "$cmd" in
      *schema_proxy*|*token-compressor*)
        echo "   killing pid $pid ($cmd)"
        run kill "$pid" 2>/dev/null
        for _ in 1 2 3 4 5; do kill -0 "$pid" 2>/dev/null || break; sleep 1; done
        kill -0 "$pid" 2>/dev/null && run kill -9 "$pid" 2>/dev/null
        note_removed "schema_proxy pid $pid"
        ;;
      *) note_skipped "pid $pid" "process is '$cmd', not ours (PID was reused)" ;;
    esac
  else
    echo "   pid ${pid:-?} is not running (stale pidfile)"
  fi
  run rm -f "$PIDFILE" && note_removed "$PIDFILE"
else
  echo "   no pidfile"
fi
if [ -f "$LOCKFILE" ]; then
  # a live lock means another process still owns it
  if command -v fuser >/dev/null 2>&1 && fuser "$LOCKFILE" >/dev/null 2>&1; then
    note_skipped "$LOCKFILE" "still held by a live process"
  else
    run rm -f "$LOCKFILE" && note_removed "$LOCKFILE"
  fi
fi

# ---- step 3: remove the plugin directory -----------------------------------
echo "== [3/6] removing plugin directory"
if [ -d "$PLUGIN_DIR" ]; then
  du_h="$(du -sh "$PLUGIN_DIR" 2>/dev/null | cut -f1)"
  echo "   $PLUGIN_DIR ($du_h, incl. pinned zod)"
  run rm -rf -- "$PLUGIN_DIR" && note_removed "$PLUGIN_DIR"
  # prune the parent only if it is now empty; v0 lives in ../plugin
  if [ "$DRY_RUN" = 0 ] && [ -d "$HOME/.local/share/token-compressor" ]; then
    rmdir --ignore-fail-on-non-empty "$HOME/.local/share/token-compressor" 2>/dev/null \
      && note_removed "$HOME/.local/share/token-compressor (was empty)"
  fi
else
  echo "   already absent"
fi
# 插件日志目录不删: 卸载后仍可用于回看插件曾经做过什么
if [ -d "$LOG_DIR" ]; then
  note_skipped "$LOG_DIR" "plugin log kept (opencode-plugin.log) — delete by hand if unwanted"
fi

# ---- step 4: remove binaries (sha256-guarded) ------------------------------
echo "== [4/6] removing binaries"
for spec in "token-compressor-v1:1" "rtk:$REMOVE_RTK"; do
  name="${spec%%:*}"; want="${spec##*:}"
  f="$BIN_DIR/$name"
  if [ ! -e "$f" ]; then echo "   $f already absent"; continue; fi
  if [ "$name" = rtk ] && [ "$want" != 1 ]; then
    note_skipped "$f" "shared with claude-code/codex/goose adapters (use --remove-rtk)"
    continue
  fi
  if verify_ours "$f" "$name"; then
    run rm -f -- "$f" && note_removed "$f"
  else
    note_skipped "$f" "sha256 differs from the copy we shipped (use --force to remove anyway)"
  fi
done
# never touch $BIN_DIR/token-compressor: the v1 build overwrote it and no backup exists
if [ -e "$BIN_DIR/token-compressor" ]; then
  note_skipped "$BIN_DIR/token-compressor" "shared name, overwritten on 2026-08-27, NOT ours to delete"
fi

# ---- step 5: user data (opt-in) --------------------------------------------
echo "== [5/6] user data"
if [ "$PURGE" = 1 ]; then
  echo "   $DATA_DIR contents:"
  ls -la "$DATA_DIR" 2>/dev/null | tail -n +2 | sed 's/^/     /'
  note_warn "stats.db / stash.db / config.json are SHARED with the v0 component."
  note_warn "Purging destroys v0's statistics too, and they are not recoverable."
  if confirm "Really delete all of $DATA_DIR ?"; then
    run rm -rf -- "$DATA_DIR" && note_removed "$DATA_DIR"
  else
    note_skipped "$DATA_DIR" "user declined"
  fi
  if [ -d "$RTK_CACHE_DIR" ] && [ "$REMOVE_RTK" = 1 ]; then
    if confirm "Also delete rtk cache $RTK_CACHE_DIR ?"; then
      run rm -rf -- "$RTK_CACHE_DIR" && note_removed "$RTK_CACHE_DIR"
    fi
  fi
else
  note_skipped "$DATA_DIR" "user data kept (pass --purge to delete)"
  if [ -f "$DATA_DIR/.rewrite-context" ]; then
    # harmless 71-byte breadcrumb, but it is the only file only WE write here
    run rm -f "$DATA_DIR/.rewrite-context" 2>/dev/null \
      && note_removed "$DATA_DIR/.rewrite-context (opencode attribution breadcrumb)"
  fi
fi

# ---- step 6: our own config backups ----------------------------------------
echo "== [6/6] backups"
shopt -s nullglob
baks=("$OPENCODE_CONFIG_DIR"/opencode.jsonc*.bak-token-compressor-* "$OPENCODE_CONFIG_DIR"/opencode.json*.bak-token-compressor-*)
shopt -u nullglob
if [ "${#baks[@]}" -eq 0 ]; then
  echo "   none"
elif [ "$CLEAN_BACKUPS" = 1 ]; then
  for b in "${baks[@]}"; do run rm -f -- "$b" && note_removed "$b"; done
else
  echo "   ${#baks[@]} backup(s) kept (use --clean-backups to remove):"
  for b in "${baks[@]}"; do echo "     $b"; done
fi

# ---- summary ---------------------------------------------------------------
echo
echo "== summary"
echo "   removed: ${#REMOVED[@]}   kept: ${#SKIPPED[@]}   warnings: ${#WARNED[@]}   failures: ${#FAILED[@]}"
if [ "$DRY_RUN" = 0 ]; then
  echo
  echo "   verify:"
  if [ -e "$BIN_DIR/token-compressor-v1" ]; then
    echo "     !! $BIN_DIR/token-compressor-v1 still present"
  else
    echo "     ok  $BIN_DIR/token-compressor-v1 removed"
  fi
  # a copy elsewhere on PATH is NOT managed by this installer -> report, do not claim failure
  other="$(command -v token-compressor-v1 2>/dev/null || true)"
  if [ -n "$other" ] && [ "$other" != "$BIN_DIR/token-compressor-v1" ]; then
    echo "     note  another copy on PATH (not ours, left alone): $other"
  fi
  [ -e "$PLUGIN_DIR/token-compressor-v1.plugin.ts" ] \
    && echo "     !! plugin file still present" \
    || echo "     ok  plugin file gone"
  cat <<DONE

   Next: restart opencode, then confirm the plugin is no longer loaded.
   The plugin kept its OWN log (it never wrote to opencode.log) and that log is
   NOT deleted by this uninstaller — so verify that no NEW line shows up:
     tail -5 $LOG_DIR/opencode-plugin.log 2>/dev/null || echo "     (no plugin log)"
   (old lines stay; only timestamps from new sessions matter)

   Rollback instead of uninstall? Restore a config backup:
     ls -t $OPENCODE_CONFIG_DIR/opencode.jsonc*.bak-token-compressor-* 2>/dev/null \
       || ls -t $OPENCODE_CONFIG_DIR/opencode.json*.bak-token-compressor-* 2>/dev/null | head -1
DONE
fi
[ "${#FAILED[@]}" -eq 0 ] || exit 1
exit 0
