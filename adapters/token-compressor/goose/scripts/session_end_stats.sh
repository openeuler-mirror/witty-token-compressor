#!/usr/bin/env bash
# Copyright (c) KylinSoft Co., Ltd. 2026.All rights reserved.
# witty-token-compressor is licensed under MIT LICENSE.
# See LICENSE file for more details.

# TokenCompressor goose adapter — SessionEnd hook: compression stats report.
#
# Prints the token-compressor savings accumulated for agent id "goose" (chars/tokens
# saved by response-compress / schema-compress / TOON, plus rewrite activity).
# Observation-only; failures never affect session shutdown.
set -uo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
# shellcheck source=./_common.sh
. "$SCRIPT_DIR/_common.sh"

TOKEN_COMPRESSOR_BIN="$(token_compressor_bin 2>/dev/null)" || TOKEN_COMPRESSOR_BIN=""
[ -n "$TOKEN_COMPRESSOR_BIN" ] || exit 0

# Drain the stdin JSON payload (session_id etc.); `stats summary` has no
# per-session filter, so the report is global for this agent id.
cat >/dev/null 2>&1 || true

token_compressor_has stats_summary "$TOKEN_COMPRESSOR_BIN" || exit 0

stats="$(TOKEN_COMPRESSOR_AGENT_ID=goose "$TOKEN_COMPRESSOR_BIN" stats summary 2>/dev/null)" || exit 0
if [ -n "$stats" ]; then
  printf '[token-compressor] compression stats at session end (binary %s, v%s):\n%s\n' \
    "$(basename "$TOKEN_COMPRESSOR_BIN")" "$(token_compressor_version "$TOKEN_COMPRESSOR_BIN")" "$stats" >&2
fi
exit 0
