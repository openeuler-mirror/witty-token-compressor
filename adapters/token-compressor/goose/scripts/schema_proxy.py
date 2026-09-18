#!/usr/bin/env python3
"""TokenCompressor schema-compression proxy for goose.

goose has no pre-model hook, so this plugin-managed proxy sits between goose
(ANTHROPIC_HOST) and the upstream Anthropic-style API. Outbound request bodies
are inspected; when a JSON request carries a "tools" array, the tool input
schemas are compressed via `token-compressor schema-compress --batch` before the
request is forwarded. Everything else — and ALL response traffic, including
SSE streams — is passed through untouched.

Fail-open by design: any error (parse failure, token-compressor unavailable, upstream
problem) falls back to forwarding the original bytes.

Loopback-only: binds 127.0.0.1, so API credentials cross at most one
unencrypted hop on the loopback interface before the proxy re-establishes
TLS to the upstream.

Environment overrides (also honored from ~/.token-compressor/schema_proxy.env when
started via schema_proxy_ctl.sh):
  TOKEN_COMPRESSOR_SCHEMA_PROXY_PORT        listen port (default 8787)
  TOKEN_COMPRESSOR_SCHEMA_PROXY_UPSTREAM    upstream base URL
                                     (default https://token-plan.cn-beijing.maas.aliyuncs.com)
  TOKEN_COMPRESSOR_SCHEMA_PROXY_AGENT_ID    agent id passed to schema-compress (default goose)
  TOKEN_COMPRESSOR_SCHEMA_PROXY_TOKEN_COMPRESSOR_BIN  path to the token-compressor binary
"""

import hashlib
import http.client
import json
import os
import shutil
import ssl
import subprocess
import sys
import threading
from collections import OrderedDict
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlparse

BIND_ADDR = "127.0.0.1"
PORT = int(os.environ.get("TOKEN_COMPRESSOR_SCHEMA_PROXY_PORT", "8787"))
UPSTREAM = os.environ.get(
    "TOKEN_COMPRESSOR_SCHEMA_PROXY_UPSTREAM",
    "https://token-plan.cn-beijing.maas.aliyuncs.com",
).rstrip("/")
AGENT_ID = os.environ.get("TOKEN_COMPRESSOR_SCHEMA_PROXY_AGENT_ID", "goose")
DEBUG = os.environ.get("TOKEN_COMPRESSOR_SCHEMA_PROXY_DEBUG") == "1"
HEALTH_PATH = "/__token_compressor_health__"
CACHE_MAX = 512
COMPRESS_TIMEOUT = 20
CONNECT_TIMEOUT = 30

_up = urlparse(UPSTREAM)
UPSTREAM_SCHEME = _up.scheme or "https"
UPSTREAM_HOST = _up.hostname or "token-plan.cn-beijing.maas.aliyuncs.com"
UPSTREAM_PORT = _up.port or (443 if UPSTREAM_SCHEME == "https" else 80)

_stats_lock = threading.Lock()
_stats = {"requests": 0, "compressed": 0, "bytes_saved": 0}
_cache = OrderedDict()  # sha256(tools json) -> compressed tools list


def log(msg):
    print(msg, file=sys.stderr, flush=True)


def debug(msg):
    if DEBUG:
        log(f"[token-compressor-proxy] DEBUG {msg}")


def _load_goose_env():
    """Honour ~/.token-compressor/goose.env so a pinned build (TOKEN_COMPRESSOR_BIN=...) is
    used by the proxy exactly as it is by the hooks and the GOOSE_SHELL
    wrapper. Mirrors _common.sh::_token_compressor_source_env_once. Best-effort:
    a malformed line is skipped, never fatal (the proxy must fail open)."""
    path = os.path.join(
        os.environ.get("TOKEN_COMPRESSOR_DATA_DIR", os.path.expanduser("~/.token-compressor")),
        "goose.env",
    )
    try:
        with open(path, encoding="utf-8") as fh:
            for line in fh:
                line = line.strip()
                if not line or line.startswith("#") or "=" not in line:
                    continue
                line = line[7:] if line.startswith("export ") else line
                key, _, val = line.partition("=")
                key, val = key.strip(), val.strip().strip('"').strip("'")
                if key and key not in os.environ:
                    os.environ[key] = val
    except OSError:
        pass


