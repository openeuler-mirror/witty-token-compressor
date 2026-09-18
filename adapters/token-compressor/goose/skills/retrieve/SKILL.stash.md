---
name: retrieve
description: Recover original content from <<token-compressor:HASH>> stash markers left by token-compressor compression, and use the token-compressor CLI to save tokens on large shell output.
---

# TokenCompressor retrieve & compression

TokenCompressor compresses large tool payloads and replaces elided content with a
stash marker of the form `<<token-compressor:HASH>>` (HASH is a 24-hex key). The
original content stays in a local stash database and can be recovered on
demand.

## When to retrieve

- A tool result contains a `<<token-compressor:HASH>>` marker, or a note such as
  "content stashed / truncated, retrieve with token-compressor".
- You need the full original data that was elided (exact strings, array
  elements, deep structure) to complete the task.

## How to retrieve

1. Preferred: call the `token_compressor__token_compressor_retrieve` tool with the marker
   text or the bare 24-hex hash as the `hash` argument. The tool extracts the
   marker automatically.
2. Fallback (if the token-compressor extension is disabled): run in the shell:
   `token-compressor retrieve '<HASH or marker text>'`

Retrieve lazily: only when the elided content is actually needed. Do not
retrieve preemptively.

## Saving tokens in shell commands

Note: shell output is already compressed automatically — large JSON stdout
arrives pre-truncated with `<<token-compressor:HASH>>` markers. Do not add extra
piping for ordinary shell commands; only use the pipes below when reading
large files directly or when the automatic pass was disabled.

When a shell command will print large structured data (JSON logs, API
responses, big config dumps), pipe it through token-compressor so only a compact
summary enters the conversation:

- JSON truncation + stash: `... | token-compressor response-compress --agent-id goose`
- Table-like JSON to TOON: `... | token-compressor toon --agent-id goose`

(Older builds name these `compress-response` / `compress-toon`; `token-compressor --help`
shows which spelling the installed build accepts.)

The compressed output carries `<<token-compressor:HASH>>` markers you can retrieve
later with the steps above. Skip this for small outputs (< ~200 chars) or
plain-text files read directly.
