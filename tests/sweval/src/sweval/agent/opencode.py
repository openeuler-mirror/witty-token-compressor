# Copyright (c) KylinSoft Co., Ltd. 2026.All rights reserved.
# sweval is licensed under MIT LICENSE.
# See LICENSE file for more details.

"""OpencodeAdapter：AgentAdapter 唯一实现（M3 设计 §3/§4）。

调用契约（flag 名 `.strict()` 逐字核对，拼错即报错）：

    opencode run --dir <workdir> --format json --auto [--pure] [--model M] [--thinking]

- `--dir`（非 `--directory`）、`--auto`（非 `--yes`）、`--session/-s`
  （非 `--session-id`）。
- prompt 走 stdin 管道：`opencode run` 无 --prompt/--prompt-file，
  run.ts 的 resolveRunInput 在 stdin 非 TTY 时读取；prompt 可达数万
  字符，走 argv 有 E2BIG 风险。
- `--auto` 必加：不加时 opencode 不阻塞等待，而是自动 reject 所有
  权限请求（R3）⇒ 任务静默失败。
- base 轮关插件用全局 flag `--pure`（OPENCODE_PURE=1，只清插件列表
  与 waitForDependencies，不影响 config 与模型配置）。
- session_id 不可预设，从事件信封 sessionID 字段抓。
- 轮末调 `opencode export <sessionID>` 导出完整上下文（传 ID 时非交互；
  不传才走 autocomplete 选择器、非 TTY 下挂死——R5 只针对无 ID 调用）。
- 不调用 opencode stats（无 --json，R2）。
- 组件开关/计数器边界自 P1 起归 sweval.component（本类不再实现）。

本文件自 2026-11-19 起承载 opencode 私有格式的全部解析知识：原
agent/events.py / errors.py / context.py 三个通用名文件并入（事件
信封解析 summarize/usage_from、错误特征分类 classify、context.json
的 callID 映射 load_call_map），包内通用文件只留 base.py 抽象 +
registry.py 注册。新增框架照此模式：一个 .py 装该框架全部知识 +
registry 一行。
"""
import hashlib
import json
import logging
import re
import shutil
import tempfile
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple

from ..core import subproc
from ..core.checks import CheckResult, LEVEL_OK, LEVEL_WARN
from ..core.log import get_logger
from ..core.subproc import ProcResult
from .base import AgentAdapter, AgentError, HostProbe, RunResult, Usage
from .container import MountSpec, TaskContainer

_CMD_TIMEOUT_S = 20
_FILE_CHUNK = 1024 * 1024

# 环境检查口径（原 env/checks.py 常量原句搬迁，P2.1）：#19 --version
# 探测 15s（区别于指纹的 20）；#23 --deep 探活真跑耗时 300s。
_ENV_CHECK_TIMEOUT_S = 15
_PROBE_TIMEOUT_S = 300

_GIT_TIMEOUT = 120.0

_EVENTS_NAME = "agent.jsonl"
_STDERR_NAME = "stderr.txt"
_RUNLOG_NAME = "run.log"
# agent 上下文导出文件名（轮目录内）：opencode export <sessionID> 的完整会话
# JSON（info + 全部 messages/parts，含 text/reasoning/tool 输入输出全文）
CONTEXT_FILENAME = "context.json"
# 上下文导出耗时上限（秒）：会话大时 JSON 序列化 + 磁盘 IO 可达分钟级
_CONTEXT_TIMEOUT_S = 600


# ---------------------------------------------------------------------------
# 事件流解析（原 agent/events.py 并入；opencode --format json 私有格式）
# ---------------------------------------------------------------------------

# 信封 {type, timestamp, sessionID, part}（run.ts:678-686）：业务载荷在
# part 嵌套层（part.type 用连字符，如 "step-finish"），tokens/cost 也
# 在 part 内，不在顶层（V5-3 远端实测确认）。
# - step_finish：一次 LLM 调用，part.tokens:{total, input, output,
#   reasoning, cache:{read, write}}
# - tool_use：一次工具调用，仅 completed/error 时发出
# - error：错误事件（正文供 classify 合并）
# - step_start / text / reasoning（需 --thinking）：不计数
#
# 逐行解析容错：坏行累加 parse_errors 并 WARN，不中断。


@dataclass
class EventSummary:
    session_id: Optional[str] = None
    llm_steps: int = 0
    tool_steps: int = 0
    input_tokens: int = 0
    output_tokens: int = 0
    reasoning_tokens: int = 0
    cache_read_tokens: int = 0
    cache_write_tokens: int = 0
    parse_errors: int = 0
    error_texts: List[str] = field(default_factory=list)


def _num(value) -> int:
    """token 数容错取整：缺字段/坏类型按 0 计，不中断解析。"""
    try:
        return int(value)
    except (TypeError, ValueError):
        return 0


def _payload_tokens(evt: dict):
    """取 step_finish 的 tokens：信封 part 嵌套层优先，顶层兜底。"""
    part = evt.get("part")
    if isinstance(part, dict):
        tok = part.get("tokens")
        if isinstance(tok, dict):
            return tok
    tok = evt.get("tokens")
    return tok if isinstance(tok, dict) else None


