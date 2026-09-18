---
name: retrieve
description: How token-compressor already saves tokens on goose shell output, and how to compress large files or API responses on demand. Compression is lossless (semantics-preserving hard rules), so nothing is ever elided and no recovery step exists.
---

# TokenCompressor compression on goose

TokenCompressor is active in this session. Two things already happen automatically,
without any action from you:

1. **Tool schemas are compressed** before each request (a local proxy rewrites
   the `tools` array). You will simply see fewer tokens spent on tool
   definitions.
2. **Shell output is compressed.** Every command run through the developer
   shell has its stdout passed through `token-compressor response-compress` and, when
   that helps, `token-compressor toon`; the shortest result is what reaches
   you. Commands are also rewritten to cheaper equivalents via `rtk`.

## Important: this build is lossless

The installed token-compressor build applies **semantics-preserving hard rules only**
— it strips `null` values, empty strings and empty arrays, and encodes uniform
JSON tables as TOON. **It never truncates.** Therefore:

- No content is ever elided or replaced by a placeholder.
- You will **never** see `<<token-compressor:HASH>>` markers.
- There is no retrieve/recovery step, and no `token_compressor_retrieve` tool. Do not
  look for one or wait for it.
- A compressed result is complete. Do not re-run a command just to "get the
  full output" — you already have it.

TOON output looks like `items[120]{id,path,size}` followed by comma-separated
rows; it is a compact table encoding, directly readable. Expand it mentally,
not with a tool.

## Compressing on demand

Shell output is already handled. Use these pipes only when reading large data
**outside** the automatic path (e.g. a huge file, or an API response you fetched
yourself) and you want just a compact form in the conversation:

- JSON → compact JSON (strips nulls/empties):
  `... | token-compressor response-compress --agent-id goose`
- JSON table → TOON (best for uniform record arrays, often the biggest win):
  `... | token-compressor toon --agent-id goose`

Older token-compressor builds name these `compress-response` / `compress-toon`; if the
canonical name is rejected, use that spelling instead (`token-compressor --help` lists
what this build accepts).
- Revert TOON back to JSON when you need the original shape:
  `... | token-compressor decompress-toon`

Skip all of this for small outputs (under ~200 characters) or plain text.

## Checking the savings

`token-compressor stats summary` reports characters and tokens saved so far, broken
down by operation. A summary is also printed automatically at session end.
