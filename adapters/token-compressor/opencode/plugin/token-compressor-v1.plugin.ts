// Copyright (c) KylinSoft Co., Ltd. 2026.All rights reserved.
// witty-token-compressor is licensed under MIT LICENSE.
// See LICENSE file for more details.

/**
 * TokenCompressor — opencode v1 file-plugin.
 *
 *   - 环境变量总开关: TOKEN_COMPRESSOR_ENABLED (只在本文件内读取, 无需改动其他文件)
 *       TOKEN_COMPRESSOR_ENABLED=1   -> token-compressor 正常加载 (启动信息只写日志文件, 不打终端)
 *       未设置 / =0           -> token-compressor 不加载, 完全静默, 不注册任何 hook
 *   - 日志一律写入文件, 默认不向 stderr 输出任何内容; 详细 step 调试日志需要
 *     opencode.json 选项 "verbose": true 或环境变量 TOKEN_COMPRESSOR_VERBOSE=1 才记录
 *     (详见下方 "file logger" 段)
 *
 * Hooks wired (opencode Hooks API):
 *   session_start / before_tool_call / tool_result_persist 的等价实现。
 * `tool.execute.before` CAN rewrite tool args before execution — so RTK
 * command rewriting IS wired here.
 *
 * Loader contract (packages/opencode/src/plugin/shared.ts readV1Plugin):
 *   - `export default` an object literal with `id` + `server(ctx, options)`.
 *   - `server` is async, returns `Promise<Hooks>`, and must NOT also export `tui`.
 *   - ctx = PluginInput { client, project, directory, worktree, serverUrl, $ }.
 *   - options = the 2nd element of the opencode.json tuple form:
 *       ["./plugin.ts", { "rtk_enabled": true, "toon_compression": true }]
 *
 * Hook mapping (OpenClaw -> opencode):
 *   session_start                -> (not needed; opencode passes sessionID/callID
 *                                   directly in each hook's `input`)
 *   before_tool_call  (rtk)      -> "tool.execute.before" : mutate output.args.command
 *                                                  in place (see GOTCHA below)
 *   before_tool_call  (env-check)-> "tool.execute.before" : run check+fix, log only
 *                                                  (NO contextPrefix channel — see LIMIT)
 *   tool_result_persist (compress)-> "tool.execute.after"  : mutate output.output in place
 *   (opencode-native bonus)      -> "tool.definition"      : compress jsonSchema
 *   (opencode-native bonus)      -> tool{} map             : explicit compress tool
 *
 * GOTCHA — args rewriting must be in place:
 *   In packages/opencode/src/session/tools.ts the wrapper does:
 *       yield* plugin.trigger("tool.execute.before", {tool,sessionID,callID}, { args })
 *       const result = yield* item.execute(args, ctx)   // <- the SAME `args` ref
 *   `output = { args }`, so `output.args === args`. Mutating a FIELD
 *   (`output.args.command = x`) is seen by `item.execute`. Replacing the whole
 *   object (`output.args = {...}`) is NOT — the local `args` is unchanged.
 *   => Always mutate fields in place.
 *
 * LIMIT — Tool-Ready env-check feedback:
 *   OpenClaw's before_tool_call could `return { contextPrefix: diagnostic }` to
 *   inject text into the next LLM turn. opencode's `tool.execute.before` output
 *   is `{ args }` only — there is no per-call context-prefix channel. So env-check
 *   here runs the check+fix flow (so auto-fix still happens) but, when fix fails,
 *   can only log to stderr; it cannot feed the diagnostic back to the model the
 *   way OpenClaw did. Set `tool_ready_enabled: false` to disable the (now
 *   side-effect-only) check entirely.
 *
 * ATTRIBUTION BRIDGE — rewrite-command stats:
 *   rtk itself records the `rewrite-command` stats row (before/after chars of the
 *   original vs rewritten command) when the rewritten command EXECUTES — which
 *   happens in opencode's bash tool process, not here, with no TOKEN_COMPRESSOR_* env.
 *   rtk resolves attribution by reading `~/.token-compressor/.rewrite-context`
 *   (3 lines: agent\nsession\ntool_use_id, 0o600). tryRtkRewrite therefore writes that file right
 *   after a successful rewrite so the subsequent execution is attributed to
 *   opencode with sessionID/callID. Without this, rewrites work but produce no
 *   stats record — which is exactly why `token-compressor stats list` showed the
 *   `ls -al /etc` win (11332 -> 3795) but not opencode's.
 *
 * Logging convention — NOTHING ever goes to stderr:
 *   opencode exposes no logger API to v1 plugins, and a plugin's stderr is
 *   inherited directly by the user's terminal (it does NOT land in
 *   ~/.local/share/opencode/log/opencode.log — verified on 1.18.13). Printing
 *   there shows up as red noise in the TUI. So every `[token-compressor:plugin] step X:`
 *   line is appended to our own log file instead
 *   (default ~/.local/share/token-compressor/log/opencode-plugin.log). See "file logger".
 */