def summarize(events_path: Path,
              logger: Optional[logging.Logger] = None) -> EventSummary:
    """逐行解析事件流。文件不可读抛 AgentError（M4 归 env_error）。"""
    summary = EventSummary()
    try:
        fh = open(str(events_path), "r", encoding="utf-8", errors="replace")
    except OSError as exc:
        raise AgentError("事件流不可读 %s: %s" % (events_path, exc))
    with fh:
        for lineno, line in enumerate(fh, 1):
            line = line.strip()
            if not line:
                continue
            try:
                evt = json.loads(line)
            except ValueError:
                summary.parse_errors += 1
                if logger is not None:
                    logger.warning("agent.jsonl 坏行（第 %d 行），跳过并计数",
                                   lineno)
                continue
            if not isinstance(evt, dict):
                summary.parse_errors += 1
                continue
            if summary.session_id is None:
                sid = evt.get("sessionID")
                if sid:
                    summary.session_id = str(sid)
            etype = evt.get("type")
            if etype == "step_finish":
                summary.llm_steps += 1
                tok = _payload_tokens(evt)
                if isinstance(tok, dict):
                    summary.input_tokens += _num(tok.get("input"))
                    summary.output_tokens += _num(tok.get("output"))
                    summary.reasoning_tokens += _num(tok.get("reasoning"))
                    cache = tok.get("cache")
                    if isinstance(cache, dict):
                        summary.cache_read_tokens += _num(cache.get("read"))
                        summary.cache_write_tokens += _num(cache.get("write"))
            elif etype == "tool_use":
                summary.tool_steps += 1
            elif etype == "error":
                # 正文原文留证（ensure_ascii 防 stderr 非法字节）
                summary.error_texts.append(
                    json.dumps(evt, ensure_ascii=True))
    return summary


def usage_from(summary: EventSummary) -> Usage:
    """EventSummary → Usage（total = input + output，缓存另列）。"""
    return Usage(
        llm_steps=summary.llm_steps,
        tool_steps=summary.tool_steps,
        input_tokens=summary.input_tokens,
        output_tokens=summary.output_tokens,
        reasoning_tokens=summary.reasoning_tokens,
        cache_read_tokens=summary.cache_read_tokens,
        cache_write_tokens=summary.cache_write_tokens,
        total_tokens=summary.input_tokens + summary.output_tokens,
        parse_errors=summary.parse_errors,
    )


# ---------------------------------------------------------------------------
# 错误分类（原 agent/errors.py 并入；opencode stderr/事件流特征知识）
# ---------------------------------------------------------------------------

# rc + stderr + 事件流三信号合并（M3 设计 §7）。
# R14：前置校验失败只有 stderr + exit 1，没有 error 事件，
# 所以 stderr 特征串是 crash 分类的主要来源。模型配置错误
# 透传原始报错（需求 L19-21），只做归类不改写。
#
# 运行期 API 错误走的是另一条管道：opencode `--format json` 下错误由
# run.ts:678-690 的 emit("error", ...) 写 stdout，emit 返回 true 使
# UI.error 被短路（run.ts:856/873）→ **stderr 恒空**，特征只存在于事件流。
# 故同一套特征链既扫 stderr 也扫 error 事件正文，否则运行期故障只能兜底成
# 无信息量的 agent_error。

# 特征 → error_kind（cli/error.ts 的 FormatError 家族）
_STATIC_KINDS = [
    ("Model not found:", "model_not_found"),
    ("Failed to initialize provider", "provider_init"),
]

_API_ERROR_RE = re.compile(r'"name"\s*:\s*"APIError"')
_STATUS_CODE_RE = re.compile(r'"statusCode"\s*:\s*(\d+)')
_RETRYABLE_RE = re.compile(r'"isRetryable"\s*:\s*true')
_CONFIG_ERROR_RE = re.compile(r'Config\w*Error')

# 上下文超限：opencode 的 ContextOverflowError 只带 {message, responseBody}，
# **没有 statusCode**（schema/src/v1/session.ts:57-60），套不上上面 APIError
# 的状态码判定链，故按 name 单独识别；provider 报文（vLLM/OpenAI 兼容端的
# 400 原文）作弱特征兜底，防上游改错误名。
# 归 api_error_4xx：本质是 HTTP 400 请求侧错误，且不可重试（上下文不会自己
# 变小），与 state.ENV_ERROR_KINDS / retry.RETRYABLE_KINDS 的现有语义完全吻合，
# 无需扩充 kind 取值域。
# \s* 是必需的：事件流正文经 Python json.dumps 重序列化，分隔符为 ": "（带
# 空格），而 stderr 是 opencode 原生 JSON.stringify 的 ":"（无空格）。
_CONTEXT_OVERFLOW_RE = re.compile(
    r'"name"\s*:\s*"ContextOverflowError"'
    r'|maximum context length'
    r'|reduce the length of the messages'
    r'|context[_ ]length[_ ]exceeded',
    re.IGNORECASE)

# 权限拒绝特征（事件流 error 文本与 stderr 共用）：宁漏报不误报
_REJECT_RE = re.compile(
    r'(permission|权限).{0,120}(reject|denied|拒绝)'
    r'|(reject|denied|拒绝).{0,120}(permission|权限)',
    re.IGNORECASE | re.DOTALL)


def _kind_from_text(text: str) -> Optional[str]:
    """单段文本 → error_kind；无特征返回 None。stderr 与事件流共用同一链。

    判定顺序：上下文超限（特征最强，且无 statusCode 可走）→ 静态特征 →
    APIError 状态码链 → config。
    """
    if _CONTEXT_OVERFLOW_RE.search(text):
        return "api_error_4xx"
    for marker, kind in _STATIC_KINDS:
        if marker in text:
            return kind
    if _API_ERROR_RE.search(text):
        if _RETRYABLE_RE.search(text):
            return "api_error_retryable"
        code_m = _STATUS_CODE_RE.search(text)
        code = int(code_m.group(1)) if code_m else 0
        if code >= 500:
            return "api_error_5xx"
        if code >= 400:
            return "api_error_4xx"
        return "api_error"
    if _CONFIG_ERROR_RE.search(text):
        return "config_error"
    return None