def resolve_token_compressor():
    # 1. explicit pin (schema_proxy_ctl.sh exports this after resolving via
    #    _common.sh, so the whole adapter agrees on one binary)
    env_bin = os.environ.get("TOKEN_COMPRESSOR_SCHEMA_PROXY_TOKEN_COMPRESSOR_BIN")
    if env_bin and os.access(env_bin, os.X_OK):
        return env_bin
    if env_bin and shutil.which(env_bin):
        return shutil.which(env_bin)
    # 2. PATH: the version dispatcher first (it honours TOKEN_COMPRESSOR_VERSION,
    #    defaulting to v1), then the explicit versioned builds
    for name in ("token-compressor", "token-compressor-v1", "token-compressor-v0"):
        found = shutil.which(name)
        if found:
            return found
    # 3. well-known install prefixes
    for candidate in (
        os.path.expanduser("~/.local/bin/token-compressor"),
        os.path.expanduser("~/.local/bin/token-compressor-v1"),
        "/usr/bin/token-compressor",
        os.path.expanduser("~/.local/share/anolisa/token-compressor/token-compressor"),
        os.path.expanduser("~/.local/lib/anolisa/token-compressor/token-compressor"),
        "/usr/lib/anolisa/token-compressor/token-compressor",
        "/usr/libexec/anolisa/token-compressor/token-compressor",
    ):
        if os.access(candidate, os.X_OK):
            return candidate
    return None


_load_goose_env()
TOKEN_COMPRESSOR_BIN = resolve_token_compressor()

# Which spelling of the schema-compression subcommand the resolved build
# accepts. The CLI renamed `compress-schema` -> `schema-compress` and keeps the
# old name as a visible alias for exactly one release, so both spellings exist
# in the wild (self-built v1: canonical; anolisa-official v0: legacy only).
# Probed lazily and memoised per binary — the proxy compresses on every request
# and must not spawn `--help` more than once per build.
_schema_subcmd_cache = {}


def schema_subcmd():
    if not TOKEN_COMPRESSOR_BIN:
        return None
    if TOKEN_COMPRESSOR_BIN in _schema_subcmd_cache:
        return _schema_subcmd_cache[TOKEN_COMPRESSOR_BIN]
    name = None
    for cand in ("schema-compress", "compress-schema"):
        try:
            proc = subprocess.run([TOKEN_COMPRESSOR_BIN, cand, "--help"],
                                  capture_output=True, text=True, timeout=5)
        except Exception:
            continue
        if proc.returncode == 0:
            name = cand
            break
    _schema_subcmd_cache[TOKEN_COMPRESSOR_BIN] = name
    return name


def token_compressor_version():
    """Best-effort `x.y.z` of the resolved build, for the health endpoint."""
    if not TOKEN_COMPRESSOR_BIN:
        return None
    try:
        out = subprocess.run([TOKEN_COMPRESSOR_BIN, "--version"], capture_output=True,
                             text=True, timeout=5)
        import re as _re
        m = _re.search(r"\d+\.\d+\.\d+", out.stdout + out.stderr)
        return m.group(0) if m else None
    except Exception:
        return None


TOKEN_COMPRESSOR_VERSION = token_compressor_version()


