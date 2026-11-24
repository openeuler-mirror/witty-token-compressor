# Copyright (c) KylinSoft Co., Ltd. 2026.All rights reserved.
# sweval is licensed under MIT LICENSE.
# See LICENSE file for more details.

# -*- coding: utf-8 -*-
"""TokenCompressorComponent：token-compressor（含 rtk）的组件适配器。

计数器边界：
- reset：清库归零 + 校验（M4 边界：失败必须中止 run，否则归因串味）
- read：summary --json 落盘 <task_dir>/token-compressor-summary.json 并返回

按轮隔离：
- arm_isolation_env(arm_dir) 生成重定向 env，reset / read 均带它跑，
  作用域=该轮 arm 目录内的库；reset/read 不碰全局默认库（arm 库记录
  的全局回归由组件库合并（registry.merge_arm_library）在轮收尾、
  reset 之前完成）。

硬约束：
- `--yes` 硬编码：stats clear 不带 --yes 会读 stdin，EOF 时打印
  Cancelled 且返回 rc=0（R9）——静默假成功。
- sweval 进程自身不设 TOKEN_COMPRESSOR_STATS_DB（全局库合并目标
  读用户 shell 预置值；arm 隔离 env 仅按轮注入给 agent 子进程）。

采集三阶段（决策 7，组装延迟到 _finalize）：
- collect：任务收尾（task_loop）把易失数据抢救到 arm_dir——
  插件日志切分（cp + 截断）。必须在收尾 reset 之前
  （token-compressor-v1 stats clear 会清 stats 表；
  token-compressor-summary.json 由 read 先行落盘，本阶段不再碰）。
- assemble：_finalize 批量组装时读 arm_dir 落盘产物 → panel
  子段（token-compressor-summary.json）。
- merge：任务级子段 → run 级聚合（跨任务求和 / null 传播）。

按轮隔离后的定位：
- stats 库：<arm_dir>/token-compressor-data/stats.db（env 注入
  TOKEN_COMPRESSOR_STATS_DB 的确定性落点，CLI 与 rtk 归因均识别）。
  采集方（sweval 进程）与写入方（agent 子进程，env 被无条件覆盖）
  必须指向同一个文件，否则用户预置 env 时两侧会读到不同的库。
- 插件日志：<arm_dir>/token-compressor-data/log/（env 注入
  TOKEN_COMPRESSOR_DATA_DIR 的确定性落点，插件取该变量定位日志
  目录；.rewrite-context 归因桥同落此处）。同理不再查全局旧日志。
"""
import hashlib
import json
import logging
import os
import shutil
import sqlite3
from pathlib import Path
from typing import TYPE_CHECKING, Any, Dict, List, Optional, Sequence, Tuple
from urllib.parse import quote

from ..core import subproc
from ..core.checks import CheckResult, LEVEL_OK, LEVEL_SKIP, LEVEL_WARN
from .base import ComponentAdapter, CounterError

if TYPE_CHECKING:
    # 仅类型注解用（agent/base.py 运行时 import 本包，反向成环）
    from ..agent.base import AgentAdapter

# 开关 env（M3 设计 §2 表）。
# TOKEN_COMPRESSOR_STATS_ENABLED 必设：默认虽为 true，但用户配置
# 可能关过（R11）。布尔值只用 "1"/"0"：Rust 侧 parse_env_bool 只认
# 1/true/yes。
ON_ENV = {
    "TOKEN_COMPRESSOR_VERBOSE": "1",
    "TOKEN_COMPRESSOR_STATS_ENABLED": "1",
    "TOKEN_COMPRESSOR_COMPRESSION_ENABLED": "1",
}

_COUNTER_TIMEOUT = 60.0

_SUMMARY_NAME = "token-compressor-summary.json"

_PLUGIN_LOG_NAME = "opencode-plugin.log"

# 按轮隔离目录名（arm 目录内）：token-compressor 数据根
_DATA_SUBDIR = "token-compressor-data"

# 指纹探测 timeout（原 report/fingerprint.py 常量原句，P1.4）
_CMD_TIMEOUT_S = 20
_FILE_CHUNK = 1024 * 1024

# 环境检查 --version 探测 timeout（原 env/checks.py 口径，P2.1；
# 区别于指纹的 20）
_ENV_CHECK_TIMEOUT_S = 15


def _load_json(path: Path) -> Optional[Dict[str, Any]]:
    if not path.is_file():
        return None
    try:
        with open(str(path), encoding="utf-8") as f:
            data = json.load(f)
    except (OSError, ValueError):
        return None
    return data if isinstance(data, dict) else None


def _num(value: Any) -> int:
    """token 数容错取整：缺字段/坏类型按 0 计。"""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return 0
    return int(value)


def _opt_num(value: Any) -> Optional[int]:
    """可空数值：缺字段/坏类型返回 None（不臆造反推）。"""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    return int(value)


# ---------------------------------------------------------------------------
# 版本指纹采集（原 report/fingerprint.py 原句搬迁，P1.4）
# ---------------------------------------------------------------------------

def _data_root() -> Path:
    """${TOKEN_COMPRESSOR_DATA_DIR:-~/.local/share/token-compressor}
    （install.sh 同款）。"""
    override = os.environ.get("TOKEN_COMPRESSOR_DATA_DIR")
    if override:
        return Path(os.path.expanduser(override))
    return Path.home() / ".local" / "share" / "token-compressor"


# token-compressor-v1.plugin.ts 8 option 的代码默认语义（!== false /
# === true / 字符串三类）：记**实际生效值**而非配置原文——宿主配置
# 只写部分项，缺省项按插件代码默认补齐。
_TRUE_BY_DEFAULT = (
    "rtk_enabled", "response_compression_enabled", "schema_compression",
)
_FALSE_BY_DEFAULT = ("toon_compression", "tool_ready_enabled", "verbose")
_STR_OPTIONS = ("path", "rtk_path")
OPTION_KEYS = _TRUE_BY_DEFAULT + _FALSE_BY_DEFAULT + _STR_OPTIONS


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


def _tool_version(cmd: str) -> Dict[str, Any]:
    # 无 rpm 元数据（R7），不用 rpm -q，只记 --version 输出
    return {"version_output": _cmd_output([cmd, "--version"])}


def _plugin_source_info() -> Dict[str, Any]:
    root = _data_root()
    return {
        "plugin_file_sha256": _file_sha256(
            root / "opencode-plugin" / "token-compressor-v1.plugin.ts"),
        "categories_sha256": _file_sha256(
            root / "opencode-plugin" / "tool_categories.json"),
    }


