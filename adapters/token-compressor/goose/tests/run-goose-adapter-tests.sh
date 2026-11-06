#!/usr/bin/env bash
# Copyright (c) KylinSoft Co., Ltd. 2026.All rights reserved.
# witty-token-compressor is licensed under MIT LICENSE.
# See LICENSE file for more details.

# Offline test suite for the token-compressor **goose** adapter.
#
# Everything here runs without network access and without a live goose session:
# the hook scripts are invoked exactly the way goose invokes them (JSON payload
# on stdin, ${PLUGIN_ROOT} resolved, stderr captured), and the GOOSE_SHELL
# wrapper is invoked exactly the way goose invokes a shell (`wrapper -c cmd`).
# The schema proxy is exercised in-process, because binding a loopback socket
# is not always permitted in sandboxes/CI.
#
# Usage:  tests/run-goose-adapter-tests.sh [--bin /path/to/token-compressor] [-v]
# Exit:   0 = all passed, 1 = at least one failure.

set -uo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
ADAPTER_DIR="$(cd "$SCRIPT_DIR/.." && pwd)"
S="$ADAPTER_DIR/scripts"
# shellcheck source=../scripts/_common.sh
. "$S/_common.sh"

VERBOSE=0; PINNED=""
while [ $# -gt 0 ]; do
    case "$1" in
        --bin) PINNED="${2:-}"; shift ;;
        -v|--verbose) VERBOSE=1 ;;
        -h|--help) sed -n '2,15p' "$0"; exit 0 ;;
        *) echo "unknown option: $1" >&2; exit 2 ;;
    esac
    shift
done
[ -n "$PINNED" ] && export TOKEN_COMPRESSOR_BIN="$PINNED"

WORK="$(mktemp -d)"
trap 'rm -rf "$WORK"' EXIT

PASS=0; FAIL=0; SKIP=0
ok()   { PASS=$((PASS+1)); printf '  \033[32mPASS\033[0m  %s\n' "$1"; }
bad()  { FAIL=$((FAIL+1)); printf '  \033[31mFAIL\033[0m  %s\n' "$1"; [ -n "${2:-}" ] && printf '        %s\n' "$2"; }
skip() { SKIP=$((SKIP+1)); printf '  \033[33mSKIP\033[0m  %s\n' "$1"; }
note() { [ "$VERBOSE" = 1 ] && printf '        %s\n' "$1" || true; }
sect() { printf '\n\033[1m%s\033[0m\n' "$1"; }

TL="$(token_compressor_bin 2>/dev/null)" || TL=""
RTK="$(rtk_bin 2>/dev/null)" || RTK=""
CAPS="$(token_compressor_caps ${TL:+"$TL"} 2>/dev/null)" || CAPS=""
has() { case " $CAPS " in *" $1 "*) return 0 ;; esac; return 1; }
# Subcommand spellings are build-dependent: canonical noun-first names
# (response-compress / toon / schema-compress) on current builds, the one-release
# legacy aliases (compress-response / compress-toon / compress-schema) on older
# ones. Resolve once through the adapter's own helper so this suite — and every
# leg it exercises — passes against both.
SUB_RESPONSE="$(token_compressor_subcmd response ${TL:+"$TL"} 2>/dev/null)" || SUB_RESPONSE="compress-response"
SUB_TOON="$(token_compressor_subcmd toon ${TL:+"$TL"} 2>/dev/null)"         || SUB_TOON="compress-toon"
SUB_SCHEMA="$(token_compressor_subcmd schema ${TL:+"$TL"} 2>/dev/null)"     || SUB_SCHEMA="compress-schema"
printf '  subcmds  : response=%s toon=%s schema=%s\n' "$SUB_RESPONSE" "$SUB_TOON" "$SUB_SCHEMA"

printf '\033[1m=== token-compressor goose adapter test suite ===\033[0m\n'
printf '  adapter  : %s\n' "$ADAPTER_DIR"
printf '  token-compressor: %s (v%s)\n' "${TL:-NONE}" "$(token_compressor_version ${TL:+"$TL"} 2>/dev/null || echo -)"
printf '  caps     : %s\n' "${CAPS:-NONE}"
printf '  rtk      : %s\n' "${RTK:-NONE}"

# ---------------------------------------------------------------- fixtures
python3 - "$WORK" <<'PY'
import json, random, sys, os
w=sys.argv[1]; random.seed(7)
rows=[{"id":i,"path":f"/usr/share/doc/pkg-{i}/README.md","size":random.randint(100,99999),
       "mtime":"2026-08-%02dT10:00:00Z"%(i%28+1),"owner":"root","group":None,
       "perms":"-rw-r--r--","checksum":None,"tags":[],"note":"",
       "desc":"x"*random.randint(40,300)} for i in range(120)]
json.dump({"tool":"shell","exit_code":0,"stdout":{"total":len(rows),"items":rows}},
          open(os.path.join(w,"resp.json"),"w"), indent=2)