def stderr_error_kind(stderr: str) -> Optional[str]:
    """stderr 文本 → error_kind；无特征返回 None。"""
    return _kind_from_text(stderr)


def events_error_kind(error_texts: List[str]) -> Optional[str]:
    """error 事件正文 → error_kind；无事件或无特征返回 None。"""
    if not error_texts:
        return None
    return _kind_from_text("\n".join(error_texts))


def classify(proc: ProcResult, stderr: str,
             error_texts: List[str]) -> Tuple[str, Optional[str]]:
    """三信号合并 → (status, error_kind)。

    优先级（M3 设计 §7 表）：
    1. timed_out → timeout（超时优先于错误，收 patch 仍可判 no_patch/resolved）
    2. 权限拒绝特征（事件流 error 文本优先，stderr 兜底）→ rejected
    3. rc != 0 或 stderr 特征或存在 error 事件 → crash + error_kind
       error_kind 取值：stderr 特征优先（前置校验类故障），事件流正文兜底
       （运行期 API 错误在 --format json 下只进 stdout，stderr 恒空）
    4. 其余 → ok
    """
    if proc.timed_out:
        return "timeout", None
    joined = "\n".join(error_texts)
    if _REJECT_RE.search(joined) or _REJECT_RE.search(stderr):
        return "rejected", None
    kind = stderr_error_kind(stderr) or events_error_kind(error_texts)
    if proc.rc != 0 or kind is not None or error_texts:
        return "crash", kind or "agent_error"
    return "ok", None


# ---------------------------------------------------------------------------
# 会话上下文解析（原 agent/context.py 并入；opencode export 私有格式）
# ---------------------------------------------------------------------------

# context.json 结构：{info: {...}, messages: [{info: {...}, parts: [...]}]}；
# part 的 type ∈ text / reasoning / tool / ...（见 opencode export 实现）。tool
# part 的 callID 与 token-compressor stats.tool_use_id 一一对应
# （20261112 stage2-test5 实证）。
#
# lead 不在此截断：截断（取末段）是压缩报告渲染层的展示策略，
# 属编排层职责（compreport._LEAD_CHARS），此处只做结构还原。


def load_call_map(context_path: Path
                  ) -> Optional[Dict[str, Dict[str, Any]]]:
    """context.json → {callID: {tool, input, message_id, msg_no, lead}}。

    失败（缺文件/损坏/超大）返回 None——上层按「上下文映射不可得」降级。
    lead = 同一条消息里 tool part 之前的 text/reasoning 文本（模型当轮
    的自述上下文），此处不截断（截断是渲染层展示策略）。
    """
    if not context_path.is_file():
        return None
    try:
        with open(str(context_path), encoding="utf-8") as f:
            data = json.load(f)
    except Exception:  # 大文件内存不足/编码损坏均降级
        return None
    if not isinstance(data, dict):
        return None
    mapping = {}  # type: Dict[str, Dict[str, Any]]
    messages = data.get("messages")
    if not isinstance(messages, list):
        return None
    for msg_no, msg in enumerate(messages, 1):
        if not isinstance(msg, dict):
            continue
        lead_parts = []  # type: List[str]
        for part in msg.get("parts") or []:
            if not isinstance(part, dict):
                continue
            ptype = part.get("type")
            if ptype in ("text", "reasoning"):
                body = part.get("text")
                if isinstance(body, str) and body:
                    lead_parts.append(body)
            elif ptype == "tool":
                call_id = part.get("callID")
                if not isinstance(call_id, str) or not call_id:
                    continue
                state = part.get("state")
                state = state if isinstance(state, dict) else {}
                lead = "\n".join(lead_parts)
                mapping[call_id] = {
                    "tool": part.get("tool"),
                    "input": _input_to_str(state.get("input")),
                    "message_id": part.get("messageID"),
                    "msg_no": msg_no,
                    "lead": lead if lead else None,
                }
    return mapping


def _input_to_str(inp: Any) -> Optional[str]:
    """tool part 的 state.input → 展示字符串（bash 命令等优先）。"""
    if inp is None:
        return None
    if isinstance(inp, str):
        return inp
    if isinstance(inp, dict):
        for key in ("command", "cmd", "code", "file_path", "path",
                    "pattern", "query", "url"):
            value = inp.get(key)
            if isinstance(value, str) and value:
                return value
        try:
            return json.dumps(inp, ensure_ascii=False)
        except (TypeError, ValueError):
            return None
    return None


# ---------------------------------------------------------------------------
# 版本指纹采集辅助（原 report/fingerprint.py 原句搬迁，P1.4）
# ---------------------------------------------------------------------------

def _cmd_output(argv: Sequence[str]) -> Optional[str]:
    """跑一条命令取 stdout 整串（strip）。rc!=0/超时 → None。

    不传 logger：subproc 失败日志会以 ERROR 级透传 stderr 全文，指纹
    探测失败属预期路径（记 None 交 gate），由调用方 WARN 汇总即可。
    """
    res = subproc.run(argv, timeout=_CMD_TIMEOUT_S)
    if res.rc != 0 or res.timed_out:
        return None
    return res.stdout.strip() or None