def _plugin_raw_options(agent: Optional["AgentAdapter"]
                        ) -> Optional[Dict[str, Any]]:
    """宿主配置的 token-compressor 插件条目 options（**只读**）。

    经 AgentAdapter.plugin_entry_options 探查——宿主配置格式是
    agent 框架私有知识，本组件不解析（解耦规定）。条目缺失 /
    配置不可读 / options 非 dict / 无 agent → None（missing() 报
    缺，不按默认静默充数）。
    """
    if agent is None:
        return None
    probe = agent.plugin_entry_options("token-compressor")
    if not probe.ok:
        return None
    return probe.value if isinstance(probe.value, dict) else None


def _effective_options(raw: Optional[Dict[str, Any]]) -> Dict[str, Any]:
    """8 项实际生效值（按插件代码默认语义补齐缺省项）。"""
    src = raw or {}
    out: Dict[str, Any] = {}
    for key in _TRUE_BY_DEFAULT:   # !== false：显式 false 才关
        out[key] = src.get(key) is not False
    for key in _FALSE_BY_DEFAULT:  # === true：显式 true 才开
        out[key] = src.get(key) is True
    for key in _STR_OPTIONS:       # 字符串：缺省 null（PATH 回退）
        val = src.get(key)
        out[key] = val if isinstance(val, str) and val else None
    return out


def _plugin_options(agent: Optional["AgentAdapter"]
                    ) -> Optional[Dict[str, Any]]:
    raw = _plugin_raw_options(agent)
    if raw is None:
        return None
    return _effective_options(raw)


# ---------------------------------------------------------------------------
# 环境检查（原 env/checks.py 产品项原句搬迁，P2.1）：#20/#21/#22/#24 +
# #23 的插件加载判定——#23 的框架可跑性由 agent.available/probe_run
# 提供（探活 argv 是框架知识，不出 agent 包）
# ---------------------------------------------------------------------------

def _first_line(text: str) -> str:
    for line in text.splitlines():
        line = line.strip()
        if line:
            return line
    return ""


def _check_tool(cmd_id: int, name: str, logger,
                fix: str) -> CheckResult:
    if shutil.which(name) is None:
        return CheckResult(cmd_id, name, LEVEL_WARN, "未找到可执行文件", fix)
    res = subproc.run([name, "--version"], timeout=_ENV_CHECK_TIMEOUT_S,
                      logger=logger)
    if res.rc != 0:
        return CheckResult(cmd_id, name, LEVEL_WARN,
                           "%s --version 失败：%s" % (name, _first_line(res.stderr)), fix)
    return CheckResult(cmd_id, name, LEVEL_OK, _first_line(res.stdout))


def _check_plugin_file() -> CheckResult:
    plugin = (_data_root() / "opencode-plugin"
              / "token-compressor-v1.plugin.ts")
    if plugin.is_file():
        return CheckResult(22, "plugin_file", LEVEL_OK, str(plugin))
    return CheckResult(22, "plugin_file", LEVEL_WARN,
                       "插件文件不存在：%s" % plugin,
                       "运行 adapters/token-compressor/opencode/install.sh")


def _last_plugin_log_line(log_path: Path) -> Optional[str]:
    try:
        with open(str(log_path), encoding="utf-8", errors="replace") as f:
            lines = [ln.rstrip("\n") for ln in f]
    except OSError:
        return None
    hit = [ln for ln in lines if "token-compressor:plugin" in ln]
    return hit[-1].strip() if hit else None


def _check_plugin_loaded(deep: bool, agent, plugin_file_ok: bool,
                         logger) -> CheckResult:
    # agent 传实例（原 opencode_ok bool 的判定改走 agent.available，
    # 探活真跑改走 agent.probe_run——argv 是框架知识）；文案原句
    # （宿主名经 agent.name 插值，输出与原字面量逐字一致）。
    if not deep:
        return CheckResult(23, "plugin_loaded", LEVEL_SKIP,
                           "未执行（--deep 触发，会产生一次真实 LLM 调用）")
    if agent is None:
        return CheckResult(23, "plugin_loaded", LEVEL_SKIP,
                           "agent 框架缺失，跳过")
    if not agent.available():
        return CheckResult(23, "plugin_loaded", LEVEL_SKIP,
                           "%s 不可用，跳过" % agent.name)
    if not plugin_file_ok:
        return CheckResult(23, "plugin_loaded", LEVEL_SKIP, "插件文件缺失，跳过")
    log_path = _data_root() / "log" / _PLUGIN_LOG_NAME
    rc = agent.probe_run(logger)
    line = _last_plugin_log_line(log_path)
    if line is not None and "已正常加载" in line:
        return CheckResult(23, "plugin_loaded", LEVEL_OK, "插件已加载（server() started）")
    detail = "日志未见加载标记"
    if line is not None:
        detail = "日志最后记录：%s" % line
    if rc != 0:
        detail += "；%s run rc=%d" % (agent.name, rc)
    return CheckResult(
        23, "plugin_loaded", LEVEL_WARN, detail,
        "查看 %s；必要时重新执行 adapters/token-compressor/opencode/install.sh" % log_path)


def _check_rtk_permission(agent: Optional["AgentAdapter"]) -> CheckResult:
    """宿主 bash 权限放行判定（经 AgentAdapter 探查，组件不解析
    宿主配置格式——解耦规定）。三态失败文案逐字保持原句（path/
    detail 来自探查结果）。"""
    snippet = '{"permission":{"bash":{"rtk*":"allow"}}}'
    if agent is None:
        return CheckResult(24, "rtk_permission", LEVEL_SKIP,
                           "agent 框架缺失，跳过")
    probe = agent.bash_permission_rules()
    if probe.status == "missing":
        return CheckResult(24, "rtk_permission", LEVEL_WARN,
                           "配置不存在：%s" % probe.path,
                           "在 opencode.jsonc 添加 %s（rtk 免询问）" % snippet)
    if probe.status == "read_error":
        return CheckResult(24, "rtk_permission", LEVEL_WARN,
                           "读取失败：%s" % probe.detail, "检查文件权限")
    if probe.status == "parse_error":
        return CheckResult(24, "rtk_permission", LEVEL_WARN,
                           "jsonc 解析失败：%s" % probe.detail,
                           "手工核对语法后确认 permission.bash 含 %s" % snippet)
    if probe.status == "unsupported":
        return CheckResult(24, "rtk_permission", LEVEL_SKIP,
                           "宿主无 bash 权限规则概念，跳过")
    bash = probe.value if isinstance(probe.value, dict) else {}
    allowed = [k for k, v in bash.items()
               if isinstance(k, str) and k.startswith("rtk") and v == "allow"]
    if allowed:
        return CheckResult(24, "rtk_permission", LEVEL_OK,
                           "bash 权限已允许 %s" % "、".join(allowed))
    existing = "、".join("%s=%s" % (k, v) for k, v in bash.items()) or "无"
    return CheckResult(
        24, "rtk_permission", LEVEL_WARN,
        "未找到允许 rtk 的 bash 规则（现有：%s）" % existing,
        "在 opencode.jsonc 添加 %s，否则 rtk 会被拦成 Ask/reject" % snippet)