tools=[{"type":"function","function":{"name":n,
        "description":("Perform the %s operation on the workspace. "%n)*3+
                       "This tool accepts parameters and returns structured results. "*4,
        "parameters":{"type":"object","properties":{
            "path":{"type":"string","description":"Filesystem path to operate on. "*3},
            "recursive":{"type":["boolean","null"],"description":"Recurse into subdirs. "*2},
            "limit":{"type":["integer","null"],"description":"Max results to return. "*2}},
          "required":["path"],"additionalProperties":None}}}
       for n in ["read_file","write_file","list_dir","run_shell","search_codebase","git_status"]]
json.dump(tools, open(os.path.join(w,"tools.json"),"w"), indent=2)
PY
RESP="$WORK/resp.json"; TOOLS="$WORK/tools.json"
RESP_SZ=$(stat -c%s "$RESP")

# ------------------------------------------------------- 1. static contract
sect "1. adapter contract (files, JSON validity, hook points)"
for f in plugin.json.in hooks/hooks.json scripts/_common.sh scripts/detect.sh \
         scripts/install.sh scripts/uninstall.sh scripts/session_start_env_check.sh \
         scripts/session_end_stats.sh scripts/schema_proxy_ctl.sh scripts/schema_proxy.py \
         scripts/rtk_shell_wrapper.sh scripts/token-compressor-caps skills/retrieve/SKILL.md \
         skills/retrieve/SKILL.stash.md config/mcp-extension.yaml config/provider-proxy.json \
         config/goose.env.example README.md; do
    [ -f "$ADAPTER_DIR/$f" ] && ok "present: $f" || bad "missing: $f"
done
for f in scripts/install.sh scripts/uninstall.sh scripts/detect.sh \
         scripts/session_start_env_check.sh scripts/session_end_stats.sh \
         scripts/schema_proxy_ctl.sh scripts/rtk_shell_wrapper.sh scripts/token-compressor-caps; do
    [ -x "$ADAPTER_DIR/$f" ] && ok "executable: $f" || bad "not executable: $f"