def _file_sha256(path: Path) -> Optional[str]:
    h = hashlib.sha256()
    try:
        with open(str(path), "rb") as f:
            while True:
                chunk = f.read(_FILE_CHUNK)
                if not chunk:
                    break
                h.update(chunk)
    except OSError:
        return None
    return h.hexdigest()


def _package_version_for(bin_real: Path) -> Optional[str]:
    """bin 相邻候选路径找 package.json 的 version。

    R6：opencode --version 未注入构建版本时输出字面量 `local` ⇒ 同时记
    package.json version（弱补充；bin sha256 才是强身份兜底）。
    """
    candidates = []
    d = bin_real.parent
    for _ in range(3):  # 上溯三级：源码布局与全局安装布局都覆盖
        candidates.append(d / "package.json")
        candidates.append(d / "packages" / "opencode" / "package.json")
        d = d.parent
    for cand in candidates:
        try:
            data = json.loads(
                cand.read_text(encoding="utf-8", errors="replace"))
        except (OSError, ValueError):
            continue
        version = data.get("version")
        if isinstance(version, str) and version:
            return version
    return None


def _opencode_info() -> Dict[str, Any]:
    which = shutil.which("opencode")
    out: Dict[str, Any] = {
        "version_output": _cmd_output(["opencode", "--version"]),
        "bin_path": which,
        "bin_sha256": None,
        "package_version": None,
    }
    if which is not None:
        # hash 软链 resolve 后的真实文件（which 给到的常是 npm 软链）
        out["bin_sha256"] = _file_sha256(Path(which).resolve())
        out["package_version"] = _package_version_for(Path(which).resolve())
    return out


def _first_line(text: str) -> str:
    for line in text.splitlines():
        line = line.strip()
        if line:
            return line
    return ""


def _host_config() -> HostProbe:
    """读 ~/.config/opencode/opencode.jsonc（opencode 宿主配置，只读）。

    三态：missing / read_error / parse_error；解析成功（含顶层非
    dict——json 合法但形态不对，归调用方各自防御）→ ok + value=cfg。
    jsonc 去注释手法与 install.sh / 组件旧实现一致（原句归并：
    opencode.jsonc 是 opencode 私有格式，知识归本文件）。
    """
    cfg_path = Path.home() / ".config" / "opencode" / "opencode.jsonc"
    if not cfg_path.is_file():
        return HostProbe("missing", path=str(cfg_path))
    try:
        text = cfg_path.read_text(encoding="utf-8", errors="replace")
    except OSError as e:
        return HostProbe("read_error", path=str(cfg_path), detail=str(e))
    text = re.sub(r"(?m)^\s*//.*$", "", text)
    text = re.sub(r",(\s*[}\]])", r"\1", text)
    try:
        cfg = json.loads(text)
    except ValueError as e:
        return HostProbe("parse_error", path=str(cfg_path), detail=str(e))
    return HostProbe("ok", value=cfg, path=str(cfg_path))