# ---------------------------------------------------------------------------
# 计数器边界（原 agent/counters.py 原句搬迁；agent/counters.py 转发到此）
# ---------------------------------------------------------------------------

def arm_isolation_env(arm_dir: Path) -> Dict[str, str]:
    """按轮隔离 env：token-compressor / rtk 全部落入 arm 目录，不碰
    全局库。

    - TOKEN_COMPRESSOR_STATS_DB=<arm_dir>/token-compressor-data/
      stats.db：CLI 与 rtk 归因链的 stats 库落点（文件级 env，
      注入错误路径只会让该轮失败，不会静默回落）。
    - TOKEN_COMPRESSOR_DATA_DIR=<arm_dir>/token-compressor-data：
      插件日志（log/opencode-plugin.log）与 .rewrite-context 归因
      桥的落点。

    arm_dir 必须是绝对路径（paths.arm_dir 基于已 resolve 的
    data_root）；abspath 归一化后必然满足路径校验。
    """
    base = os.path.abspath(str(arm_dir))
    data_dir = os.path.join(base, _DATA_SUBDIR)
    return {
        "TOKEN_COMPRESSOR_STATS_DB": os.path.join(data_dir, "stats.db"),
        "TOKEN_COMPRESSOR_DATA_DIR": data_dir,
    }


def _summary_json(logger: Optional[logging.Logger],
                  env: Optional[Dict[str, str]] = None) -> Dict[str, object]:
    res = subproc.run(["token-compressor-v1", "stats", "summary", "--json"],
                      env=env, timeout=_COUNTER_TIMEOUT, logger=logger)
    if res.rc != 0 or res.timed_out:
        raise CounterError(
            "token-compressor-v1 stats summary --json 失败 rc=%d timed_out=%s"
            % (res.rc, res.timed_out))
    try:
        data = json.loads(res.stdout)
    except ValueError:
        raise CounterError(
            "summary --json 输出不可解析（前 200 字符）: %r" % res.stdout[:200])
    if not isinstance(data, dict):
        raise CounterError("summary --json 顶层不是对象: %r" % type(data))
    return data


def reset_counters(env: Optional[Dict[str, str]] = None,
                   logger: Optional[logging.Logger] = None) -> None:
    """任务开始前清库归零。失败抛 CounterError（M4 必须中止 run）。

    env 未传（默认 None）时作用于全局默认库（兼容 env checks 等旧
    调用方）；带 arm_isolation_env 时作用于 arm 目录内的库——命令
    本身不变，只变 env 作用域。
    """
    res = subproc.run(["token-compressor-v1", "stats", "clear", "--yes"],
                      env=env, timeout=_COUNTER_TIMEOUT, logger=logger)
    if res.rc != 0 or res.timed_out:
        raise CounterError(
            "token-compressor-v1 stats clear 失败 rc=%d timed_out=%s: %s"
            % (res.rc, res.timed_out, res.stderr[:300]))
    # 归零校验：total.records 必须为 0，否则上一任务残留会串味
    data = _summary_json(logger, env)
    total = data.get("total")
    records = total.get("records") if isinstance(total, dict) else None
    if records != 0:
        raise CounterError(
            "清库后 total.records=%r（应为 0），任务归因将串味" % records)


def read_counters(task_dir: Path,
                  env: Optional[Dict[str, str]] = None,
                  logger: Optional[logging.Logger] = None
                  ) -> Dict[str, object]:
    """任务结束后先读后清：summary --json 落盘 + 返回 dict。

    env 与 reset_counters 同语义：带 arm_isolation_env 时读 arm 目录
    内的库（token-compressor-summary.json 仍落 task_dir，位置不变）。
    ensure_ascii=True + newline="\n"：统计 JSON 保持纯 ASCII，
    下游严格 UTF-8 读取不崩（M4 §4 落盘约定）。
    """
    data = _summary_json(logger, env)
    out = Path(task_dir)
    out.mkdir(parents=True, exist_ok=True)
    with open(str(out / _SUMMARY_NAME), "w",
              encoding="utf-8", newline="\n") as fh:
        json.dump(data, fh, ensure_ascii=True, indent=2)
        fh.write("\n")
    return data


# ---------------------------------------------------------------------------
# stats 库合并（P2.2；原句自 runner/statsmerge.py 搬迁）
# ---------------------------------------------------------------------------

# token-compressor-stats 单表 schema（抄自 recorder.rs，列名/类型
# 逐列对齐）

# stats 表权威列序（id 之外 15 列；id 在偏移插入时单独处理）
_STATS_COLUMNS = [
    "timestamp", "operation", "agent_id", "source_pid", "session_id",
    "tool_use_id", "before_chars", "before_tokens", "after_chars",
    "after_tokens", "before_text", "after_text", "before_output",
    "after_output", "mode",
]

_STATS_TYPES = {
    "timestamp": "TEXT NOT NULL", "operation": "TEXT NOT NULL",
    "agent_id": "TEXT NOT NULL", "source_pid": "INTEGER",
    "session_id": "TEXT", "tool_use_id": "TEXT",
    "before_chars": "INTEGER NOT NULL", "before_tokens": "INTEGER NOT NULL",
    "after_chars": "INTEGER NOT NULL", "after_tokens": "INTEGER NOT NULL",
    "before_text": "TEXT", "after_text": "TEXT", "before_output": "TEXT",
    "after_output": "TEXT", "mode": "TEXT",
}

_ARM_DIR_NAMES = ("base", "plugin")


def _global_stats_db() -> Path:
    """合并目标=用户 CLI 视角的默认库：$TOKEN_COMPRESSOR_STATS_DB 或
    ~/.token-compressor/stats.db。

    sweval 进程自身不设 TOKEN_COMPRESSOR_STATS_DB（只给 agent 子进程
    按轮注入），故此处读到的值即用户 shell 预置——用户在哪看
    stats list，就合到哪。
    """
    override = os.environ.get("TOKEN_COMPRESSOR_STATS_DB", "").strip()
    if override:
        return Path(os.path.abspath(os.path.expanduser(override)))
    return Path(os.path.expanduser("~")) / ".token-compressor" / "stats.db"