import { spawnSync, execFileSync } from "node:child_process";
import { existsSync, statSync, readFileSync, openSync, writeSync, closeSync, unlinkSync, renameSync, mkdirSync, constants as fsConstants } from "node:fs";
import { delimiter, dirname, join } from "node:path";
import { z } from "zod";

// ---- file logger (never stderr) --------------------------------------------
// 为什么不用 console.error: opencode 不给 v1 插件提供 logger, 插件的 stderr 会被
// 用户终端直接继承(TUI 里显示成红字), 而且不会进入 opencode.log。所以本插件的
// 所有诊断信息都追加写入自己的日志文件, 终端默认零输出。
//
// 日志文件路径优先级:
//   1. $TOKEN_COMPRESSOR_LOG_FILE                        (显式指定完整文件路径)
//   2. $TOKEN_COMPRESSOR_DATA_DIR/log/opencode-plugin.log
//   3. ~/.local/share/token-compressor/log/opencode-plugin.log   (默认)
//
// 三级开关(逐级放开):
//   L0 静默(默认)   : 只写 INFO / WARN / ERROR 到日志文件, 终端无输出
//   L1 文件详细日志 : opencode.json 插件选项 "verbose": true 或 TOKEN_COMPRESSOR_VERBOSE=1
//                     -> 额外记录 DEBUG 级 step 日志(仍只进文件)
//   L2 终端镜像     : TOKEN_COMPRESSOR_DEBUG_STDERR=1 (隐含 L1) -> 日志同时打到 stderr,
//                     仅供开发排障, 生产环境不要开
//
// 写入方式: 每条日志一次 open(O_WRONLY|O_CREAT|O_APPEND, 0o600) + write + close,
// 单行原子追加, 无缓冲无句柄常驻; 超过 5MB 轮转保留 1 份 .1。
// 任何失败都 fail-open: 日志绝不能影响插件主流程, 失败一次后停止重试。

const LOG_PREFIX = "[token-compressor:plugin]";
const LOG_MAX_BYTES = 5 * 1024 * 1024;

type LogLevel = "INFO" | "DEBUG" | "WARN" | "ERROR";

let LOG_VERBOSE = false; // L1: 是否记录 DEBUG 级 step 日志
let LOG_STDERR = false; // L2: 是否把日志镜像到 stderr
let logFilePath: string | null = null;
let logSinkDead = false; // 初始化或写入失败后置真, 后续直接跳过

// 环境变量布尔判定 (接受 1 / true / yes / on, 不区分大小写)。
function envFlag(name: string): boolean {
  return ["1", "true", "yes", "on"].includes((process.env[name] ?? "").trim().toLowerCase());
}

function resolveLogPath(): string {
  const explicit = (process.env.TOKEN_COMPRESSOR_LOG_FILE ?? "").trim();
  if (explicit) return explicit;
  const dataDir =
    (process.env.TOKEN_COMPRESSOR_DATA_DIR ?? "").trim() ||
    join(process.env.HOME || "", ".local", "share", "token-compressor");
  return join(dataDir, "log", "opencode-plugin.log");
}

function fmtPart(p: unknown): string {
  if (typeof p === "string") return p;
  if (p instanceof Error) return p.stack || p.message;
  try {
    const s = JSON.stringify(p);
    return typeof s === "string" ? s : String(p);
  } catch {
    return String(p);
  }
}

// 一次性初始化日志 sink; 在 server() 里开关判定通过后调用。
function initLogger(optionsVerbose: boolean): void {
  LOG_VERBOSE = optionsVerbose || envFlag("TOKEN_COMPRESSOR_VERBOSE");
  LOG_STDERR = envFlag("TOKEN_COMPRESSOR_DEBUG_STDERR");
  if (LOG_STDERR) LOG_VERBOSE = true; // 终端镜像隐含详细日志
  try {
    logFilePath = resolveLogPath();
    const dir = dirname(logFilePath);
    if (!existsSync(dir)) mkdirSync(dir, { recursive: true, mode: 0o700 });
  } catch {
    logFilePath = null;
    logSinkDead = true; // 目录都建不出来 -> 彻底放弃文件日志
  }
}