class OpencodeAdapter(AgentAdapter):
    name = "opencode"

    # 容器内可执行位（挂载声明与 exec argv 共用同一硬编码）：PoC 实证
    # 安装位 /usr/bin/opencode。不用动态 which：wrapper 父目录必须落在
    # 容器 PATH 内裸名才可解析，非标准位挂载后裸名仍 127；绝对路径
    # 失败可见可诊断（挂载缺失 → exec 直接报错），优于静默不可用。
    _CONTAINER_AGENT_BIN = "/usr/bin/opencode"

    def __init__(self) -> None:
        self._logger = get_logger("sweval.agent")
        # 绑定的任务容器（D11）：None=宿主执行（兼容期 warmup/bare），
        # 非 None=start_run/collect_diff/_export_context 全走容器 exec
        self._container: Optional[TaskContainer] = None

    # ---- 容器挂载声明与绑定（设计稿 §2.2/§2.3，D3/D10/D11）--------------

    def container_mounts(self) -> List[MountSpec]:
        """opencode 依赖的宿主挂载（「谁依赖谁声明」，全等路径挂载）：

        - /usr/bin/opencode（ro）：CLI 本体；
        - ~/.config/opencode（ro）：opencode.jsonc 配置；
        - ~/.local/share/opencode（rw）：会话存储——export 上下文按项
          目目录归置，agent 轮内会写会话文件；
        - pip.conf（ro，D10）：~/.pip 与 ~/.config/pip 两候选位，容
          器内 pip 装依赖沿用宿主镜像源配置。

        统一存在性过滤（声明方负责）：docker -v 对不存在的宿主路径
        会自动建空目录造成「假挂载」——容器内看到空文件比缺失更难
        诊断，故不存在即不挂（依赖它的命令会以可见错误失败）。
        """
        home = Path.home()
        mounts: List[MountSpec] = [
            (Path(self._CONTAINER_AGENT_BIN), False),
            (home / ".config" / "opencode", False),
            (home / ".local" / "share" / "opencode", True),
            (home / ".pip" / "pip.conf", False),
            (home / ".config" / "pip" / "pip.conf", False),
        ]
        return [m for m in mounts if m[0].exists()]

    def attach(self, container: Optional[TaskContainer]) -> None:
        """绑定/解绑任务容器（D11：编排层建容器后 attach 绑定，收尾
        teardown 后传 None 解绑回宿主执行）。绑定期间三方法改走容器
        exec（分派见 _run_cmd）。"""
        self._container = container

    def _agent_bin(self) -> str:
        """opencode 可执行名（挂载声明与 exec argv 共用同一硬编码
        _CONTAINER_AGENT_BIN）：容器模式返回挂载位绝对路径——wrapper
        父目录必须落在容器 PATH 内裸名才可解析，非标准位挂载后裸名
        仍 127；绝对路径失败可见可诊断。宿主模式维持 PATH 解析。"""
        if self._container is not None:
            return self._CONTAINER_AGENT_BIN
        return "opencode"

    # ---- 组件全关（框架级 flag）-------------------------------------------

    def framework_all_off(self) -> List[str]:
        """base 轮：--pure 使插件列表为空且跳过 waitForDependencies
        （OPENCODE_PURE=1，只清插件列表，不影响 config 与模型配置）。
        """
        return ["--pure"]

    # ---- 版本指纹（M6 §3；原 report/fingerprint 原句搬迁，P1.4）-------

    def fingerprint(self, logger: Optional[logging.Logger] = None
                    ) -> Dict[str, Any]:
        """opencode 身份子项（键名冻结）：version_output / bin_path /
        bin_sha256 / package_version。探测失败记 None，不抛异常
        （缺项留 gate 否决）。"""
        return _opencode_info()

    def fingerprint_missing(self, fp: Any) -> List[str]:
        """缺项码：opencode.version_output / opencode.bin_sha256（原
        missing() 的框架段原句）。"""
        out: List[str] = []
        kya = fp.get("opencode") if isinstance(fp, dict) else None
        if not isinstance(kya, dict) or not kya.get("version_output"):
            out.append("opencode.version_output")
        if not isinstance(kya, dict) or not kya.get("bin_sha256"):
            out.append("opencode.bin_sha256")
        return out

    # ---- 环境检查（P2.1；#19 原句自 env/checks.py 搬迁）-------------------

    def env_check(self, deep: bool,
                  logger: Optional[logging.Logger] = None
                  ) -> List[CheckResult]:
        """#19 opencode CLI 可用性（判据/文案/timeout 原句，15s 保持）。"""
        if shutil.which("opencode") is None:
            return [CheckResult(19, "opencode", LEVEL_WARN,
                                "未找到可执行文件",
                                "安装 opencode CLI")]
        res = subproc.run(["opencode", "--version"],
                          timeout=_ENV_CHECK_TIMEOUT_S, logger=logger)
        if res.rc != 0:
            return [CheckResult(
                19, "opencode", LEVEL_WARN,
                "opencode --version 失败：%s" % _first_line(res.stderr),
                "安装 opencode CLI")]
        return [CheckResult(19, "opencode", LEVEL_OK, _first_line(res.stdout))]

    def available(self) -> bool:
        """#23 SKIP 判据（原 opencode_ok 语义：仅 which，不看 #19 level）。"""
        return shutil.which("opencode") is not None

    def probe_run(self, logger: Optional[logging.Logger] = None) -> int:
        """#23 --deep 探活：tempdir 里真跑一次 opencode run（原句搬迁）。

        只在 --deep 下被组件 env_check 调用（会产生一次真实 LLM
        调用）。返回 rc（超时被 kill 也按非 0 计，调用方只区分
        0/非 0）。
        """
        with tempfile.TemporaryDirectory(prefix="sweval-checkout-") as tmp:
            res = subproc.run(["opencode", "run", "--dir", tmp, "say hello"],
                              timeout=_PROBE_TIMEOUT_S, logger=logger)
        return res.rc

    # ---- 宿主配置只读探查（opencode.jsonc 私有格式知识归本文件）-----------

    def plugin_entry_options(self, plugin_id: str) -> HostProbe:
        """opencode.jsonc 的 plugin 条目 options（原 token-compressor
        组件 _plugin_raw_options 原句归并——条目格式是 opencode 私有
        知识，组件不再解析）。

        条目形态（token-compressor-v1 plugin install 写入）：
        ["<dir>/<plugin>.plugin.ts", {options}]，按首元素含
        plugin_id 匹配。配置不可读/条目缺失/options 非 dict →
        ok + value=None（调用方按缺项处理，与旧 None 语义一致）。
        """
        res = _host_config()
        if not res.ok:
            return res
        cfg = res.value
        plugins = cfg.get("plugin") if isinstance(cfg, dict) else None
        if not isinstance(plugins, list):
            return HostProbe("ok", None, path=res.path)
        for entry in plugins:
            if not isinstance(entry, list) or not entry:
                continue
            first = entry[0]
            if isinstance(first, str) and plugin_id in first:
                opts = entry[1] if len(entry) > 1 else {}
                return HostProbe(
                    "ok", opts if isinstance(opts, dict) else None,
                    path=res.path)
        return HostProbe("ok", None, path=res.path)

    def bash_permission_rules(self) -> HostProbe:
        """opencode.jsonc 的 permission.bash → {pattern: verdict}。

        三态错误原样透传（path/detail 交调用方拼文案）；cfg 形态
        不对时按无规则返回 ok + value={}（与旧 #24「未找到允许
        rtk 的 bash 规则」口径一致）。
        """
        res = _host_config()
        if not res.ok:
            return res
        bash: Dict[str, Any] = {}
        cfg = res.value
        if isinstance(cfg, dict):
            permission = cfg.get("permission")
            if isinstance(permission, dict):
                raw_bash = permission.get("bash")
                if isinstance(raw_bash, dict):
                    bash = raw_bash
        return HostProbe("ok", bash, path=res.path)

    # ---- 单轮执行 -------------------------------------------------------

    def start_run(self, prompt: str, workdir: Path, out_dir: Path,
                  env: Optional[Dict[str, str]] = None,
                  argv_extra: Optional[List[str]] = None,
                  timeout: Optional[float] = None) -> RunResult:
        workdir = Path(workdir)
        out_dir = Path(out_dir)
        out_dir.mkdir(parents=True, exist_ok=True)

        # 执行目录：尊重调用方 workdir（容器模式即等路径挂载的容器内
        # 路径，执行事实在容器内；warmup 传临时目录由此生效）。容器模
        # 式起跑前定基线快照——容器起点未经 restore_testbed，收尾 diff
        # HEAD 需要显式基线（方案 B，见 _baseline_commit）；宿主模式
        # 维持现状直跑（restore 后 diff --cached 天然只含本轮变更）。
        run_dir = str(workdir)
        if self._container is not None:
            self._baseline_commit(run_dir)

        argv = [self._agent_bin(), "run", "--dir", run_dir,
                "--format", "json", "--auto"]
        if argv_extra:
            argv = argv + [str(item) for item in argv_extra]
        if "--auto" not in argv:
            # 前置断言：argv_extra 不得挤掉 --auto（R3 静默失败）
            raise ValueError(
                "argv 缺少 --auto：不加时权限请求被自动拒绝，任务静默失败")

        events_path = out_dir / _EVENTS_NAME
        stderr_path = out_dir / _STDERR_NAME
        # run.log 如实记录实际执行目录（task 轮=/testbed，warmup=临时
        # repo 目录：执行事实变了，证据文件如实反映）
        self._write_runlog_head(out_dir, argv, Path(run_dir), env, timeout)

        # stdout 直连 agent.jsonl（二进制追加，不经内存不走 logging）；
        # prompt 走 stdin 管道；env 增量覆盖不丢 PATH/HOME（容器侧由
        # TaskContainer.exec 合成，HOME 注入与 PATH 特例见其 docstring）
        res = self._run_cmd(argv, cwd=run_dir, env=env, timeout=timeout,
                            stdin_text=prompt,
                            stdout_file=str(events_path),
                            stderr_file=str(stderr_path))

        summary = summarize(events_path, self._logger)
        stderr_text = self._read_stderr(stderr_path)
        status, error_kind = classify(res, stderr_text, summary.error_texts)

        # 上下文导出：成败都导（失败会话正是排障所需），best-effort
        context_path = self._export_context(run_dir, summary.session_id,
                                            out_dir)

        result = RunResult(
            rc=res.rc,
            session_id=summary.session_id,
            events_path=events_path,
            stderr_path=stderr_path,
            duration_s=res.duration_s,
            status=status,
            error_kind=error_kind,
            context_path=context_path,
        )
        self._append_runlog_result(out_dir, result)
        return result

    def read_usage(self, result: RunResult) -> Usage:
        summary = summarize(result.events_path, self._logger)
        return usage_from(summary)

    def read_events_usage(self, events_path: Path,
                          logger: Optional[logging.Logger] = None
                          ) -> Tuple[Optional[str], Usage]:
        """metrics arm 组口径的事件流独立解析（M5 §4）。

        基类默认抛 AgentError（框架无可解析事件流时调用方 catch 走
        warning + 全 0 降级）；本框架有 --format json 事件流，覆盖为
        真实解析：从轮目录落盘的 agent.jsonl 直接取 session_id 与用量，
        不经 RunResult / result.json。
        """
        summary = summarize(Path(events_path), logger)
        return summary.session_id, usage_from(summary)

    def read_call_map(self, context_path: Path
                      ) -> Optional[Dict[str, Dict[str, object]]]:
        """context.json（_export_context 落盘）→ callID 调用映射。

        解析逻辑是本文件的模块级函数 load_call_map（opencode 私有
        格式知识，不外置到包内通用文件）。
        """
        return load_call_map(Path(context_path))

    # ---- patch 收集 -----------------------------------------------------

    # agent 框架自建产物：不是任务修复的一部分，混进 patch 会污染
    # eval（V5-6 远端实测：agent-snapshot 在 testbed 根建 workspace
    # symlink；AGENTS.md 是 opencode 自建）。pathspec 顶格匹配仓库根。
    _FRAMEWORK_ARTIFACTS = ["workspace", "AGENTS.md"]

    # agent 轮内的环境/构建噪声（两模式通用，bare 模式必然出现）：
    # .venv/venv 是 bare 模式容器内预建的虚拟环境
    # （TaskContainer.prepare_bare_venv，装依赖后数万文件）；agent 若另行
    # 自建也落在该排除内。__pycache__/.pytest_cache/*.egg-info/build/
    # dist 是装依赖、构建、跑测试的常规产物；*.so/*.o/*.pyc 是二进制
    # ——git diff 不带 --binary 时二进制只有 "Binary files differ" 行，
    # git apply 无法应用，eval 必挂。
    # pathspec 实测语义（/tmp/cdiff_test 全量验证）：
    # - 字面目录名顶格（:(exclude).venv）按前缀递归排除整棵子树，
    #   add 侧还让 git 提前剪枝，数万 venv 文件不进 index；
    # - 目录名要覆盖任意深度必须 :(glob)**/<名>/**——glob 模式必须
    #   匹配文件完整路径才生效（**/<dir> 不带 /** 不递归；*.egg-info
    #   尾部匹配不到其下 /文件名）；
    # - 扩展名用普通通配（:(exclude)*.so，fnmatch 的 * 可跨 /），
    #   单条即覆盖任意深度。
    # add 与 diff 两侧传同一展开集合。
    _NOISE_DIRS = [".venv", "venv", "__pycache__", ".pytest_cache",
                   "build", "dist"]
    _NOISE_DIR_GLOBS = ["*.egg-info"]        # 按模式命名的目录
    _NOISE_FILES = ["*.so", "*.o", "*.pyc"]
    _BUILD_NOISE = (
        [":(exclude)" + d for d in _NOISE_DIRS]
        + [":(exclude,glob)**/%s/**" % d for d in _NOISE_DIRS]
        + [":(exclude,glob)**/%s/**" % g for g in _NOISE_DIR_GLOBS]
        + [":(exclude)" + f for f in _NOISE_FILES]
    )

    def collect_diff(self, workdir: Path) -> str:
        """git add -A + git diff（覆盖新建/未跟踪文件）。

        add 与 diff 两侧传同一 exclude 集合：agent 框架产物
        （workspace symlink / AGENTS.md，顶格字面排除）与环境构建
        噪声（.venv、__pycache__、二进制等，展开规则见
        _BUILD_NOISE 注释），只保留任务自身的修改。git 自身失败抛
        AgentError（M4 归 env_error，不判 no_patch）。

        两模式 diff 基准不同（设计稿 §2.3）：
        - 宿主模式（现状不变）：M4 每轮前后 restore_testbed 保证起
          点干净，add 后 diff --cached 即本轮全量变更；
        - 容器模式：start_run 前已提交基线快照（_baseline_commit），
          收尾同口径 add 后 diff HEAD 输出基线→当前的变更。执行目录
          尊重调用方 workdir（等路径挂载下即容器内路径，与 start_run
          同一目录）。

        add 侧必须带 -f：字面 exclude pathspec 命中任务仓库
        .gitignore 已忽略的目录（如 pytest 项目的 .pytest_cache、
        __pycache__）时，git 会拒绝整个 add 并 rc=1 报
        "The following paths are ignored by one of your .gitignore
        files"（20261112 远端 pytest-dev__pytest-6116 base 轮实测，
        本地 git 2.25.1 完整复现）。-f 解除该检查；exclude 剪枝
        已实验验证在 -f 下仍完整生效（噪声路径不进 index，
        git ls-files 计 0），diff 侧 excludes 不动作双保险。
        """
        workdir = Path(workdir)
        excludes = self._diff_excludes()
        run_dir = str(workdir)
        if self._container is not None:
            diff_ref = "HEAD"       # 基线快照法：基线 commit → 当前
        else:
            diff_ref = "--cached"   # 现状：restore 后 index 快照
        add_argv = ["git", "add", "-A", "-f", "--", "."] + excludes
        res = self._run_cmd(add_argv, cwd=run_dir, timeout=_GIT_TIMEOUT)
        if res.rc != 0:
            raise AgentError(
                "git add -A 失败 rc=%d: %s" % (res.rc, res.stderr[:300]))
        # 同一集合再过 diff 侧：兜底 add 侧遗漏（两侧语义有差时
        # diff 也不输出噪声路径）
        diff_argv = ["git", "diff", diff_ref, "--", "."] + excludes
        res = self._run_cmd(diff_argv, cwd=run_dir, timeout=_GIT_TIMEOUT)
        if res.rc != 0:
            raise AgentError(
                "git diff %s 失败 rc=%d: %s"
                % (diff_ref, res.rc, res.stderr[:300]))
        return res.stdout

    # ---- 内部 ------------------------------------------------------------

    def _run_cmd(self, argv: List[str], cwd: str,
                 env: Optional[Dict[str, str]] = None,
                 stdin_text: Optional[str] = None,
                 stdout_file: Optional[str] = None,
                 stderr_file: Optional[str] = None,
                 timeout: Optional[float] = None) -> ProcResult:
        """命令分派（本类执行链路的唯一出口）：绑定容器走
        TaskContainer.exec（argv 在容器内跑，stdout/stderr 经 docker
        转发回宿主进程，照常直落 arm_dir 等路径挂载文件），否则宿主
        subproc.run（attach(None) 未绑定形态；T2 后编排层全部调用方
        task_loop/warmup 均容器化，宿主分支仅为适配器双模式契约保留）。

        cwd 传执行侧路径（容器模式即容器内路径）；stdout_file/
        stderr_file 始终是宿主路径（等路径挂载下容器内同路径即该文
        件）。容器侧超时孤儿契约见 TaskContainer.exec docstring：
        超时后本轮必须判失败并 teardown，不得复用该容器。
        """
        if self._container is not None:
            return self._container.exec(
                argv, env=env, cwd=cwd, stdin_text=stdin_text,
                stdout_file=stdout_file, stderr_file=stderr_file,
                timeout=timeout)
        return subproc.run(argv, cwd=cwd, env=env, timeout=timeout,
                           stdin_text=stdin_text, stdout_file=stdout_file,
                           stderr_file=stderr_file, logger=self._logger)

    def _diff_excludes(self) -> List[str]:
        """add/diff 两侧共用的 pathspec 排除集（框架产物 + 环境构建
        噪声，展开规则见 _BUILD_NOISE 注释）。

        基线快照（start_run 前置）与收尾（collect_diff）必须同一口
        径：基线把噪声排除在 commit 外、收尾把噪声排除在 add/diff
        外——两侧集合不一致时，噪声会以「基线后新增」的身份混进
        patch（基线快照法方案 B 的成立前提）。
        """
        return ([":(exclude)" + n for n in self._FRAMEWORK_ARTIFACTS]
                + list(self._BUILD_NOISE))

    def _baseline_commit(self, run_dir: str) -> None:
        """容器轮基线快照（方案 B）：agent 起跑前把工作树全量提交为
        基线 commit，作为收尾 diff HEAD 的对照点。

        为什么容器模式必须显式定基线而宿主模式不用：宿主侧 M4 每轮
        前后 restore_testbed 保证起点即 HEAD（diff --cached 天然只含
        本轮变更）；容器侧镜像起点未经 restore，工作树可能预存未跟踪
        /已修改文件，不定基线它们就会混进 patch。

        - add 与收尾同一口径（_diff_excludes，两侧集合不一致噪声会
          以基线后新增身份混进 patch）；
        - commit 用显式身份（-c user.name/email，不依赖容器内全局
          git 配置）+ --allow-empty（空树也是合法基线）；
        - 非 git 仓库（warmup 裸目录等）WARN 跳过；git 仓库确认但
          add/commit 失败抛 AgentError——起点定不了基线，后续 diff
          无意义（归 env_error）。
        """
        res = self._run_cmd(["git", "rev-parse", "--is-inside-work-tree"],
                            cwd=run_dir, timeout=_GIT_TIMEOUT)
        if res.rc != 0 or res.stdout.strip() != "true":
            self._logger.warning(
                "基线快照跳过（非 git 仓库，收尾 diff 无基线可用）：%s",
                run_dir)
            return
        add_argv = ["git", "add", "-A", "-f", "--", "."] + self._diff_excludes()
        res = self._run_cmd(add_argv, cwd=run_dir, timeout=_GIT_TIMEOUT)
        if res.rc != 0:
            raise AgentError(
                "基线 git add -A 失败 rc=%d: %s" % (res.rc, res.stderr[:300]))
        commit_argv = ["git", "-c", "user.name=sweval",
                       "-c", "user.email=sweval@baseline",
                       "commit", "--allow-empty", "-m", "sweval baseline"]
        res = self._run_cmd(commit_argv, cwd=run_dir, timeout=_GIT_TIMEOUT)
        if res.rc != 0:
            raise AgentError(
                "基线 git commit 失败 rc=%d: %s"
                % (res.rc, res.stderr[:300]))

    def _export_context(self, run_dir: str, session_id: Optional[str],
                        out_dir: Path) -> Optional[Path]:
        """导出 agent 完整会话上下文到 <轮目录>/context.json。

        `opencode export <sessionID>`：传 ID 时非交互，stdout 是完整会话
        JSON（info + 全部 messages/parts，含 text、reasoning、tool 的
        input/output 全文），即 agent 运行时上下文的离线快照——agent.jsonl
        只有 sweval 关心的统计信封，看不到模型收到了什么。
        cwd 与本轮 run 一致（会话存储按项目目录归置；容器模式即容器内
        task_dir，会话存储落在 rw 挂载的 ~/.local/share/opencode，宿主
        与容器同路径，export 读得到 run 写的会话）；stdout 直落文件
        不经内存（会话可达数十 MB）。失败只 WARNING：上下文是排障证据，
        不影响轮结果，也不重试。
        """
        if not session_id:
            self._logger.warning("上下文导出跳过：本轮未抓到 sessionID")
            return None
        path = out_dir / CONTEXT_FILENAME
        res = self._run_cmd([self._agent_bin(), "export", session_id],
                            cwd=run_dir, timeout=_CONTEXT_TIMEOUT_S,
                            stdout_file=str(path))
        try:
            empty = path.stat().st_size == 0
        except OSError:
            empty = True
        if res.rc != 0 or res.timed_out or empty:
            self._logger.warning(
                "上下文导出失败（session=%s rc=%d timed_out=%s）：%s",
                session_id, res.rc, res.timed_out, (res.stderr or "")[:300])
            if empty:
                try:
                    path.unlink()
                except OSError:
                    pass
            return None
        return path

    def _write_runlog_head(self, out_dir: Path, argv: List[str],
                           workdir: Path, env: Optional[Dict[str, str]],
                           timeout: Optional[float]) -> None:
        """run.log 首行：workdir 与自动批准权限的事实（安全边界留证，
        需求 L73-74：--dir 必须是 M1 激活出的 testbed）。"""
        meta = {
            "started_at": datetime.now().astimezone().isoformat(
                timespec="seconds"),
            "argv": argv,
            "workdir": str(workdir),
            "auto_approve": True,
            "env_keys": sorted(env.keys()) if env else [],
            "timeout": timeout,
        }
        with open(str(out_dir / _RUNLOG_NAME), "w",
                  encoding="utf-8", newline="\n") as fh:
            fh.write(json.dumps(meta, ensure_ascii=True) + "\n")

    def _append_runlog_result(self, out_dir: Path, result: RunResult) -> None:
        line = {
            "finished_at": datetime.now().astimezone().isoformat(
                timespec="seconds"),
            "rc": result.rc,
            "status": result.status,
            "error_kind": result.error_kind,
            "session_id": result.session_id,
            "duration_s": round(result.duration_s, 3),
            "context": (str(result.context_path)
                        if result.context_path else None),
        }
        with open(str(out_dir / _RUNLOG_NAME), "a",
                  encoding="utf-8", newline="\n") as fh:
            fh.write(json.dumps(line, ensure_ascii=True) + "\n")

    @staticmethod
    def _read_stderr(stderr_path: Path) -> str:
        try:
            with open(str(stderr_path), "r", encoding="utf-8",
                      errors="replace") as fh:
                return fh.read()
        except OSError:
            return ""