def _ensure_schema(conn: sqlite3.Connection) -> None:
    """在全局库复刻单表：CREATE IF NOT EXISTS + 缺列 ALTER 补齐。

    全局库可能由旧版建过（CLI 打开时会 ALTER 补列——但 stats clear
    不一定先跑过），此处主动补齐至完整列，保证按列名 INSERT 不缺列。
    """
    conn.execute(
        "CREATE TABLE IF NOT EXISTS stats ("
        "id INTEGER PRIMARY KEY AUTOINCREMENT,"
        + ",".join("%s %s" % (c, _STATS_TYPES[c]) for c in _STATS_COLUMNS)
        + ")")
    for c in _STATS_COLUMNS:
        if c not in _table_columns(conn, "stats"):
            conn.execute("ALTER TABLE stats ADD COLUMN %s %s"
                         % (c, _STATS_TYPES[c]))
    # 索引（recorder.rs 同款，全部 IF NOT EXISTS 幂等）
    for sql in (
            "CREATE INDEX IF NOT EXISTS idx_timestamp ON stats(timestamp)",
            "CREATE INDEX IF NOT EXISTS idx_operation ON stats(operation)",
            "CREATE INDEX IF NOT EXISTS idx_agent_id ON stats(agent_id)",
            "CREATE INDEX IF NOT EXISTS idx_session_id ON stats(session_id)"):
        conn.execute(sql)
    conn.commit()


def _table_columns(conn: sqlite3.Connection, table: str) -> List[str]:
    """table 可带 schema 前缀（arm.stats）：用 PRAGMA schema.table_info
    官方前缀语法，避免 PRAGMA 对带点表名的歧义解析。"""
    if "." in table:
        schema, tbl = table.split(".", 1)
        rows = conn.execute("PRAGMA %s.table_info(%s)" % (schema, tbl))
    else:
        rows = conn.execute("PRAGMA main.table_info(%s)" % table)
    return [row[1] for row in rows]


def _table_exists(conn: sqlite3.Connection, name: str) -> bool:
    """name 可带 schema 前缀（arm.stats）：查对应 schema 的 sqlite_master
    （裸查 sqlite_master 永远落在 main，会误判 arm 库表不存在）。"""
    if "." in name:
        schema, tbl = name.split(".", 1)
        master = "%s.sqlite_master" % schema
    else:
        schema, tbl = "main", name
        master = "main.sqlite_master"
    row = conn.execute(
        "SELECT 1 FROM %s WHERE type='table' AND name=?" % master,
        (tbl,)).fetchone()
    return row is not None


def _select_list(columns: List[str], offset: int) -> str:
    """构造按列名 SELECT：id 换成 `id + offset`，其余列原样。"""
    parts = ["id + %d AS id" % offset] + list(columns)
    return ", ".join(parts)


def _merge_one(conn: sqlite3.Connection, arm_db: Path, label: str,
               logger: Optional[logging.Logger]) -> Dict[str, int]:
    """ATTACH 单个 arm 库并合并。返回行数摘要；异常上抛由调用方 best-effort。

    一个 arm 库一个事务：session 去重 → 偏移 → 插入 → commit →
    DETACH。
    """
    conn.execute("ATTACH DATABASE ? AS arm", (str(arm_db),))
    try:
        if not _table_exists(conn, "arm.stats"):
            return {"stats_rows": 0, "skipped_reason": "no_stats_table"}

        arm_stats_cols = _table_columns(conn, "arm.stats")
        total = conn.execute("SELECT COUNT(*) FROM arm.stats").fetchone()[0]

        # ---- session 幂等去重（整库粒度） --------------------------------
        sessions = []  # type: List[str]
        if "session_id" in arm_stats_cols:
            sessions = [row[0] for row in conn.execute(
                "SELECT DISTINCT session_id FROM arm.stats "
                "WHERE session_id IS NOT NULL")]
        if total > 0 and not sessions:
            # 非空但全无 session_id（旧版无归因列/CLI 手跑）：无法幂等
            # 去重，跳过防重复合并重复插入
            if logger is not None:
                logger.warning(
                    "[%s] 跳过：arm 库 %d 行均无 session_id，无法幂等去重",
                    label, total)
            return {"stats_rows": 0, "skipped_reason": "no_session"}
        for sid in sessions:
            hit = conn.execute(
                "SELECT 1 FROM main.stats WHERE session_id = ? LIMIT 1",
                (sid,)).fetchone()
            if hit is not None:
                if logger is not None:
                    logger.info(
                        "[%s] 跳过：session %s 已在全局库（此前已合并）",
                        label, sid)
                return {"stats_rows": 0,
                        "skipped_reason":
                            "already_merged(session=%s)" % sid}

        # ---- stats：偏移 + 按列名交集插入 --------------------------------
        stats_cols = [c for c in _STATS_COLUMNS if c in arm_stats_cols]
        stats_off = conn.execute(
            "SELECT COALESCE(MAX(id), 0) FROM main.stats").fetchone()[0]
        stats_rows = 0
        if stats_cols and total > 0:
            conn.execute(
                "INSERT INTO main.stats(id, %s) "
                "SELECT %s FROM arm.stats"
                % (", ".join(stats_cols),
                   _select_list(stats_cols, stats_off)))
            stats_rows = conn.execute(
                "SELECT CHANGES()").fetchone()[0]

        conn.commit()
        return {"stats_rows": stats_rows}
    finally:
            try:
                conn.execute("DETACH DATABASE arm")
            except sqlite3.Error:
                pass


# ---------------------------------------------------------------------------
# 压缩报告行数据（P2.4 原句自 runner/compreport.py 搬迁；行为零变化）
# ---------------------------------------------------------------------------

# 展示阈值由渲染层（compreport）持有；此处仅数据读取与领域事件表。

# stats 表取用列（id 之外；列交集取数，缺列记 None）
_STATS_COLS = [
    "timestamp", "operation", "session_id", "tool_use_id",
    "before_chars", "before_tokens", "after_chars", "after_tokens",
    "before_text", "after_text", "before_output", "after_output",
    "mode", "agent_id", "source_pid",
]