function rotateLogIfNeeded(path: string): void {
  try {
    if (statSync(path).size < LOG_MAX_BYTES) return;
  } catch {
    return; // 文件还不存在, 无需轮转
  }
  try {
    unlinkSync(`${path}.1`);
  } catch {
    /* 没有旧备份是正常的 */
  }
  try {
    renameSync(path, `${path}.1`);
  } catch {
    /* 轮转失败就继续追加, 不影响写入 */
  }
}

function writeLog(level: LogLevel, ...parts: unknown[]): void {
  if (level === "DEBUG" && !LOG_VERBOSE) return;
  const msg = parts.map(fmtPart).join(" ");

  if (LOG_STDERR) {
    // L2 排障开关: 唯一的 stderr 出口, 默认关闭。
    try {
      console.error(`${LOG_PREFIX} ${level}: ${msg}`);
    } catch {
      /* ignore */
    }
  }

  const path = logFilePath;
  if (logSinkDead || !path) return;
  try {
    rotateLogIfNeeded(path);
    const line = `${new Date().toISOString()} ${level} pid=${process.pid} ${LOG_PREFIX} ${msg}\n`;
    const fd = openSync(
      path,
      fsConstants.O_WRONLY | fsConstants.O_CREAT | fsConstants.O_APPEND,
      0o600,
    );
    try {
      writeSync(fd, line);
    } finally {
      closeSync(fd);
    }
  } catch {
    logSinkDead = true; // fail-open: 写不进去就算了, 不重试也不抛
  }
}

// 便捷别名。log() == DEBUG 级, 由 LOG_VERBOSE 自行门禁, 调用点无需再判 verbose。
const log = (...a: unknown[]): void => writeLog("DEBUG", ...a);
const logInfo = (...a: unknown[]): void => writeLog("INFO", ...a);
const logWarn = (...a: unknown[]): void => writeLog("WARN", ...a);
const logError = (...a: unknown[]): void => writeLog("ERROR", ...a);

const IS_WIN = (process.platform as string) === "win32";

// ---- binary resolution ------------------------------------------------------
// Mirrors openclaw/index.ts resolveBinaryPath(): scan PATH dirs without spawning
// a shell, then fall back to known absolute install locations. No shell
// interpolation — every child_process call uses a fixed, resolved path.

const TOKEN_COMPRESSOR_USR_BIN_FALLBACK = "/usr/bin/token-compressor";
const RTK_USR_BIN_FALLBACK = "/usr/bin/rtk";
const LOCAL_BIN = `${process.env.HOME || ""}/.local/bin`;

function isExecutable(path: string): boolean {
  try {
    if (!existsSync(path)) return false;
    // win32 has no real permission model — existence (and .exe on the name) is
    // the only check. Unix requires any exec (0o111) bit.
    if (IS_WIN) return true;
    return (statSync(path).mode & 0o111) !== 0;
  } catch {
    return false;
  }
}

function resolveOnPath(name: string): string | null {
  const pathEnv = process.env.PATH || "";
  for (const dir of pathEnv.split(delimiter)) {
    if (!dir) continue;
    const candidate = join(dir, name);
    if (isExecutable(candidate)) return candidate;
  }
  return null;
}

function resolveBinary(
  optionsPath: unknown,
  name: string,
  fallbacks: string[],
): string | null {
  // 1. explicit override from opencode.json (rtk_path / path)
  if (typeof optionsPath === "string" && optionsPath.length > 0) {
    if (isExecutable(optionsPath)) return optionsPath;
    logWarn("binary override set but not executable:", optionsPath);
  }
  // 2. PATH lookup (platform-aware: append .exe on win32)
  const onPath = resolveOnPath(IS_WIN ? `${name}.exe` : name);
  if (onPath) return onPath;
  // 3. known absolute fallback locations (Unix packaging layout)
  for (const fb of fallbacks) {
    if (fb && isExecutable(fb)) return fb;
  }
  return null;
}

// ---- subprocess helpers ------------------------------------------------------
// token-compressor is a CLI, not a daemon. compress-response / compress-toon take JSON
// on stdin and print results to stdout; compress-schema likewise. rtk rewrite
// takes the command as a positional arg.

interface SpawnResult {
  ok: boolean;
  stdout: string;
  stderr: string;
  status: number | null;
}