def compress_tools(tools):
    """Return compressed tools list, or None when compression is not applied."""
    if TOKEN_COMPRESSOR_BIN is None:
        return None
    subcmd = schema_subcmd()
    if subcmd is None:
        debug("no schema-compress subcommand on this build; passing through")
        return None
    try:
        payload = json.dumps(tools, ensure_ascii=False, separators=(",", ":"))
        key = hashlib.sha256(payload.encode("utf-8")).hexdigest()
        with _stats_lock:
            if key in _cache:
                _cache.move_to_end(key)
                debug(f"cache hit ({len(tools)} tools)")
                return _cache[key]
        proc = subprocess.run(
            [TOKEN_COMPRESSOR_BIN, subcmd, "--batch", "--agent-id", AGENT_ID],
            input=payload,
            capture_output=True,
            text=True,
            timeout=COMPRESS_TIMEOUT,
        )
        if proc.returncode != 0 or not proc.stdout.strip():
            debug(f"{subcmd} exit={proc.returncode} stderr={proc.stderr.strip()[:200]}")
            return None
        out = json.loads(proc.stdout)
        if not isinstance(out, list) or len(out) != len(tools):
            debug(f"{subcmd} returned malformed output")
            return None
        out_payload = json.dumps(out, ensure_ascii=False, separators=(",", ":"))
        if len(out_payload) >= len(payload):
            debug(f"no savings ({len(tools)} tools, {len(payload)}B -> {len(out_payload)}B)")
            return None  # no savings; keep original
        with _stats_lock:
            _cache[key] = out
            while len(_cache) > CACHE_MAX:
                _cache.popitem(last=False)
        return out
    except Exception as exc:  # fail-open
        log(f"[token-compressor-proxy] compress error (passing through): {exc}")
        return None