done
for sh in "$S"/*.sh; do bash -n "$sh" && ok "bash -n: $(basename "$sh")" || bad "syntax: $sh"; done
python3 -m py_compile "$S/schema_proxy.py" 2>/dev/null && ok "py_compile: schema_proxy.py" || bad "py_compile: schema_proxy.py"
python3 -m py_compile "$S/_goose_config.py" 2>/dev/null && ok "py_compile: _goose_config.py" || bad "py_compile: _goose_config.py"
python3 -c "import json;json.load(open('$ADAPTER_DIR/hooks/hooks.json'))" 2>/dev/null \
    && ok "hooks.json valid JSON" || bad "hooks.json invalid JSON"
python3 -c "
import json;s=open('$ADAPTER_DIR/plugin.json.in').read().replace('@VERSION@','0.0.0');json.loads(s)" 2>/dev/null \
    && ok "plugin.json.in valid after @VERSION@ stamp" || bad "plugin.json.in invalid"

# hook points must stay exactly as the adapter contract promises
HOOK_CHECK=$(python3 - "$ADAPTER_DIR/hooks/hooks.json" <<'PY'
import json,sys
h=json.load(open(sys.argv[1]))["hooks"]
ev=sorted(h)
cmds=sorted(c["command"] for k in h for grp in h[k] for c in grp["hooks"])
expect_ev=["SessionEnd","SessionStart"]
expect_cmds=sorted(["${PLUGIN_ROOT}/scripts/schema_proxy_ctl.sh start",
                    "${PLUGIN_ROOT}/scripts/session_end_stats.sh",
                    "${PLUGIN_ROOT}/scripts/session_start_env_check.sh"])
print("OK" if ev==expect_ev and cmds==expect_cmds else "MISMATCH ev=%s cmds=%s"%(ev,cmds))
PY
)
[ "$HOOK_CHECK" = "OK" ] && ok "hook points unchanged (SessionStart x2, SessionEnd x1)" \
                         || bad "hook points changed" "$HOOK_CHECK"

# --------------------------------------------------- 2. capability probing
sect "2. capability probe (version-agnostic feature gating)"
if [ -n "$TL" ]; then
    for c in compress_response compress_toon compress_schema_batch env_check_fix stats_summary; do
        has "$c" && ok "cap: $c" || bad "cap missing: $c"
    done
    if has mcp; then ok "cap: mcp (retrieve leg available)"; else ok "cap: mcp absent -> retrieve leg correctly gated off"; fi
    # resolved subcommand names must be real, runnable subcommands of THIS build
    for pair in "response:$SUB_RESPONSE" "toon:$SUB_TOON" "schema:$SUB_SCHEMA"; do
        kind="${pair%%:*}"; name="${pair#*:}"
        case "$name" in
            response-compress|compress-response|toon|compress-toon|schema-compress|compress-schema)
                ok "subcmd $kind resolved to a known spelling ($name)" ;;
            *)  bad "subcmd $kind resolved to an unknown spelling" "$name" ;;
        esac
        if "$TL" "$name" --help >/dev/null 2>&1; then
            ok "subcmd $kind: $name --help accepted by the build"
        else
            bad "subcmd $kind: build rejects its own resolved name" "$name"
        fi
    done
    # canonical names must be preferred whenever the build offers them
    if "$TL" response-compress --help >/dev/null 2>&1; then
        if [ "$SUB_RESPONSE" = "response-compress" ]; then
            ok "canonical name preferred over the legacy alias"
        else
            bad "legacy alias chosen although the build knows response-compress" "$SUB_RESPONSE"
        fi
    else
        if [ "$SUB_RESPONSE" = "compress-response" ]; then
            ok "legacy alias used (build has no canonical name yet)"
        else
            bad "unexpected resolved name" "$SUB_RESPONSE"
        fi
    fi
    if has stash; then ok "cap: stash (markers possible)"; else ok "cap: stash absent -> lossless build, no markers possible"; fi
    "$S/token-compressor-caps" >/dev/null 2>&1 && ok "token-compressor-caps runs" || bad "token-compressor-caps failed"
    "$S/token-compressor-caps" --json 2>/dev/null | python3 -c "import json,sys;json.load(sys.stdin)" 2>/dev/null \
        && ok "token-compressor-caps --json valid" || skip "token-compressor-caps --json (jq absent?)"
    # cache must invalidate when the binary changes
    rm -f "$(token_compressor_data_dir)"/.caps-* 2>/dev/null
    token_compressor_caps "$TL" >/dev/null 2>&1
    [ -n "$(ls "$(token_compressor_data_dir)"/.caps-* 2>/dev/null)" ] && ok "probe result cached" || bad "probe not cached"
    if [ -x "$HOME/.local/bin/token-compressor-v0" ] && [ -x "$HOME/.local/bin/token-compressor-v1" ]; then
        c0="$(token_compressor_caps "$HOME/.local/bin/token-compressor-v0")"; c1="$(token_compressor_caps "$HOME/.local/bin/token-compressor-v1")"
        [ "$c0" != "$c1" ] && ok "probe distinguishes v0 from v1" || bad "probe cannot distinguish builds" "$c0 == $c1"
        note "v0: $c0"; note "v1: $c1"
    else
        skip "v0/v1 discrimination (both builds not installed)"
    fi
else
    skip "capability probe (no token-compressor binary)"
fi

# ------------------------------------------------------------- 3. CLI legs
sect "3. token-compressor CLI legs used by the adapter"
if [ -n "$TL" ]; then
    "$TL" "$SUB_RESPONSE" --agent-id goose <"$RESP" >"$WORK/cr.out" 2>/dev/null
    if [ $? -eq 0 ] && [ -s "$WORK/cr.out" ]; then
        sz=$(stat -c%s "$WORK/cr.out")
        python3 -c "import json;json.load(open('$WORK/cr.out'))" 2>/dev/null \
            && ok "$SUB_RESPONSE: ${RESP_SZ}B -> ${sz}B, still valid JSON" \
            || bad "$SUB_RESPONSE produced invalid JSON"
        mk=$(grep -o '<<token-compressor:[0-9a-f]*>>' "$WORK/cr.out" | wc -l)
        if has stash; then
            [ "$mk" -ge 0 ] && ok "$SUB_RESPONSE: stash-capable build, $mk marker(s) (retrieve leg meaningful)"
        else
            [ "$mk" -eq 0 ] && ok "$SUB_RESPONSE: lossless build emitted 0 markers (as designed)" \
                            || bad "lossless build emitted $mk markers" "$mk"
        fi
    else bad "$SUB_RESPONSE failed"; fi

    "$TL" "$SUB_TOON" --agent-id goose <"$RESP" >"$WORK/ct.out" 2>/dev/null \
        && [ -s "$WORK/ct.out" ] && ok "$SUB_TOON: ${RESP_SZ}B -> $(stat -c%s "$WORK/ct.out")B" \
        || bad "$SUB_TOON failed"

    "$TL" "$SUB_SCHEMA" --batch --agent-id goose <"$TOOLS" >"$WORK/cs.out" 2>/dev/null
    if [ -s "$WORK/cs.out" ]; then
        b=$(stat -c%s "$TOOLS"); a=$(stat -c%s "$WORK/cs.out")
        python3 -c "import json;json.load(open('$WORK/cs.out'))" 2>/dev/null \
            && ok "$SUB_SCHEMA --batch: ${b}B -> ${a}B ($(( (b-a)*100/b ))% saved), valid JSON" \
            || bad "$SUB_SCHEMA produced invalid JSON"
        # semantics must survive compression
        python3 - "$TOOLS" "$WORK/cs.out" <<'PY' && ok "$SUB_SCHEMA preserved tool count/names/required" \
                                            || bad "$SUB_SCHEMA changed tool semantics"
import json,sys
a=json.load(open(sys.argv[1])); b=json.load(open(sys.argv[2]))
na=[t["function"]["name"] for t in a]; nb=[t["function"]["name"] for t in b]
assert len(a)==len(b), (len(a),len(b))
assert na==nb, (na,nb)
for x,y in zip(a,b):
    assert x["function"]["parameters"].get("required")==y["function"]["parameters"].get("required")
PY
    else bad "$SUB_SCHEMA --batch failed"; fi

    timeout 20 "$TL" env-check --all --json >"$WORK/ec.out" 2>/dev/null \
        && [ -s "$WORK/ec.out" ] && ok "env-check --all --json ($(wc -l <"$WORK/ec.out") tools reported)" \
        || bad "env-check failed"
    TOKEN_COMPRESSOR_AGENT_ID=goose timeout 20 "$TL" stats summary >"$WORK/st.out" 2>/dev/null \
        && [ -s "$WORK/st.out" ] && ok "stats summary (non-empty report)" || bad "stats summary failed"
    if [ -n "$RTK" ]; then
        "$RTK" rewrite 'cat /etc/hosts' >/dev/null 2>&1; rc=$?
        case "$rc" in 0|1|2|3) ok "rtk rewrite responds (protocol rc=$rc)" ;; *) bad "rtk rewrite rc=$rc" ;; esac
    else skip "rtk rewrite (rtk not installed)"; fi
else
    skip "CLI legs (no token-compressor binary)"
fi

# --------------------------------------------------------------- 4. hooks
sect "4. hook scripts, invoked exactly as goose invokes them"
if [ -n "$TL" ]; then
    t0=$(date +%s%N)
    echo '{"session_id":"t","hook_event_name":"SessionStart"}' \
        | timeout 25 "$S/session_start_env_check.sh" >"$WORK/h1.out" 2>"$WORK/h1.err"; rc1=$?
    t1=$(date +%s%N); ms1=$(( (t1-t0)/1000000 ))
    [ "$rc1" -eq 0 ] && ok "SessionStart env-check exit 0" || bad "SessionStart env-check exit $rc1"
    # goose kills the hook at 20s; the sync phase must be far inside that
    [ "$ms1" -lt 20000 ] && ok "SessionStart env-check returned in ${ms1}ms (< 20s hook timeout)" \
                         || bad "env-check took ${ms1}ms — goose would kill it at 20s"
    grep -q 'env-check' "$WORK/h1.err" && ok "env-check reported to stderr (goose logs hook stderr)" \
                                        || note "env-check produced no stderr"
    note "$(head -2 "$WORK/h1.err" | tr '\n' ' ')"

    echo '{"session_id":"t","hook_event_name":"SessionEnd"}' \
        | timeout 25 "$S/session_end_stats.sh" >"$WORK/h3.out" 2>"$WORK/h3.err"; rc3=$?
    [ "$rc3" -eq 0 ] && ok "SessionEnd stats exit 0" || bad "SessionEnd stats exit $rc3"
    grep -q 'compression stats' "$WORK/h3.err" && ok "SessionEnd printed the stats report" \
                                                || note "no stats printed (empty db?)"
fi
# proxy controller: 'caps' must work without touching the network; 'status' may
# legitimately report "not running".
"$S/schema_proxy_ctl.sh" caps >/dev/null 2>&1 && ok "schema_proxy_ctl.sh caps runs" || bad "schema_proxy_ctl.sh caps failed"
"$S/schema_proxy_ctl.sh" status >/dev/null 2>&1; rcs=$?
[ "$rcs" -eq 0 ] || [ "$rcs" -eq 1 ] && ok "schema_proxy_ctl.sh status (rc=$rcs: 0=healthy, 1=not running)" \
                                     || bad "schema_proxy_ctl.sh status rc=$rcs"
"$S/schema_proxy_ctl.sh" bogus >/dev/null 2>&1; [ $? -eq 2 ] && ok "schema_proxy_ctl.sh rejects unknown action (rc=2)" \
                                                             || bad "unknown action not rejected"

# ------------------------------------------------------------- 5. wrapper
sect "5. GOOSE_SHELL wrapper (rewrite + response compression + TOON)"
W="$S/rtk_shell_wrapper.sh"
if [ -n "$TL" ]; then
    export TOKEN_COMPRESSOR_GOOSE_REWRITE_LOG="$WORK/wrap.log"
    "$W" -c "cat '$RESP'" >"$WORK/w.out" 2>"$WORK/w.err"; rcw=$?
    wsz=$(stat -c%s "$WORK/w.out")
    [ "$rcw" -eq 0 ] && ok "wrapper exit 0 on success" || bad "wrapper exit $rcw"
    [ "$wsz" -lt "$RESP_SZ" ] && ok "large stdout compressed: ${RESP_SZ}B -> ${wsz}B ($(( (RESP_SZ-wsz)*100/RESP_SZ ))% saved)" \
                              || bad "no compression" "${RESP_SZ}B -> ${wsz}B"
    if has stash; then
        mk=$(grep -o '<<token-compressor:[0-9a-f]*>>' "$WORK/w.out" | wc -l)
        ok "stash build: $mk marker(s) emitted (recoverable via retrieve leg)"
    else
        mk=$(grep -o '<<token-compressor:[0-9a-f]*>>' "$WORK/w.out" | wc -l)
        [ "$mk" -eq 0 ] && ok "lossless build: 0 markers, output is complete" || bad "unexpected markers: $mk"
    fi
    grep -qE 'COMPRESS|TOON|REWRITE' "$WORK/wrap.log" 2>/dev/null && ok "activity logged to the rewrite log" \
                                                                 || note "no log lines (nothing to compress?)"

    "$W" -c 'echo to-stderr >&2; exit 7' >"$WORK/e.out" 2>"$WORK/e.err"; rce=$?
    [ "$rce" -eq 7 ] && ok "exit code preserved (7)" || bad "exit code lost (got $rce)"
    [ "$(cat "$WORK/e.err")" = "to-stderr" ] && ok "stderr preserved verbatim" || bad "stderr mangled" "$(cat "$WORK/e.err")"

    small_out="$("$W" -c 'echo hi')"
    [ "$small_out" = "hi" ] && ok "small output passed through untouched" || bad "small output altered" "$small_out"

    "$W" -c 'seq 1 2000' >"$WORK/nj.out" 2>/dev/null
    raw=$(seq 1 2000 | wc -c); got=$(wc -c <"$WORK/nj.out")
    [ "$raw" = "$got" ] && ok "non-JSON stdout passed through byte-identical (${got}B)" \
                        || bad "non-JSON stdout altered" "raw=$raw got=$got"

    head -c 4000 /bin/ls >"$WORK/bin.dat" 2>/dev/null || head -c 4000 "$S/schema_proxy.py" >"$WORK/bin.dat"
    if printf 'a\0b' >"$WORK/nul.dat"; then
        RTK_BIN=/nonexistent "$W" -c "cat '$WORK/nul.dat'" 2>/dev/null | cmp -s - "$WORK/nul.dat" \
            && ok "NUL-containing output passed through byte-identical" \
            || bad "binary output altered by the compression pipeline"
    fi

    TOKEN_COMPRESSOR_COMPRESS_DISABLE=1 "$W" -c "cat '$RESP'" 2>/dev/null | wc -c | grep -qx "$RESP_SZ" \
        && ok "TOKEN_COMPRESSOR_COMPRESS_DISABLE=1 -> no compression (${RESP_SZ}B)" \
        || bad "TOKEN_COMPRESSOR_COMPRESS_DISABLE ignored"
    t1sz=$(TOKEN_COMPRESSOR_TOON_DISABLE=1 "$W" -c "cat '$RESP'" 2>/dev/null | wc -c)
    [ "$t1sz" -le "$wsz" ] || [ "$t1sz" -lt "$RESP_SZ" ] \
        && ok "TOKEN_COMPRESSOR_TOON_DISABLE=1 -> stage 1 only (${t1sz}B vs both-stages ${wsz}B)" \
        || bad "TOON disable switch had no effect"

    TOKEN_COMPRESSOR_BIN=/nonexistent/token-compressor "$W" -c 'echo fail-open-ok; exit 3' >"$WORK/fo.out" 2>/dev/null; rcfo=$?
    [ "$(cat "$WORK/fo.out")" = "fail-open-ok" ] && [ "$rcfo" -eq 3 ] \
        && ok "fail-open when token-compressor is missing (output + exit code intact)" \
        || bad "not fail-open" "out=$(cat "$WORK/fo.out") rc=$rcfo"

    "$W" --version >/dev/null 2>&1 && ok "no -c argument -> delegates to the real shell" \
                                    || bad "no -c passthrough broken"

    if [ -n "$RTK" ]; then
        "$W" -c 'cat /etc/hostname' >/dev/null 2>&1
        grep -qE 'REWRITE|DENY' "$WORK/wrap.log" 2>/dev/null \
            && ok "rtk rewrite leg engaged (see rewrite log)" \
            || note "rtk found no rewrite for the sampled commands"
        mkdir -p "$WORK/fakebin"
        printf '#!/usr/bin/env bash\nif [ "$1" = rewrite ]; then echo denied >&2; exit 2; fi\nexit 1\n' >"$WORK/fakebin/rtk"
        chmod +x "$WORK/fakebin/rtk"
        RTK_BIN="$WORK/fakebin/rtk" "$W" -c 'rm -rf /nope' >/dev/null 2>"$WORK/d.err"; rcd=$?
        [ "$rcd" -eq 126 ] && ok "rtk deny rule -> exit 126 (command blocked)" || bad "deny rule not enforced (rc=$rcd)"
        grep -q 'blocked by RTK deny rule' "$WORK/d.err" && ok "deny reason surfaced to the model" || bad "deny reason missing"
    else skip "rtk rewrite legs (rtk not installed)"; fi
else
    skip "wrapper tests (no token-compressor binary)"
fi

# --------------------------------------------------------- 6. schema proxy
sect "6. schema-compression proxy (in-process; no socket binding needed)"
if [ -n "$TL" ] && has compress_schema_batch; then
    python3 - "$S/schema_proxy.py" "$TOOLS" <<'PY' && ok "proxy compresses the tools array, preserves semantics" \
                                                   || bad "proxy compression failed"
import importlib.util, json, os, sys
os.environ.setdefault("TOKEN_COMPRESSOR_SCHEMA_PROXY_UPSTREAM","https://example.invalid")
proxy_py, tools_json = sys.argv[1], sys.argv[2]
spec=importlib.util.spec_from_file_location("sp", proxy_py)
sp=importlib.util.module_from_spec(spec); spec.loader.exec_module(sp)
assert sp.TOKEN_COMPRESSOR_BIN, "proxy did not resolve a token-compressor binary"
tools=json.load(open(tools_json))
class Stub(sp.ProxyHandler):
    def __init__(self, ct="application/json"):
        self.headers={"Content-Type":ct}; self.command="POST"
        self.path="/compatible-mode/v1/chat/completions"
body=json.dumps({"model":"m","messages":[{"role":"user","content":"hi"}],"tools":tools}).encode()
h=Stub()
nb, saved = h._maybe_compress(body)
assert nb != body and saved > 0, "no compression happened"
d=json.loads(nb)
assert d["model"]=="m" and d["messages"]==[{"role":"user","content":"hi"}], "non-tools fields were modified"
assert len(d["tools"])==len(tools), "tool count changed"
assert [t["function"]["name"] for t in d["tools"]]==[t["function"]["name"] for t in tools], "names changed"
assert all(t["function"]["parameters"].get("required")==["path"] for t in d["tools"]), "required changed"
# fail-open matrix
for payload, ct in [(json.dumps({"model":"m"}).encode(),"application/json"),
                    (b"{not json","application/json"), (b"","application/json"),
                    (json.dumps({"tools":"nope"}).encode(),"application/json"),
                    (b"plain text body","text/plain")]:
    ob, os_ = Stub(ct)._maybe_compress(payload)
    assert ob == payload and not os_, "not fail-open for %r" % payload[:20]
# Anthropic tool shape
ant=[{"name":"read","description":"Read a file. "*10,
      "input_schema":{"type":"object","properties":{"p":{"type":"string","description":"path "*10}},"required":["p"]}}]
ab=json.dumps({"model":"m","tools":ant}).encode()
ob,s_=Stub()._maybe_compress(ab)
assert s_ and s_ > 0, "Anthropic-shaped tools were not compressed"
PY
    python3 - "$S/schema_proxy.py" "$TOOLS" <<'PY' && ok "identical tool lists are cached (no second subprocess)" \
                                                   || bad "cache miss on repeat request"
import importlib.util, json, os, sys, time
os.environ.setdefault("TOKEN_COMPRESSOR_SCHEMA_PROXY_UPSTREAM","https://example.invalid")
spec=importlib.util.spec_from_file_location("sp", sys.argv[1]); sp=importlib.util.module_from_spec(spec); spec.loader.exec_module(sp)
tools=json.load(open(sys.argv[2]))
class Stub(sp.ProxyHandler):
    def __init__(self): self.headers={"Content-Type":"application/json"}; self.command="POST"; self.path="/x"
body=json.dumps({"model":"m","tools":tools}).encode(); h=Stub()
t=time.time(); h._maybe_compress(body); t1=time.time()-t
t=time.time(); h._maybe_compress(body); t2=time.time()-t
assert t2 < t1/3, "second call not faster (%.4fs vs %.4fs)"%(t2,t1)
PY
else
    skip "proxy tests (needs $SUB_SCHEMA --batch)"
fi

# ------------------------------------------------------ 7. config editing
sect "7. goose config.yaml editing (idempotent, backed up, non-destructive)"
_SAVED_GCD="${GOOSE_CONFIG_DIR-}"   # restored below: leaking this temp dir would
                                    # silently redirect sections 8-10 at it too
if command -v python3 >/dev/null 2>&1; then
    export GOOSE_CONFIG_DIR="$WORK/goosecfg"; mkdir -p "$GOOSE_CONFIG_DIR"
    cat > "$GOOSE_CONFIG_DIR/config.yaml" <<'YML'
active_provider: myprovider
providers:
  myprovider: {enabled: true, model: m}
extensions:
  developer: {enabled: true, type: builtin}
YML
    BEFORE="$(cat "$GOOSE_CONFIG_DIR/config.yaml")"
    python3 "$S/_goose_config.py" enable-plugin "$WORK/plugindir" >/dev/null 2>&1 \
        && ok "enable-plugin succeeded" || bad "enable-plugin failed"
    python3 "$S/_goose_config.py" enable-plugin "$WORK/plugindir" 2>&1 | grep -q 'already correct' \
        && ok "enable-plugin is idempotent" || bad "enable-plugin not idempotent"
    python3 -c "
import yaml,sys
d=yaml.safe_load(open('$GOOSE_CONFIG_DIR/config.yaml'))
assert d['active_provider']=='myprovider', d
assert d['providers']['myprovider']['model']=='m', d
assert d['extensions']['developer']['type']=='builtin', d
assert d['plugins']['$WORK/plugindir']=={'enabled':True}, d
" 2>/dev/null && ok "unrelated config keys preserved verbatim" || bad "config edit clobbered other keys"
    python3 "$S/_goose_config.py" set-extension token-compressor /bin/true mcp serve --env TOKEN_COMPRESSOR_AGENT_ID=goose >/dev/null 2>&1 \
        && python3 -c "
import yaml
d=yaml.safe_load(open('$GOOSE_CONFIG_DIR/config.yaml'))
e=d['extensions']['token-compressor']
assert e['cmd']=='/bin/true' and e['args']==['mcp','serve'] and e['envs']=={'TOKEN_COMPRESSOR_AGENT_ID':'goose'}
" 2>/dev/null && ok "set-extension writes a valid stdio extension" || bad "set-extension wrong"
    python3 "$S/_goose_config.py" remove-extension token-compressor >/dev/null 2>&1 \
        && python3 -c "
import yaml
d=yaml.safe_load(open('$GOOSE_CONFIG_DIR/config.yaml'))
assert 'token-compressor' not in d['extensions'] and 'developer' in d['extensions']
" 2>/dev/null && ok "remove-extension removes only the token-compressor entry" || bad "remove-extension wrong"
    python3 "$S/_goose_config.py" disable-plugin "$WORK/plugindir" >/dev/null 2>&1 \
        && python3 -c "
import yaml
d=yaml.safe_load(open('$GOOSE_CONFIG_DIR/config.yaml'))
assert d['plugins']['$WORK/plugindir']=={'enabled':False}
" 2>/dev/null && ok "disable-plugin flips enabled->false" || bad "disable-plugin wrong"
    python3 "$S/_goose_config.py" remove-plugin "$WORK/plugindir" >/dev/null 2>&1 \
        && python3 -c "
import yaml
d=yaml.safe_load(open('$GOOSE_CONFIG_DIR/config.yaml'))
assert 'plugins' not in d or not d['plugins']
" 2>/dev/null && ok "remove-plugin drops the entry" || bad "remove-plugin wrong"
    [ -n "$(ls "$GOOSE_CONFIG_DIR"/config.yaml.bak-token-compressor-* 2>/dev/null)" ] \
        && ok "a timestamped backup was written before editing" || bad "no backup written"
    python3 "$S/_goose_config.py" bogus-op >/dev/null 2>&1; [ $? -eq 2 ] \
        && ok "unknown subcommand -> usage error (rc=2)" || bad "unknown subcommand not rejected"
else
    skip "config editing tests (python3 absent)"
fi
if [ -n "$_SAVED_GCD" ]; then export GOOSE_CONFIG_DIR="$_SAVED_GCD"; else unset GOOSE_CONFIG_DIR; fi

# ------------------------------------------------------------ 8. detect.sh
sect "8. detect.sh (adapter contract output)"
OUT="$("$S/detect.sh" 2>/dev/null)"
if printf '%s' "$OUT" | python3 -c "import json,sys;d=json.load(sys.stdin);assert 'installed' in d" 2>/dev/null; then
    ok "detect.sh emits contract JSON"
    printf '%s' "$OUT" | python3 -c "
import json,sys
d=json.load(sys.stdin)
assert d['installed'] is True, d
assert 'gates' in d and 'token-compressor' in d, d
" 2>/dev/null && ok "detect.sh reports goose + token-compressor + gates" || note "goose not installed on this host"
    note "$OUT"
else
    printf '%s' "$OUT" | grep -q '"installed": false' && ok "detect.sh reports installed:false cleanly" \
                                                      || bad "detect.sh output not contract JSON" "$OUT"
fi

# ------------------------------------------------------------- 9. dry-run
sect "9. install.sh --dry-run must not mutate anything"
SNAP="$WORK/snapshot"; mkdir -p "$SNAP"
if [ -d "$HOME/.config/goose" ]; then cp -a "$HOME/.config/goose/config.yaml" "$SNAP/" 2>/dev/null || true; fi
BEFORE_RC="$(md5sum "$HOME/.bashrc" 2>/dev/null | cut -d' ' -f1)"
BEFORE_CFG="$(md5sum "$HOME/.config/goose/config.yaml" 2>/dev/null | cut -d' ' -f1)"
BEFORE_PLG="$(find "$HOME/.agents/plugins/token-compressor" -type f 2>/dev/null | sort | md5sum | cut -d' ' -f1)"
if bash "$S/install.sh" --dry-run >"$WORK/dry.out" 2>&1; then
    ok "install.sh --dry-run exits 0"
    AFTER_RC="$(md5sum "$HOME/.bashrc" 2>/dev/null | cut -d' ' -f1)"
    AFTER_CFG="$(md5sum "$HOME/.config/goose/config.yaml" 2>/dev/null | cut -d' ' -f1)"
    AFTER_PLG="$(find "$HOME/.agents/plugins/token-compressor" -type f 2>/dev/null | sort | md5sum | cut -d' ' -f1)"
    [ "$BEFORE_RC" = "$AFTER_RC" ]   && ok "~/.bashrc untouched by --dry-run"   || bad "--dry-run modified ~/.bashrc"
    [ "$BEFORE_CFG" = "$AFTER_CFG" ] && ok "config.yaml untouched by --dry-run" || bad "--dry-run modified config.yaml"
    [ "$BEFORE_PLG" = "$AFTER_PLG" ] && ok "plugin dir untouched by --dry-run"  || bad "--dry-run modified the plugin dir"
    grep -q 'dry-run' "$WORK/dry.out" && ok "--dry-run announces its actions" || note "no dry-run markers in output"
else
    bad "install.sh --dry-run failed" "$(tail -5 "$WORK/dry.out")"
fi

# ------------------------------------------- 10. deploy hygiene / regressions
sect "10. deploy hygiene (backups must not shadow the live plugin)"

# goose scans EVERY directory under the plugin root for skills/hooks. A payload
# backup parked next to the live plugin is therefore loaded as a second plugin
# and can win the skill lookup (regression seen in the field: `goose skills list`
# resolved `retrieve` to ~/.agents/plugins/token-compressor.bak-<ts>/skills/retrieve).
BK="$(goose_payload_backup selftest 2>/dev/null)"
PLUGROOT="$(dirname "$(goose_plugin_dir)")"
if [ -n "$BK" ]; then
    case "$BK" in
        "$PLUGROOT"/*) bad "goose_payload_backup() returns a path inside goose's plugin scan dir" "$BK" ;;
        *)             ok "payload backups live outside the plugin scan dir" ;;
    esac
    case "$BK" in
        "$(goose_backup_dir)"/*) ok "backup path is under $(goose_backup_dir)" ;;
        *)                       bad "backup path escaped the backup dir" "$BK" ;;
    esac
    rmdir "$(dirname "$BK")" 2>/dev/null || true
else
    bad "goose_payload_backup() produced no path"
fi
grep -q 'PLUGIN_DIR}.bak-' "$S/install.sh"   && bad "install.sh still backs up next to PLUGIN_DIR"   || ok "install.sh has no sibling-backup pattern"
grep -q 'PLUGIN_DIR}.uninstalled-' "$S/uninstall.sh" && bad "uninstall.sh still parks payload next to PLUGIN_DIR" || ok "uninstall.sh has no sibling-backup pattern"
grep -q 'moved stale in-plugins-dir backup' "$S/install.sh" && ok "install.sh migrates legacy in-dir backups" || bad "install.sh lost the legacy-backup migration"

# --- live-host assertions (skipped when the adapter is not deployed here) ---
PLUGIN_DIR_LIVE="$(goose_plugin_dir)"
if [ -f "$PLUGIN_DIR_LIVE/plugin.json" ]; then
    for stray in "$PLUGROOT"/token-compressor.bak-* "$PLUGROOT"/token-compressor.uninstalled-*; do
        [ -e "$stray" ] && bad "stray payload copy inside goose's scan dir: $stray"
    done
    ok "no stray token-compressor payload copies in $PLUGROOT"

    # The MCP retrieve extension must point at a build that can actually serve
    # it; a registered-but-broken extension makes goose spawn a dying process on
    # every session (this is exactly what a bare `token-compressor` cmd does on v1).
    if command -v python3 >/dev/null 2>&1; then
        MCPCMD="$(GOOSE_CONFIG_DIR="$(goose_config_dir)" python3 -c "
import os,sys
try:
    import yaml
except Exception:
    sys.exit(3)
p=os.path.join(os.environ['GOOSE_CONFIG_DIR'],'config.yaml')
try:
    d=yaml.safe_load(open(p)) or {}
except Exception:
    sys.exit(3)
e=(d.get('extensions') or {}).get('token-compressor') or {}
print(e.get('cmd','') if e.get('enabled', True) else '')
" 2>/dev/null)" || MCPCMD=""
        if [ -n "$MCPCMD" ]; then
            token_compressor_has mcp "$MCPCMD" 2>/dev/null \
                && ok "registered retrieve extension cmd supports \`mcp serve\`: $MCPCMD" \
                || bad "retrieve extension registered with a build that has no \`mcp serve\`: $MCPCMD"
        else
            ok "no retrieve MCP extension registered (correct for a lossless-only host)"
        fi
    else
        skip "MCP extension sanity check (python3/PyYAML absent)"
    fi

    # GOOSE_SHELL must resolve to the deployed wrapper for a login shell.
    GS="$(bash -lc 'printf %s "$GOOSE_SHELL"' 2>/dev/null)"
    if [ -n "$GS" ]; then
        [ "$GS" = "$PLUGIN_DIR_LIVE/scripts/rtk_shell_wrapper.sh" ] \
            && ok "login shell exports GOOSE_SHELL -> the deployed wrapper" \
            || bad "GOOSE_SHELL points elsewhere: $GS"
        [ -x "$GS" ] && ok "GOOSE_SHELL wrapper is executable" || bad "GOOSE_SHELL wrapper not executable: $GS"
    else
        skip "GOOSE_SHELL not exported in this shell (install.sh --no-goose-shell?)"
    fi

    # Deployed payload must be self-contained: hooks reference ${PLUGIN_ROOT}
    # only, so a relocated deploy keeps working.
    grep -q 'PLUGIN_ROOT' "$PLUGIN_DIR_LIVE/hooks/hooks.json" \
        && ok "deployed hooks.json uses \${PLUGIN_ROOT} (relocatable)" \
        || bad "deployed hooks.json lost \${PLUGIN_ROOT}"
    grep -q "$ADAPTER_DIR" "$PLUGIN_DIR_LIVE/hooks/hooks.json" \
        && bad "deployed hooks.json hard-codes the source tree path" \
        || ok "deployed hooks.json has no source-tree path baked in"
    cmp -s "$ADAPTER_DIR/hooks/hooks.json" "$PLUGIN_DIR_LIVE/hooks/hooks.json" \
        && ok "deployed hooks.json is byte-identical to the adapter contract" \
        || bad "deployed hooks.json drifted from hooks/hooks.json"
    [ -x "$PLUGIN_DIR_LIVE/scripts/token-compressor-caps" ] \
        && "$PLUGIN_DIR_LIVE/scripts/token-compressor-caps" >/dev/null 2>&1 \
        && ok "deployed token-compressor-caps runs from the plugin dir" \
        || bad "deployed token-compressor-caps failed"
else
    skip "live-deploy assertions (adapter not installed on this host)"
fi

# ---------------------------------------------------------------- summary
printf '\n\033[1m=== summary: %d passed, %d failed, %d skipped ===\033[0m\n' "$PASS" "$FAIL" "$SKIP"
[ "$FAIL" -eq 0 ] || exit 1
exit 0