function runSubprocess(
  bin: string,
  args: string[],
  opts: { input?: string; timeoutMs?: number; env?: Record<string, string> } = {},
): SpawnResult {
  const { input = "", timeoutMs = 3000, env } = opts;
  try {
    const res = spawnSync(bin, args, {
      input,
      encoding: "utf-8",
      timeout: timeoutMs,
      stdio: ["pipe", "pipe", "pipe"],
      env: { ...process.env, ...env },
    });
    return {
      ok: res.status === 0,
      stdout: res.stdout ?? "",
      stderr: res.stderr ?? "",
      status: res.status,
    };
  } catch (e) {
    return { ok: false, stdout: "", stderr: String(e), status: null };
  }
}

// env vars forwarded to every token-compressor subprocess for stats attribution.
function attributionEnv(sessionId?: string, toolCallId?: string): Record<string, string> {
  const env: Record<string, string> = { TOKEN_COMPRESSOR_AGENT_ID: "opencode" };
  if (sessionId) env.TOKEN_COMPRESSOR_SESSION_ID = sessionId;
  if (toolCallId) env.TOKEN_COMPRESSOR_TOOL_USE_ID = toolCallId;
  return env;
}

// Hardened file write: 0o600,
// refuse to follow a symlink at the target (unlink + O_NOFOLLOW TOCTOU guard).
function secureWriteFile(path: string, content: string): boolean {
  try {
    try { unlinkSync(path); } catch { /* absent is fine */ }
    const flags =
      fsConstants.O_WRONLY | fsConstants.O_CREAT | fsConstants.O_TRUNC |
      (fsConstants.O_NOFOLLOW ?? 0); // O_NOFOLLOW is Unix-only; win32 falls back
    const fd = openSync(path, flags, 0o600);
    try { writeSync(fd, content); } finally { closeSync(fd); }
    return true;
  } catch (e) {
    logError("secureWriteFile failed for", path, e);
    return false;
  }
}

// Attribution bridge (see file header). Writes the file in the location and
// format rtk expects so rtk attributes the rewrite-command stats row
// recorded when the rewritten command executes in the agent's shell process.
function writeRewriteContext(sessionId?: string, toolCallId?: string): void {
  const dir = process.env.TOKEN_COMPRESSOR_DATA_DIR || join(process.env.HOME || "", ".token-compressor");
  try {
    if (!existsSync(dir)) mkdirSync(dir, { recursive: true, mode: 0o700 });
  } catch { /* fall through; write will fail open below */ }
  secureWriteFile(join(dir, ".rewrite-context"), `opencode\n${sessionId ?? ""}\n${toolCallId ?? ""}\n`);
}

// ---- unified tool categorization (ported from openclaw/index.ts) ------------
// Single source of truth = tool_categories.json. Hardcoded fallbacks mirror the
// Python hook_utils fallback sets so behavior is consistent without the JSON.

interface ToolCategories {
  layer_1_skip: { tools: string[] };
  layer_2_shell: { tools: string[] };
  layer_3_api: Record<string, unknown>;
}

const FALLBACK_SKIP_TOOLS: string[] = [
  "read", "read_file", "read_many_files",
  "glob", "list_directory",
  "grep", "grep_search", "search_files",
  "lsp", "notebook_read",
];
const FALLBACK_SHELL_TOOLS: string[] = [
  "bash", "shell", "exec", "terminal",
  "run_shell_command", "execute_command", "process",
];

function loadToolCategories(): ToolCategories {
  const fallback: ToolCategories = {
    layer_1_skip: { tools: FALLBACK_SKIP_TOOLS },
    layer_2_shell: { tools: FALLBACK_SHELL_TOOLS },
    layer_3_api: {},
  };
  try {
    const possiblePaths = [
      join(import.meta.dirname, "tool_categories.json"),
      join(import.meta.dirname, "..", "common", "hooks", "tool_categories.json"),
      join(import.meta.dirname, "..", "..", "common", "hooks", "tool_categories.json"),
    ];
    let content: string | null = null;
    for (const p of possiblePaths) {
      if (existsSync(p)) {
        content = readFileSync(p, "utf-8");
        break;
      }
    }
    if (!content) {
      logWarn("tool_categories.json not found — using hardcoded fallback categories");
      return fallback;
    }
    const data = JSON.parse(content);
    for (const layer of ["layer_1_skip", "layer_2_shell", "layer_3_api"]) {
      if (!(layer in data)) throw new Error(`Missing required layer: ${layer}`);
    }
    return data as ToolCategories;
  } catch (e) {
    logError("Failed to load tool_categories.json:", e);
    return fallback;
  }
}