# 插件日志关键事件（行内 substring 计数；元组 = 须同行全部命中，
# 用于从 step A 成功行尾的 stage 标记细分算法归属：response=JSON
# 压缩 / toon=toon 表格压缩。日志行格式见
# token-compressor-v1.plugin.ts 的 step A/B/D/T 事件（writeLog 以
# 空格 join 多段模板）；skip 类为 DEBUG 级，依赖
# TOKEN_COMPRESSOR_VERBOSE=1（sweval 插件轮常开）。
_LOG_EVENTS = [
    ("进入输出压缩（step A ENTERED）", ("step A: ENTERED",)),
    ("输出压缩成功合计（step A COMPRESSED）", ("step A: COMPRESSED",)),
    ("· JSON 压缩成功（compress-response）",
     ("step A: COMPRESSED", ", response)")),
    ("· toon 表格压缩成功", ("step A: COMPRESSED", ", toon)")),
    ("JSON 压缩无收益", ("compress-response returned no savings",)),
    ("无净收益回退（no net savings）", ("no net savings",)),
    ("schema 压缩成功（step D COMPRESSED）", ("step D: COMPRESSED",)),
    ("schema 压缩无收益（compress-schema 无收益）",
     ("compress-schema returned no savings",)),
    ("显式压缩工具成功（step T COMPRESSED）",
     ("step T-compress: COMPRESSED",)),
    ("显式压缩工具无收益", ("step T-compress: no savings",)),
    ("rtk 命令改写成功（REWRITE APPLIED）", ("REWRITE APPLIED",)),
    ("跳过：输出过小", ("step A: skip (too small",)),
    ("跳过：受保护工具", ("step A: skip (protected tool",)),
    ("跳过：skill 内容", ("step A: skip (skill content)",)),
    ("跳过：JSON 标量", ("step A: skip (JSON scalar)",)),
    ("跳过：非 JSON", ("step A: skip (not JSON",)),
]

# step 0: options 行里的算法开关（plugin 启动参数，布尔）
_PLUGIN_SWITCH_KEYS = ("toon_compression", "schema_compression")

# 报告侧插件日志名（collect 切分到 arm_dir 的归档文件；与切分源
# opencode-plugin.log 区分，故不与上方 _PLUGIN_LOG_NAME 同名）
_REPORT_LOG_NAME = "token-compressor-plugin.log"
_REPORT_LOG_ROLL = "token-compressor-plugin.log.1"


def _open_ro(db_path: Path) -> Optional[sqlite3.Connection]:
    """只读打开（ro URI）；WAL 残留导致 ro 失败回退普通连接。

    打不开（库不存在/损坏）返回 None——上层按「数据源不可得」降级。
    """
    try:
        uri = "file:%s?mode=ro" % quote(str(db_path))
        conn = sqlite3.connect(uri, uri=True)
        conn.execute("SELECT 1")
        return conn
    except sqlite3.Error:
        pass
    try:
        return sqlite3.connect(str(db_path))
    except sqlite3.Error:
        return None


def _read_stats_rows(data_dir: Path
                     ) -> Tuple[List[Dict[str, Any]], str]:
    """stats 表行（列交集）。返回 (rows, status)。

    status：『stats.db 不存在』/『无 stats 表』/『读取失败: ...』/正常
    （rows 非空时不携带说明）。
    """
    db = data_dir / "stats.db"
    if not db.is_file():
        return [], "stats.db 不存在（插件未建库）"
    conn = _open_ro(db)
    if conn is None:
        return [], "stats.db 打不开"
    try:
        if not _table_exists(conn, "stats"):
            return [], "stats.db 无 stats 表"
        cols = [c for c in _STATS_COLS
                if c in _table_columns(conn, "stats")]
        rows = []  # type: List[Dict[str, Any]]
        if cols:
            cur = conn.execute(
                "SELECT id, %s FROM stats ORDER BY id"
                % ", ".join(cols))
            for row in cur.fetchall():
                rec = {"id": row[0]}
                for i, c in enumerate(cols):
                    rec[c] = row[i + 1]
                rows.append(rec)
        return rows, ""
    except sqlite3.Error as e:
        return [], "stats 读取失败: %s" % e
    finally:
        conn.close()


def _load_summary(summary_path: Path) -> Optional[Dict[str, Any]]:
    if not summary_path.is_file():
        return None
    try:
        with open(str(summary_path), encoding="utf-8") as f:
            data = json.load(f)
    except (OSError, ValueError):
        return None
    return data if isinstance(data, dict) else None


def _scan_plugin_log(arm_dir: Path
                     ) -> Tuple[Dict[str, int], str, Dict[str, bool]]:
    """token-compressor-plugin.log（含 .1 轮转档）事件计数 + 算法开关。

    返回 (counts, status, switches)。switches 取首个「step 0:
    options =」行的算法开关（插件启动参数）；计数按行做 substring
    匹配（_LOG_EVENTS 元组内子串须同行全部命中）。逐行流式读，
    不整读大文件入内存。全部事件固定入表（含 0 次——0 次与
    未触发同样有信息量）。
    """
    counts = {label: 0 for label, _ in _LOG_EVENTS}
    switches = {}  # type: Dict[str, bool]
    paths = [arm_dir / _REPORT_LOG_NAME, arm_dir / _REPORT_LOG_ROLL]
    existing = [p for p in paths if p.is_file()]
    if not existing:
        return counts, "插件日志缺失", switches
    for p in existing:
        try:
            with open(str(p), encoding="utf-8", errors="replace") as f:
                for line in f:
                    for label, needles in _LOG_EVENTS:
                        if all(n in line for n in needles):
                            counts[label] += 1
                    if not switches and "step 0: options" in line:
                        switches = _parse_options_switches(line)
        except OSError:
            continue
    return counts, "", switches


def _parse_options_switches(line: str) -> Dict[str, bool]:
    """「step 0: options = {json}」行 → {算法开关: 布尔}。"""
    idx = line.find("{")
    if idx < 0:
        return {}
    try:
        data = json.loads(line[idx:])
    except ValueError:
        return {}
    if not isinstance(data, dict):
        return {}
    out = {}  # type: Dict[str, bool]
    for key in _PLUGIN_SWITCH_KEYS:
        value = data.get(key)
        if isinstance(value, bool):
            out[key] = value
    return out


# ---------------------------------------------------------------------------
# token-compressor 组件适配器（类接口；实现即上方模块函数 + 下方采集三阶段）
# ---------------------------------------------------------------------------