class ProxyHandler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, fmt, *args):  # silence default access log
        pass

    # ---- request plumbing -------------------------------------------------

    def _read_body(self):
        te = (self.headers.get("Transfer-Encoding") or "").lower()
        if "chunked" in te:
            body = b""
            while True:
                line = self.rfile.readline().strip()
                if not line:
                    break
                size = int(line.split(b";")[0], 16)
                if size == 0:
                    self.rfile.readline()  # trailing CRLF; trailers ignored
                    return body
                body += self.rfile.read(size)
                self.rfile.readline()
            return body
        length = int(self.headers.get("Content-Length") or 0)
        return self.rfile.read(length) if length > 0 else b""

    def _maybe_compress(self, body):
        """Return (body, saved_bytes). saved_bytes is 0 when nothing changed."""
        if TOKEN_COMPRESSOR_BIN is None:
            return body, 0
        ctype = (self.headers.get("Content-Type") or "").lower()
        if "json" not in ctype:
            debug(f"{self.command} {self.path}: skip (content-type={ctype or 'none'})")
            return body, 0
        try:
            doc = json.loads(body)
        except Exception:
            debug(f"{self.command} {self.path}: skip (body not JSON)")
            return body, 0
        if not isinstance(doc, dict):
            return body, 0
        tools = doc.get("tools")
        if not isinstance(tools, list) or not tools:
            debug(f"{self.command} {self.path}: skip (no tools array)")
            return body, 0
        if not all(isinstance(t, dict) for t in tools):
            return body, 0
        debug(f"{self.command} {self.path}: compressing {len(tools)} tools")
        compressed = compress_tools(tools)
        if compressed is None:
            return body, 0
        doc["tools"] = compressed
        new_body = json.dumps(doc, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
        if len(new_body) >= len(body):
            return body, 0
        return new_body, len(body) - len(new_body)

    # ---- forwarding --------------------------------------------------------

    def _forward(self):
        with _stats_lock:
            _stats["requests"] += 1

        if self.command == "GET" and self.path == HEALTH_PATH:
            self._health()
            return

        body = self._read_body()
        if self.command in ("POST", "PUT", "PATCH") and body:
            original_len = len(body)
            body, saved = self._maybe_compress(body)
            if saved > 0:
                with _stats_lock:
                    _stats["compressed"] += 1
                    _stats["bytes_saved"] += saved
                log(
                    f"[token-compressor-proxy] COMPRESS {self.path} | "
                    f"before={original_len}B after={len(body)}B saved={saved}B"
                )

        headers = {}
        for key, value in self.headers.items():
            lk = key.lower()
            if lk in ("host", "content-length", "transfer-encoding", "connection"):
                continue
            headers[key] = value
        if body:
            headers["Content-Length"] = str(len(body))

        try:
            if UPSTREAM_SCHEME == "https":
                conn = http.client.HTTPSConnection(
                    UPSTREAM_HOST,
                    UPSTREAM_PORT,
                    timeout=CONNECT_TIMEOUT,
                    context=ssl.create_default_context(),
                )
            else:
                conn = http.client.HTTPConnection(
                    UPSTREAM_HOST, UPSTREAM_PORT, timeout=CONNECT_TIMEOUT
                )
            conn.request(self.command, self.path, body=body or None, headers=headers)
            resp = conn.getresponse()
        except Exception as exc:
            log(f"[token-compressor-proxy] upstream error for {self.path}: {exc}")
            self.send_error(502, "token-compressor proxy: upstream unreachable")
            return

        # No read timeout while streaming (SSE responses can be long-lived).
        try:
            conn.sock.settimeout(None)
        except Exception:
            pass

        self.send_response(resp.status)
        content_length = None
        fwd_headers = []
        for key, value in resp.getheaders():
            lk = key.lower()
            if lk in ("transfer-encoding", "connection", "keep-alive"):
                continue
            if lk == "content-length":
                content_length = int(value)
            fwd_headers.append((key, value))
        if content_length is None:
            # Streaming (SSE) or read-until-EOF: declare chunked framing.
            fwd_headers.append(("Transfer-Encoding", "chunked"))
        for key, value in fwd_headers:
            self.send_header(key, value)
        self.send_header("Connection", "close")
        self.end_headers()
        self.close_connection = True

        try:
            if content_length is not None:
                remaining = content_length
                while remaining > 0:
                    chunk = resp.read(min(65536, remaining))
                    if not chunk:
                        break
                    self.wfile.write(chunk)
                    remaining -= len(chunk)
            else:
                # Chunked or read-until-EOF upstream: re-emit as chunked.
                while True:
                    chunk = resp.read(65536)
                    if not chunk:
                        break
                    self.wfile.write(b"%x\r\n%s\r\n" % (len(chunk), chunk))
                self.wfile.write(b"0\r\n\r\n")
        except (BrokenPipeError, ConnectionResetError):
            pass
        finally:
            try:
                conn.close()
            except Exception:
                pass

    def _health(self):
        with _stats_lock:
            payload = {
                "status": "ok",
                "upstream": UPSTREAM,
                "agent_id": AGENT_ID,
                "token_compressor_bin": TOKEN_COMPRESSOR_BIN,
                "token_compressor_version": TOKEN_COMPRESSOR_VERSION,
                "compression": f"{schema_subcmd() or 'schema-compress'} --batch "
                               "(lossless hard rules; never truncates tool semantics)",
                "stats": dict(_stats),
            }
        body = json.dumps(payload).encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Connection", "close")
        self.end_headers()
        self.wfile.write(body)
        self.close_connection = True

    # Map every method to the generic forwarder.
    do_GET = _forward
    do_POST = _forward
    do_PUT = _forward
    do_PATCH = _forward
    do_DELETE = _forward
    do_HEAD = _forward
    do_OPTIONS = _forward


def main():
    if TOKEN_COMPRESSOR_BIN is None:
        log("[token-compressor-proxy] WARNING: token-compressor binary not found; running as pure passthrough")
    try:
        server = ThreadingHTTPServer((BIND_ADDR, PORT), ProxyHandler)
    except OSError as exc:
        log(f"[token-compressor-proxy] cannot bind {BIND_ADDR}:{PORT}: {exc}")
        sys.exit(1)
    server.daemon_threads = True
    log(
        f"[token-compressor-proxy] listening on http://{BIND_ADDR}:{PORT} -> {UPSTREAM} "
        f"(agent-id={AGENT_ID}, token-compressor={TOKEN_COMPRESSOR_BIN or 'MISSING'})"
    )
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