// Skill files (.md with YAML frontmatter) must not be compressed — altering
// them can break the metadata and make agent skills unusable.
function isSkillContent(s: string): boolean {
  const trimmed = (s ?? "").trimStart();
  if (!trimmed.startsWith("---")) return false;
  const firstLines = trimmed.split("\n", 20).join("\n");
  return /^name:/m.test(firstLines) || /^description:/m.test(firstLines);
}

// ---- capability wrappers -----------------------------------------------------

// Exit-code protocol (rtk rewrite_cmd.rs):
//   0 = rewrite available, Allow ; 1 = no RTK equiv (passthrough) ;
//   2 = deny rule ; 3 = Ask/Default (valid rewrite, treat as usable here).
function tryRtkRewrite(bin: string, command: string, sessionId?: string, toolCallId?: string): string | null {
  const res = runSubprocess(bin, ["rewrite", command], {
    timeoutMs: 2000, env: attributionEnv(sessionId, toolCallId),
  });
  const rewritten = res.stdout?.trim();
  if ((res.status === 0 || res.status === 3) && rewritten && rewritten !== command) {
    // Written only when a rewrite will actually execute: the next `rtk <cmd>`
    // run by the bash tool reads it and attributes its rewrite-command stats.
    writeRewriteContext(sessionId, toolCallId);
    return rewritten;
  }
  return null;
}

// compress-response: JSON in -> shorter JSON out (or null if no savings / failed).
// Semantics-preserving hard rules only (strip nulls and empty values); no
// truncation thresholds — tool result semantics never change.
function tryCompressResponse(
  bin: string,
  input: string,
  sessionId?: string,
  toolCallId?: string,
): string | null {
  const args = [
    "compress-response", "--agent-id", "opencode",
  ];
  if (sessionId) args.push("--session-id", sessionId);
  if (toolCallId) args.push("--tool-use-id", toolCallId);
  const res = runSubprocess(bin, args, {
    input, timeoutMs: 3000, env: attributionEnv(sessionId, toolCallId),
  });
  if (!res.ok) return null;
  const out = res.stdout.trim();
  if (!out || out.length >= input.length) return null;
  return out;
}

// compress-toon: JSON in -> TOON text out. Opt-in; changes the wire format.
function tryCompressToon(
  bin: string,
  input: string,
  sessionId?: string,
  toolCallId?: string,
): string | null {
  const args = ["compress-toon", "--agent-id", "opencode"];
  if (sessionId) args.push("--session-id", sessionId);
  if (toolCallId) args.push("--tool-use-id", toolCallId);
  const res = runSubprocess(bin, args, {
    input, timeoutMs: 1000, env: attributionEnv(sessionId, toolCallId),
  });
  if (!res.ok) return null;
  const out = res.stdout.trim();
  if (!out || out.length >= input.length) return null;
  return out;
}

// compress-schema: JSON-Schema in -> shorter JSON-Schema out (parsed object).
function tryCompressSchema(bin: string, input: string): any | null {
  const res = runSubprocess(bin, ["compress-schema", "--agent-id", "opencode"], {
    input, timeoutMs: 3000, env: attributionEnv(),
  });
  if (!res.ok) return null;
  const out = res.stdout.trim();
  if (!out || out.length >= input.length) return null;
  try {
    return JSON.parse(out);
  } catch {
    return null;
  }
}

// env-check: 4-phase Lookup -> Check -> Fix -> Feedback. Returns diagnostic only
// when fix failed (READY/UNKNOWN/post-fix-success -> null). NOTE: per the LIMIT
// above, the diagnostic is logged only — opencode has no contextPrefix channel.
function tryEnvCheck(bin: string, toolName: string): { status: string; diagnostic: string } | null {
  try {
    const res = runSubprocess(bin, ["env-check", "--tool", toolName, "--json"], {
      timeoutMs: 3000, env: attributionEnv(),
    });
    const parsed = JSON.parse(res.stdout.trim() || "{}");
    const status: string = parsed.status || "UNKNOWN";
    if (status === "UNKNOWN" || status === "READY") return null;

    const fix = runSubprocess(bin, ["env-check", "--tool", toolName, "--fix", "--json"], {
      timeoutMs: 10000, env: attributionEnv(),
    });
    const fixParsed = JSON.parse(fix.stdout.trim() || "{}");
    const postStatus: string = fixParsed.status || "NOT_READY";
    if (postStatus === "READY") return null;
    const diagnostic: string = fixParsed.diagnostic || `[token-compressor:ready] ${toolName}: NOT_READY. Skip retry.`;
    return { status: postStatus, diagnostic };
  } catch {
    return null;
  }
}