class TokenCompressorComponent(ComponentAdapter):
    """token-compressor（含 rtk）的组件适配器：panel 子段 + 计数器边界
    + 开关 env。采集三阶段原句搬迁自 metrics/plugins 的采集器。"""

    name = "token-compressor"

    # ---- 开关与隔离 -------------------------------------------------------

    def switches(self, on: bool) -> Dict[str, str]:
        """plugin 轮开启 env（M3 §2 表）。off → {}：关闭由组件自身
        默认（环境变量不注入即默认行为）+ 框架级全关 flag
        （opencode --pure，归 AgentAdapter.framework_all_off）承担。
        """
        return dict(ON_ENV) if on else {}

    def isolation_env(self, arm_dir: Path) -> Dict[str, str]:
        return arm_isolation_env(arm_dir)

    def container_mounts(self) -> List[Tuple[Path, bool]]:
        """token-compressor 组件依赖的宿主挂载（「谁依赖谁声明」，
        全 ro——agent 轮内只读工具本体，写侧全部落 arm_dir 挂载）：

        - ~/.local/bin/token-compressor-v1、~/.local/bin/rtk：工具
          本体（install.sh 实证安装位）；
        - _data_root()：数据根（插件源 opencode-plugin/、日志、
          rewrite-context 归因桥等）。

        统一存在性过滤（声明方负责）：docker -v 对不存在的宿主路径
        会自动建空目录造成「假挂载」——容器内看到空目录比缺失更难
        诊断，故不存在即不挂（对应功能会以可见错误失败）。
        """
        mounts: List[Tuple[Path, bool]] = [
            (Path.home() / ".local" / "bin" / "token-compressor-v1", False),
            (Path.home() / ".local" / "bin" / "rtk", False),
            (_data_root(), False),
        ]
        return [m for m in mounts if m[0].exists()]

    # ---- 计数器边界 -------------------------------------------------------

    def reset(self, env: Optional[Dict[str, str]] = None,
              logger: Optional[logging.Logger] = None) -> None:
        reset_counters(env=env, logger=logger)

    def read_summary(self, task_dir: Path,
                     env: Optional[Dict[str, str]] = None,
                     logger: Optional[logging.Logger] = None
                     ) -> Dict[str, object]:
        return read_counters(Path(task_dir), env=env, logger=logger)

    # ---- 版本指纹（M6 §3；原 report/fingerprint 原句搬迁，P1.4）-------

    def fingerprint(self, agent: Optional["AgentAdapter"] = None,
                    logger: Optional[logging.Logger] = None
                    ) -> Dict[str, Any]:
        """四子项（键名冻结）：token-compressor / rtk（--version 输出）、
        plugin_source（插件源两 sha256）、plugin_options（8 项实际
        生效值，经 agent 探查宿主配置，agent 缺失时记缺项）。逐子项
        独立守卫（编排层 guard 语义下沉至此）：单项异常记 None +
        WARN，不抛异常、不中止 run。"""
        out: Dict[str, Any] = {}
        probes = (
            ("token-compressor",
             lambda: _tool_version("token-compressor-v1")),
            ("rtk", lambda: _tool_version("rtk")),
            ("plugin_source", _plugin_source_info),
            ("plugin_options", lambda: _plugin_options(agent)),
        )
        for key, fn in probes:
            try:
                out[key] = fn()
            except Exception as e:
                out[key] = None
                if logger is not None:
                    logger.warning(
                        "指纹子项 %s 采集异常（记 None，gate 将否决）：%r",
                        key, e)
        return out

    def fingerprint_missing(self, fp: Any) -> List[str]:
        """缺项码：token-compressor/rtk.version_output、plugin_source
        两 sha256、plugin_options（8 键全在才不缺）——原 missing()
        组件段原句。"""
        out: List[str] = []
        for name in ("token-compressor", "rtk"):
            sub = fp.get(name) if isinstance(fp, dict) else None
            if not isinstance(sub, dict) or not sub.get("version_output"):
                out.append("%s.version_output" % name)

        src = fp.get("plugin_source") if isinstance(fp, dict) else None
        if not isinstance(src, dict) or not src.get("plugin_file_sha256"):
            out.append("plugin_source.plugin_file_sha256")
        if not isinstance(src, dict) or not src.get("categories_sha256"):
            out.append("plugin_source.categories_sha256")

        opts = fp.get("plugin_options") if isinstance(fp, dict) else None
        if not isinstance(opts, dict) or any(k not in opts
                                             for k in OPTION_KEYS):
            out.append("plugin_options")
        return out

    # ---- 环境检查（P2.1；#20~#24 原句自 env/checks.py 搬迁）-------------

    def env_check(self, deep: bool,
                  agent: Optional["AgentAdapter"] = None,
                  logger: Optional[logging.Logger] = None
                  ) -> List[CheckResult]:
        """#20 token-compressor-v1 / #21 rtk / #22 插件文件 / #23 插件
        加载（--deep 才真跑）/ #24 rtk 权限。

        #22 与 #23 共用一次插件文件存在性判定（原 run_checks 内联
        表达式原句）；判据、编号、文案逐字保持。
        """
        plugin_file_ok = (_data_root() / "opencode-plugin"
                          / "token-compressor-v1.plugin.ts").is_file()
        fix = ("运行 adapters/token-compressor/opencode/install.sh"
               "（用户级，无需 root）")
        return [
            _check_tool(20, "token-compressor-v1", logger, fix),
            _check_tool(21, "rtk", logger, fix),
            _check_plugin_file(),
            _check_plugin_loaded(deep, agent, plugin_file_ok, logger),
            _check_rtk_permission(agent),
        ]

    # ---- 库合并（P2.2；原句自 runner/statsmerge.py 搬迁）-------------------

    def arm_library(self, env: Dict[str, str]) -> Optional[Path]:
        """arm 隔离库位置（arm_isolation_env 落点的反查）。

        原 task_loop 的 Path(arm_env["TOKEN_COMPRESSOR_STATS_DB"])
        推导收编：isolation_env 注入的键名即落点契约，键名知识不出
        本组件。库不存在时返回路径（合并方自判 no_stats_table——
        与旧口径一致，不在此处预判）。
        """
        stats_db = env.get("TOKEN_COMPRESSOR_STATS_DB")
        if stats_db:
            return Path(stats_db)
        return None

    def merge_library(self, arm_db: Path,
                      label: str,
                      logger: Optional[logging.Logger] = None
                      ) -> Dict[str, int]:
        """单个 arm 库合并进全局默认库（task_loop 轮收尾主路径）。

        原句自 statsmerge.merge_arm_db 搬迁（P2.2）：必须在收尾
        reset_counters 之前调用——reset 的 stats clear 会清 arm 库
        stats 表，之后合并只能拿到空库。返回 _merge_one 行数摘要
        （可能含 skipped_reason 键）；sqlite 异常上抛，由调用方
        best-effort。与 merge_run_library 同一全局库、同一幂等
        语义（session 去重）。
        """
        global_db = _global_stats_db()
        global_db.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        conn = None  # type: Optional[sqlite3.Connection]
        try:
            conn = sqlite3.connect(str(global_db))
            conn.execute("PRAGMA busy_timeout=3000")
            _ensure_schema(conn)
            try:
                os.chmod(str(global_db), 0o600)
            except OSError:
                pass
            return _merge_one(conn, Path(arm_db), label, logger)
        finally:
            if conn is not None:
                conn.close()

    def merge_run_library(self, rd: Path,
                          logger: Optional[logging.Logger] = None
                          ) -> Dict[str, Any]:
        """把 run 目录下各 arm 隔离库合并进全局默认库（best-effort）。

        原句自 statsmerge.merge_run_stats 搬迁（P2.2）。rd 为 run
        目录（含 base/、plugin/ 两 arm 子树）。返回摘要（落
        run.json 的 stats_merge 键）：

            {"target": 全局库路径, "merged": {"<arm>/<iid>": 行数摘要},
             "skipped": [{"where": ..., "reason": ...}], "errors": [...]}

        多轮实验（repeat N）的 run 用轮目录布局：merged 键为
        "<arm>/<iid>/round-N"（与 task_loop 轮收尾 merge_label 口径
        一致；label 仅日志/摘要用，幂等去重靠 session_id）；老 run
        平铺单层，键保持 "<arm>/<iid>"。

        单库失败只进 errors（WARN 日志），不上抛——合并是收尾增值
        动作，不能影响 run 终态。
        """
        rd = Path(rd)
        global_db = _global_stats_db()
        summary = {"target": str(global_db), "merged": {}, "skipped": [],
                   "errors": []}  # type: Dict[str, Any]

        arm_dbs = []  # type: List[Tuple[Path, str]]
        for arm in _ARM_DIR_NAMES:
            arm_root = rd / arm
            if not arm_root.is_dir():
                continue
            for iid_dir in sorted(p for p in arm_root.iterdir()
                                  if p.is_dir()):
                # 多轮布局：iid 目录下有 round-N 子目录则逐轮下钻；老
                # run 平铺单层（只读兼容）。label 显式构造，不从 db
                # 路径反推（轮层下反推口径会错位）
                round_dirs = sorted(
                    p for p in iid_dir.iterdir()
                    if p.is_dir() and p.name.startswith("round-"))
                if round_dirs:
                    for round_dir in round_dirs:
                        db = (round_dir / _DATA_SUBDIR / "stats.db")
                        if db.is_file():
                            arm_dbs.append(
                                (db, "%s/%s/%s"
                                 % (arm, iid_dir.name, round_dir.name)))
                else:
                    db = iid_dir / _DATA_SUBDIR / "stats.db"
                    if db.is_file():
                        arm_dbs.append(
                            (db, "%s/%s" % (arm, iid_dir.name)))

        if not arm_dbs:
            return summary

        # 目录权限对齐 token-compressor CLI（0700 目录 / 0600 库文件）
        global_db.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        conn = None  # type: Optional[sqlite3.Connection]
        try:
            conn = sqlite3.connect(str(global_db))
            conn.execute("PRAGMA busy_timeout=3000")
            _ensure_schema(conn)
            try:
                os.chmod(str(global_db), 0o600)
            except OSError:
                pass
            for db, label in arm_dbs:
                try:
                    counts = _merge_one(conn, db, label, logger)
                    summary["merged"][label] = counts
                    reason = counts.pop("skipped_reason", None)
                    if reason is not None:
                        summary["skipped"].append(
                            {"where": label, "reason": reason})
                    elif logger is not None and counts["stats_rows"] > 0:
                        logger.info(
                            "[stats 合并] %s：stats %d 行 → %s",
                            label, counts["stats_rows"], global_db)
                except sqlite3.Error as e:
                    summary["errors"].append(
                        {"where": label, "error": str(e)})
                    if logger is not None:
                        logger.warning(
                            "[stats 合并] %s 失败（WARN 跳过，不影响 run）：%s",
                            label, e)
        finally:
            if conn is not None:
                conn.close()
        return summary

    # ---- 领域校验（P2.3；条 1/3 原句自 metrics/sanity.py 搬迁）----------

    def sanity_warnings(self, metrics: Dict[str, Any]) -> List[str]:
        """token-compressor 领域两条（sanity 四条中的 1/3；2/4 通用条
        留 metrics/sanity 编排层）：1 方向矛盾 / 3 base 轮归因污染。

        输入是组装好的 metrics dict（build_metrics 产物）：panel 从
        plugins.token-compressor 子段取（键名冻结契约）；条 1 的
        framework_real 与 comparison.token-compressor_panel 是
        metrics 顶层通用段（跨组件数据，读键不算泄漏）。文案逐字
        保持（metrics.json sanity.warnings 报告口径）。
        """
        warnings: List[str] = []
        comparison = metrics.get("comparison") or {}
        framework = comparison.get("framework_real") or {}
        plugins = metrics.get("plugins") or {}
        component = plugins.get("token-compressor") or {}
        panel = component.get("panel") or {}

        # 1 方向矛盾：插件自报节省但框架实测无降幅
        panel_saved = _num(panel.get("tokens_saved"))
        saved = _num(framework.get("saved_tokens"))
        if panel_saved > 0 and saved <= 0:
            warnings.append(
                "方向矛盾：token-compressor 面板自报节省 %d tokens，但框架实测 "
                "saved_tokens=%d（无降幅）；两数口径不同（启发式token vs 真BPE），"
                "须结合 cache_read_tokens 与插件日志判读" % (panel_saved, saved))

        # 3 base 轮 records>0：M4 §6 run 否决的复检证据（valid 已由 M4 判定）
        base_records = sum(
            _num(((t.get("plugins") or {}).get("token-compressor") or {})
                 .get("panel", {}).get("records"))
            for t in metrics.get("tasks", [])
            if t.get("arm") == "base" and isinstance(t, dict))
        if base_records > 0:
            warnings.append(
                "base 轮 token-compressor records=%d > 0：插件在基线轮激活，归因污染"
                "（M4 §6 run 否决，run.json valid 应已为 false）" % base_records)
        return warnings

    # ---- 压缩报告行数据（P2.4）--------------------------------------------

    def report_data(self, arm_dir: Path) -> Optional[Dict[str, Any]]:
        """压缩报告三路行数据 + 两个渲染展示名（write_report 消费）。

        write_report 原读取路的等价重排；键为渲染层契约（§5.2 与原
        渲染键一致）；log_display / summary_display 供渲染段标题/
        文案用（报告文案逐字不变）。
        """
        arm_dir = Path(arm_dir)
        data_dir = arm_dir / _DATA_SUBDIR
        rows, stats_status = _read_stats_rows(data_dir)
        summary = _load_summary(arm_dir / _SUMMARY_NAME)
        log_counts, log_status, log_switches = _scan_plugin_log(arm_dir)
        return {
            "rows": rows, "stats_status": stats_status,
            "summary": summary,
            "log_counts": log_counts, "log_status": log_status,
            "log_switches": log_switches,
            "log_display": _REPORT_LOG_NAME,
            "summary_display": _SUMMARY_NAME,
        }

    # ---- collect：任务收尾（reset 清库前）------------------------------

    def collect(self, arm_dir: Path,
                logger: Optional[logging.Logger] = None) -> None:
        """插件日志切分；全部失败仅 WARN 不中止（§3）。"""
        self._split_plugin_log(arm_dir, logger)

    def _split_plugin_log(self, arm_dir: Path,
                          logger: Optional[logging.Logger]) -> None:
        """插件日志切分（§3 步骤 2）：cp 到证据目录 + 截断原文件。

        源取 arm 确定性路径 <arm_dir>/token-compressor-data/log/
        （arm_isolation_env 注入 TOKEN_COMPRESSOR_DATA_DIR 的落点，
        插件据此定位日志目录）。文件不存在 → 静默跳过（base 轮
        --pure 无插件、插件未落日志文件均属正常，不告警）。5MB 轮转
        只保留 .log.1，两份都取。
        """
        src = arm_dir / _DATA_SUBDIR / "log" / _PLUGIN_LOG_NAME
        if not src.is_file():
            return
        try:
            shutil.copyfile(str(src), str(arm_dir / _REPORT_LOG_NAME))
            src1 = src.with_name(_PLUGIN_LOG_NAME + ".1")
            if src1.is_file():
                shutil.copyfile(
                    str(src1), str(arm_dir / _REPORT_LOG_ROLL))
            # 截断原文件（防跨任务无限增长；轮转档 .log.1 不动）
            with open(str(src), "w", encoding="utf-8"):
                pass
        except OSError as e:
            if logger is not None:
                logger.warning("插件日志切分失败（仅 WARN）：%s", e)

    # ---- assemble：_finalize 组装期 ------------------------------------

    def assemble(self, arm_dir: Path,
                 logger: Optional[logging.Logger] = None
                 ) -> Dict[str, Any]:
        """读落盘产物 → {"panel": ...}（§6 同构子段）。"""
        summary = _load_json(arm_dir / _SUMMARY_NAME)
        return {
            "panel": self._panel(summary),
        }

    def _panel(self, summary: Optional[Dict[str, Any]]
               ) -> Dict[str, Any]:
        """token-compressor-summary.json → panel 子段。

        total 段暴露 records / tokens_saved / tokens_saved_percent /
        before_tokens / after_tokens（summary --json 契约）；缺字段
        置 null（不臆造反推）。by_operation 原始桶透传。
        """
        total = summary.get("total") if isinstance(summary, dict) else None
        if not isinstance(total, dict):
            total = {}
        by_op = summary.get("by_operation") if isinstance(summary, dict) else None
        if not isinstance(by_op, dict):
            by_op = {}
        return {
            "records": _num(total.get("records")),
            "tokens_saved": _num(total.get("tokens_saved")),
            "tokens_saved_percent": float(total.get("tokens_saved_percent")
                                         or 0.0),
            "before_tokens": _opt_num(total.get("before_tokens")),
            "after_tokens": _opt_num(total.get("after_tokens")),
            "by_operation": by_op,
        }

    # ---- merge：run 级聚合 ----------------------------------------------

    def merge(self, rows: List[Dict[str, Any]]) -> Dict[str, Any]:
        """任务级子段列表 → run 级聚合（绝对量求和 / null 传播）。"""
        return {
            "panel": self._merge_panel([r.get("panel", {}) for r in rows]),
        }

    def _merge_panel(self, panels: List[Dict[str, Any]]
                     ) -> Dict[str, Any]:
        records = sum(_num(p.get("records")) for p in panels)
        saved = sum(_num(p.get("tokens_saved")) for p in panels)
        # 率聚合：before 可得 → Σsaved/Σbefore；否则 percent 的 records
        # 加权平均（近似值，条件均值的性质使然，口径见 §4 警示 3）
        percent = 0.0
        if records > 0:
            weighted = 0.0
            for p in panels:
                weighted += (_num(p.get("records"))
                             * float(p.get("tokens_saved_percent") or 0.0))
            percent = weighted / records
        before_sum, before_seen = 0, False
        after_sum, after_seen = 0, False
        for p in panels:
            value = _opt_num(p.get("before_tokens"))
            if value is not None:
                before_sum += value
                before_seen = True
            value = _opt_num(p.get("after_tokens"))
            if value is not None:
                after_sum += value
                after_seen = True
        return {
            "records": records,
            "tokens_saved": saved,
            "tokens_saved_percent": round(percent, 4),
            "before_tokens": before_sum if before_seen else None,
            "after_tokens": after_sum if after_seen else None,
            "by_operation": self._merge_by_operation(
                [p.get("by_operation") or {} for p in panels]),
        }

    @staticmethod
    def _merge_by_operation(by_ops: List[Dict[str, Any]]
                            ) -> Dict[str, Any]:
        """桶数值求和；非数值键（如 schema 标识）保留首见值。"""
        merged: Dict[str, Any] = {}
        for by_op in by_ops:
            for op, bucket in by_op.items():
                if not isinstance(bucket, dict):
                    continue
                if op not in merged:
                    merged[op] = dict(bucket)
                    continue
                acc = merged[op]
                for key, value in bucket.items():
                    if isinstance(value, bool):
                        continue
                    if isinstance(value, (int, float)):
                        prev = acc.get(key)
                        if isinstance(prev, bool) or not isinstance(
                                prev, (int, float)):
                            acc[key] = value
                        else:
                            acc[key] = prev + value
                    # 非数值（str/None 等）：保留首见值，不覆盖
        return merged