// djb2 — tiny cache key hash for schema compression. Not cryptographic.
function hashStr(s: string): string {
  let h = 5381;
  for (let i = 0; i < s.length; i++) h = ((h * 33) ^ s.charCodeAt(i)) >>> 0;
  return h.toString(16);
}

// ---- plugin entry ------------------------------------------------------------

export default {
  id: "token-compressor",

  async server(ctx: any, options: any) {
    // =====================================================================
    // 环境变量总开关 (全部逻辑只在本文件内, 无需改其他文件)
    //   开启: TOKEN_COMPRESSOR_ENABLED=1   (接受 1 / true / yes / on, 不区分大小写)
    //   关闭: 不设置该变量, 或设为 0 / false 等任意其他值 -> 静默跳过, 不注册任何 hook
    // =====================================================================
    const TOKEN_COMPRESSOR_SWITCH_VAR = "TOKEN_COMPRESSOR_ENABLED";
    if (!envFlag(TOKEN_COMPRESSOR_SWITCH_VAR)) {
      // 未开启: 完全静默 —— 不打印任何内容, 不写日志文件, 不注册任何 hook。
      return {};
    }

    // 先初始化文件日志 sink。此后本插件的所有诊断信息只进日志文件, 不进用户终端
    // (终端镜像需显式设置 TOKEN_COMPRESSOR_DEBUG_STDERR=1, 默认关闭)。
    initLogger(options?.verbose === true);

    // 启动留痕: INFO 级, 不受 verbose 门禁 —— 用于确认插件确实被加载过。
    logInfo("token-compressor-v1已正常加载 (server() started)");

    log("step 0: server() called; directory =", ctx?.directory);
    log("step 0: options =", JSON.stringify(options) ?? "undefined");

    // Resolve both binaries. rtk_path / path are explicit overrides.
    const tokenCompressorBin = resolveBinary(
      options?.path,
      "token-compressor",
      [join(LOCAL_BIN, "token-compressor"), TOKEN_COMPRESSOR_USR_BIN_FALLBACK],
    );
    const rtkBin = resolveBinary(
      options?.rtk_path,
      "rtk",
      [join(LOCAL_BIN, "rtk"), RTK_USR_BIN_FALLBACK],
    );
    log("step 0: token-compressor ->", tokenCompressorBin ?? "NOT FOUND");
    log("step 0: rtk       ->", rtkBin ?? "NOT FOUND");
    log("step 0: log file  ->", logFilePath ?? "DISABLED (init failed)");
    if (!tokenCompressorBin) {
      logWarn("step 0: token-compressor binary not found. Set options.path or add to PATH.");
    }

    // Config keys mirror openclaw/index.ts so config is portable; plus the
    // opencode-native extras (path / rtk_path / schema_compression).
    const rtkEnabled = options?.rtk_enabled !== false;
    const responseCompressionEnabled = options?.response_compression_enabled !== false;
    const toonEnabled = options?.toon_compression === true; // opt-in (changes wire format)
    const toolReadyEnabled = options?.tool_ready_enabled === true; // off by default — see LIMIT
    const schemaEnabled = options?.schema_compression !== false; // opencode-native bonus
    // verbose 已收敛到模块级 LOG_VERBOSE(见 initLogger), log() 自带门禁,
    // 因此下面各 hook 里不再需要局部 verbose 变量和 if (verbose) 包裹。
    log("step 0: rtk=", rtkEnabled, "resp=", responseCompressionEnabled, "toon=", toonEnabled, "ready=", toolReadyEnabled, "schema=", schemaEnabled, "verbose=", LOG_VERBOSE);

    const categories = loadToolCategories();

    // Layer 1: content-retrieval tools — never compress (agent needs full output).
    // `??` alone is insufficient: opencode may inject the schema default `[]`
    // (non-nullish), so also check `.length` to fall through to the JSON.
    const skipTools: Set<string> = new Set(
      (options?.skip_tools?.length ? options.skip_tools : categories.layer_1_skip.tools)
        .map((t: string) => t.toLowerCase()),
    );
    // Our own explicit tool must also be skipped in the after-hook to avoid
    // re-compressing its own result.
    skipTools.add("token_compressor_compress_response");

    // tool.definition fires per tool per turn; schemas are essentially static, so
    // cache the compressed JSON schema by toolID + content hash to avoid
    // re-spawning compress-schema every turn.
    const schemaCache: Map<string, any> = new Map();

    return {
      // =====================================================================
      // Hook 1 (before execution): RTK command rewriting + Tool-Ready env-check.
      // Ported from openclaw before_tool_call. output = { args }.
      // =====================================================================
      "tool.execute.before": async (input: any, output: any) => {
        try {
          if (!output) return;
          const toolName: string = typeof input?.tool === "string" ? input.tool.toLowerCase() : "";
          const sessionId: string | undefined = input?.sessionID;
          const callId: string | undefined = input?.callID;
          log(`step B: ENTERED (hook=tool.execute.before) tool=${input.tool} session=${sessionId ?? "-"} call=${callId ?? "-"}`);

          // 1a. Tool-Ready env-check (Lookup -> Check -> Fix -> log). See LIMIT:
          //     opencode has no contextPrefix channel, so the diagnostic is logged
          //     only when fix fails. Auto-fix still happens as a side effect.
          if (toolReadyEnabled && toolName && tokenCompressorBin) {
            const result = tryEnvCheck(tokenCompressorBin, input.tool);
            if (result) {
              logWarn(`step B-ready: ${input.tool}: ${result.status} — ${result.diagnostic}`);
            }
          }

          // 1b. RTK command rewriting. opencode's shell tool id is "bash" and its
          //     args shape is { command: string, timeout?, workdir? }. We rewrite
          //     args.command IN PLACE (see GOTCHA above) so item.execute(args) sees
          //     the rewritten command.
          if (!rtkEnabled || !rtkBin) {
            log(`step B-rtk: skipped (rtk_enabled=${rtkEnabled}, rtk_bin=${rtkBin ?? "NOT FOUND"})`);
            return;
          }
          if (toolName !== "bash") {
            log(`step B-rtk: skipped (tool=${input.tool} is not a shell tool)`);
            return;
          }

          const args = output.args;
          if (!args || typeof args !== "object") return;
          const command = args.command;
          if (typeof command !== "string" || command.length === 0) return;

          const rewritten = tryRtkRewrite(rtkBin, command, sessionId, callId);
          if (!rewritten) {
            log(`step B-rtk: passthrough (no RTK equivalent): ${command}`);
            return;
          }

          args.command = rewritten; // <-- in-place mutation, NOT output.args = {...}
          logInfo(`step B-rtk: REWRITE APPLIED: ${command} -> ${rewritten}`);
        } catch (e) {
          logError("step B_err: tool.execute.before caught, passing through:", e);
        }
      },

      // =====================================================================
      // Hook 2 (after execution, before LLM): response + TOON compression.
      // Ported from openclaw tool_result_persist. output = { title, output, metadata }.
      // The compressible payload is the `output` STRING field; mutate it in place.
      // =====================================================================
      "tool.execute.after": async (input: any, output: any) => {
        try {
          if (!tokenCompressorBin || !responseCompressionEnabled) return;
          if (!output || typeof output !== "object") return;

          const toolName: string = typeof input?.tool === "string" ? input.tool.toLowerCase() : "";
          log(`step A: ENTERED (hook=tool.execute.after) tool=${input.tool} session=${input?.sessionID ?? "-"} call=${input?.callID ?? "-"}`);
          if (toolName && skipTools.has(toolName)) { log(`step A: skip (protected tool: ${input.tool})`); return; } // protected tool

          const rawResult = output.output;
          if (typeof rawResult !== "string" || rawResult.length === 0) return;

          if (rawResult.length < 200) { log(`step A: skip (too small: ${rawResult.length} chars)`); return; } // too small to bother
          if (isSkillContent(rawResult)) { log(`step A: skip (skill content)`); return; } // YAML frontmatter would break

          // compress-response is JSON-only (strips null/empty from JSON objects)
          // and never truncates, so non-JSON payloads have nothing to strip —
          // skip them instead of wrapping.
          let payload: string;
          try {
            const parsedJson: unknown = JSON.parse(rawResult);
            if (parsedJson === null || typeof parsedJson !== "object") { log(`step A: skip (JSON scalar)`); return; } // scalar
            payload = rawResult;
          } catch {
            log(`step A: skip (not JSON, tool=${input.tool})`);
            return;
          }

          const sessionId: string | undefined = input?.sessionID;
          const callId: string | undefined = input?.callID;

          const compressed = tryCompressResponse(tokenCompressorBin, payload, sessionId, callId);
          if (compressed === null) { log(`step A: compress-response returned no savings`); return; }

          let best = compressed;
          let stage = "response";

          if (toonEnabled) {
            const toon = tryCompressToon(tokenCompressorBin, compressed, sessionId, callId);
            if (toon !== null && toon.length < best.length) {
              best = toon;
              stage = "toon";
              log(`step A-toon: applied, ${compressed.length} -> ${toon.length} chars`);
            }
          }

          // The model-visible result must strictly shrink vs the ORIGINAL
          // text, otherwise pass through unchanged.
          if (best.length >= rawResult.length) {
            log(`step A: no net savings vs original (${rawResult.length} -> ${best.length}), passing through`);
            return;
          }

          output.output = best; // in-place mutation propagates to the LLM
          // 实际生效事件 -> INFO 级(不受 verbose 门禁), 便于随时核对压缩收益。
          logInfo(
            `step A: COMPRESSED ${input.tool}: ${rawResult.length} -> ${best.length} chars`,
            `(${Math.round(((rawResult.length - best.length) / rawResult.length) * 100)}% reduction, ${stage})`,
          );
        } catch (e) {
          // Fail-open: never corrupt the tool result the LLM is about to receive.
          logError("step A_err: tool.execute.after caught, passing through:", e);
        }
      },

      // =====================================================================
      // Hook 3 (opencode-native bonus): compress the JSON schema shown to the LLM.
      // Only `output.jsonSchema` (what the model sees) is rewritten; `parameters`
      // (Effect schema used for runtime validation) is untouched, so compression
      // is presentation-only and cannot break argument validation.
      // Cached by toolID + content hash — subprocess only on first turn per tool.
      // =====================================================================
      "tool.definition": async (input: any, output: any) => {
        try {
          if (!schemaEnabled || !tokenCompressorBin) return;
          if (!output || !output.jsonSchema) return;

          const toolID: string = typeof input?.toolID === "string" ? input.toolID : "unknown";
          const serialized = JSON.stringify(output.jsonSchema);
          if (serialized.length < 200) return;

          const cacheKey = `${toolID}:${serialized.length}:${hashStr(serialized)}`;
          const cached = schemaCache.get(cacheKey);
          if (cached !== undefined) {
            if (cached !== null) output.jsonSchema = cached;
            return; // cached === null -> previously no savings; leave as-is
          }
          log(`step D: ENTERED (hook=tool.definition/schema-compression) tool=${toolID} schemaLen=${serialized.length}`);

          const compressed = tryCompressSchema(tokenCompressorBin, serialized);
          if (compressed === null) {
            schemaCache.set(cacheKey, null);
            log(`step D: schema ${toolID} compress-schema returned no savings`);
            return;
          }
          output.jsonSchema = compressed;
          schemaCache.set(cacheKey, compressed);
          logInfo(
            `step D: COMPRESSED schema ${toolID}: ${serialized.length} -> ${JSON.stringify(compressed).length}`,
            `(${Math.round(((serialized.length - JSON.stringify(compressed).length) / serialized.length) * 100)}% reduction)`,
          );
        } catch (e) {
          logError("step D_err: tool.definition caught, passing through:", e);
        }
      },

      // =====================================================================
      // Explicit tool (opencode-native bonus): let the model compress on demand.
      // ToolDefinition = { description, args: zod-raw-shape, execute }.
      // =====================================================================
      tool: {
        token_compressor_compress_response: {
          description:
            "Compress a JSON tool/API response to reduce LLM token usage. Pass the raw JSON " +
            "response text; returns compressed JSON with null-valued keys and empty values " +
            "(\"\" / []) stripped — semantics-preserving hard rules only, never truncation. " +
            "If the compressed form is not shorter, the original is returned unchanged.",
          args: {
            response: z.string().describe("The JSON response text to compress."),
          },
          async execute(args: any, callCtx: any): Promise<string> {
            if (!tokenCompressorBin) return "[token-compressor] error: token-compressor binary not found. Set options.path or add to PATH.";
            const input = typeof args?.response === "string" ? args.response : JSON.stringify(args?.response ?? "");
            if (!input) return "[token-compressor] error: empty response input.";
            log(`step T-compress: ENTERED (explicit tool token_compressor_compress_response) inputLen=${input.length} session=${callCtx?.sessionID ?? "-"}`);
            const compressed = tryCompressResponse(
              tokenCompressorBin,
              input,
              callCtx?.sessionID,
              callCtx?.callID,
            );
            if (compressed === null) {
              log(`step T-compress: no savings, returning original (${input.length} chars)`);
              return input;
            }
            logInfo(`step T-compress: COMPRESSED ${input.length} -> ${compressed.length} chars (${Math.round(((input.length - compressed.length) / input.length) * 100)}% reduction)`);
            return compressed;
          },
        },
      },
    };
  },
};
