# Copyright (c) KylinSoft Co., Ltd. 2026.All rights reserved.
# sweval is licensed under MIT LICENSE.
# See LICENSE file for more details.

# -*- coding: utf-8 -*-
"""M6 §4 analyze：单 run / 跨 run 分析（CLI 挂接，只读不落盘）。

摘要与证据分离（需求 L51-53 / 验收 §7）：
- 默认只 open run 根摘要层文件——summary.json（一切分析输入），
  以及 valid!=true 时才补读 run.json 取 invalid_reason；
  【不带 --with-evidence 不打开 base/<iid>/、plugin/<iid>/ 下任何文件】
  （strace / 临时改权限可验证）。
- --with-evidence 才下钻证据目录（v1 证据级输出 = 各轮证据目录数与
  关键产物 result.json / token-compressor-summary.json 存在性核对）。

单 run 输出为统一总结块（console.render_summary，与 run 结束自动
输出逐字一致）：Agent框架数据 / 组件数据 字符表（比例一律
百分数两位小数）、能力与步数、状态分布、cost_per_resolved、
分任务（n>1 聚合表 / n==1 明细表）、指纹、口径注；不输出 warnings。

多轮实验（repeat N>1）适配：
- 单 run：能力/步数为每次执行均值口径（arms 段 success_rate/avg_*
  键）；分任务只留聚合（per_task 段，用户修订：不逐轮罗列）。
- 跨 run：任一侧 n>1 → 主指标换成功率/平均口径并补 repeat 轮次行。
- --json：n>1 时单 run 增 per_task 段、跨 run 增 repeat/per_task 段。
- --with-evidence：下钻 <iid>/round-N（新 run 一律轮目录布局），老
  run 平铺 iid 目录只读兼容。

退出码：
- 0   正常（含指纹不一致提示——显式提示即满足验收「并非零退出或
  明确提示」的后者，差值仍输出但标注仅参考）
- 1   run 目录 / summary.json 缺失（先 sweval run / resume 生成）
- 2   参数错误（run_id 个数 1~2）
- 5   valid=false 拒出结论（数字复用 EXIT_NETWORK，本地语义：
  run 无效，见 M6 §4；此路径只打印 invalid_reason，不输出任何
  指标数字）

--json 输出机器可读结果。
"""
import json
import sys
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from ..core import exitcode, paths
from . import console as console_mod
from . import fingerprint as fingerprint_mod

# M6 §4：valid=false 拒出结论的退出码（复用 EXIT_NETWORK 的数字 5，
# 本地语义与全局「需要外网」无关——sweval 内无网络场景冲突）
EXIT_INVALID_RUN = exitcode.EXIT_NETWORK

_ARMS = ("base", "plugin")
_ARM_LABELS = {"base": "base轮", "plugin": "插件轮"}
# 跨 run 表标签的展示名（数据层键名不改；wall_* 一律展示为「耗时」）
_KEY_LABELS = {"wall_duration_s": "耗时(秒)",
               "avg_wall_duration_s": "平均耗时(秒)"}
_SUMMARY_NAME = "summary.json"
_COMPONENT_SUMMARY = "token-compressor-summary.json"
_RESULT_NAME = "result.json"


def _fmt(value: Any) -> str:
    return "null" if value is None else str(value)


def _delta(a: Any, b: Any, is_rate: bool = False) -> str:
    """b - a 的带符号渲染（非数值 / 含 null → 两值并列无方向）。

    is_rate=True 为比例行：两值按百分数两位小数展示，差值为百分点差
    （如 +5.00 个百分点）；其余按数值原样（浮点消噪）。
    """
    fmt = console_mod._pct if is_rate else _fmt
    if (isinstance(a, (int, float)) and not isinstance(a, bool)
            and isinstance(b, (int, float)) and not isinstance(b, bool)):
        d = b - a
        if is_rate:
            text = "%+.2f 个百分点" % (d * 100.0)
        else:
            if isinstance(d, float):
                d = round(d, 6)  # 消浮点噪声（0.4→0.5 不显示 …98）
            # d 为负时 str 自带负号，不重复拼 "-"
            text = "+%s" % d if d >= 0 else str(d)
        return "%s（%s → %s）" % (text, fmt(a), fmt(b))
    return "%s → %s" % (fmt(a), fmt(b))


def _is_multi(summary: Dict[str, Any]) -> bool:
    """repeat.n > 1 → 多轮口径（段缺失/非法按单轮，与 markdown 同款）。"""
    repeat = summary.get("repeat") \
        if isinstance(summary.get("repeat"), dict) else {}
    n = repeat.get("n")
    return isinstance(n, int) and not isinstance(n, bool) and n > 1


# ---------------------------------------------------------------------------
# 载入（摘要层）
# ---------------------------------------------------------------------------

def _load_json(path: Path) -> Optional[Dict[str, Any]]:
    try:
        with open(str(path), encoding="utf-8") as fh:
            data = json.load(fh)
    except (OSError, ValueError):
        return None
    return data if isinstance(data, dict) else None


def _load_summary(run_id: str) -> Tuple[Optional[Dict[str, Any]], Optional[str]]:
    path = paths.run_dir(run_id) / _SUMMARY_NAME
    summary = _load_json(path)
    if summary is None:
        if not paths.run_dir(run_id).is_dir():
            return None, "run %s 不存在（目录缺失，查 runs/ 清单）" % run_id
        return None, ("run %s 缺 summary.json（先 sweval run / "
                      "sweval resume 生成）" % run_id)
    return summary, None


def _invalid_reason(run_id: str) -> str:
    return console_mod.invalid_reason(run_id)


# ---------------------------------------------------------------------------
# 单 run 分析
# ---------------------------------------------------------------------------

def analyze_single(summary: Dict[str, Any], run_id: str,
                   with_evidence: bool = False,
                   as_json: bool = False) -> int:
    if as_json:
        print(json.dumps(_single_payload(summary, run_id, with_evidence),
                         ensure_ascii=False, indent=2))
        return exitcode.EXIT_OK
    # 统一总结块（与 run 结束自动输出逐字一致，渲染在 console 模块）
    console_mod.render_summary(run_id, summary)
    if with_evidence:
        _print_evidence(run_id)
    return exitcode.EXIT_OK


def _single_payload(summary: Dict[str, Any], run_id: str,
                    with_evidence: bool) -> Dict[str, Any]:
    payload = {
        "run_id": run_id,
        "gate": summary.get("gate"),
        "samples": summary.get("samples"),
        "valid": summary.get("valid"),
        "arms": summary.get("arms"),
        "states": summary.get("states"),
        "savings": summary.get("savings"),
        "cost_per_resolved": summary.get("cost_per_resolved"),
        "repeat": summary.get("repeat"),
        "fingerprint_missing": summary.get("fingerprint_missing"),
        "tasks": summary.get("tasks"),
    }
    if _is_multi(summary):
        # 多轮：分任务聚合段（n==1 键集不变，报告层分流不读新键）
        payload["per_task"] = summary.get("per_task")
    if with_evidence:
        payload["evidence"] = _evidence_report(run_id)
    return payload


# ---------------------------------------------------------------------------
# 证据目录核对（仅 --with-evidence 才触碰）
# ---------------------------------------------------------------------------

def _evidence_leaves(arm_root: Path) -> Tuple[List[Tuple[Path, str]], bool]:
    """证据叶子目录收集：多轮布局下钻 <iid>/round-N，老 run 平铺。

    返回 ((叶子目录, 展示名) 列表, 是否发现轮目录)。iid 目录下有
    round-* 子目录即按多轮处理（新 run 一律轮目录布局，老 run 平铺
    单层；逐 iid 判定以兼容异常混合布局）。展示名：平铺为 iid，
    多轮为 <iid>/round-N。
    """
    leaves: List[Tuple[Path, str]] = []
    has_rounds = False
    for entry in sorted(arm_root.iterdir()):
        if not entry.is_dir():
            continue
        round_dirs = [d for d in sorted(entry.iterdir())
                      if d.is_dir() and d.name.startswith("round-")]
        if round_dirs:
            has_rounds = True
            for d in round_dirs:
                leaves.append((d, "%s/%s" % (entry.name, d.name)))
        else:
            leaves.append((entry, entry.name))
    return leaves, has_rounds


def _evidence_report(run_id: str) -> Dict[str, Any]:
    rd = paths.run_dir(run_id)
    report: Dict[str, Any] = {}
    for arm in _ARMS:
        arm_root = rd / arm
        tasks = 0
        missing_result = []
        missing_component = [] if arm == "plugin" else None
        error = None
        has_rounds = False
        try:
            if arm_root.is_dir():
                # 多轮布局逐轮核对（老 run 平铺单层，只读兼容）
                leaves, has_rounds = _evidence_leaves(arm_root)
                for leaf, label in leaves:
                    tasks += 1
                    if not (leaf / _RESULT_NAME).is_file():
                        missing_result.append(label)
                    if arm == "plugin" and not (
                            leaf / _COMPONENT_SUMMARY).is_file():
                        missing_component.append(label)
        except OSError as e:
            error = "证据目录不可读：%s" % e
        sub: Dict[str, Any] = {
            "tasks": tasks,
            "missing_result": missing_result,
        }
        if arm == "plugin":
            sub["missing_component_summary"] = missing_component
        if has_rounds:
            # 多轮布局标记（平铺老 run 无该键 → --json 输出不变）
            sub["multi_round"] = True
        if error:
            sub["error"] = error
        report[arm] = sub
    return report


def _print_evidence(run_id: str) -> None:
    report = _evidence_report(run_id)
    print("  证据目录核对（--with-evidence）：")
    for arm in _ARMS:
        sub = report.get(arm) or {}
        label = _ARM_LABELS[arm]
        if sub.get("error"):
            print("    %s：%s" % (label, sub["error"]))
            continue
        line = "    %s：目录 %s 个，result.json 缺失 %d" % (
            label, sub.get("tasks"), len(sub.get("missing_result") or []))
        if arm == "plugin":
            line += "，token-compressor-summary.json 缺失 %d" % len(
                sub.get("missing_component_summary") or [])
        if sub.get("multi_round"):
            line += "（多轮布局，已下钻 <iid>/round-N 核对）"
        print(line)


# ---------------------------------------------------------------------------
# 跨 run 分析
# ---------------------------------------------------------------------------

def analyze_cross(a: Dict[str, Any], b: Dict[str, Any],
                  run_id_a: str, run_id_b: str,
                  with_evidence: bool = False,
                  as_json: bool = False) -> int:
    diffs = fingerprint_mod.compare(a.get("fingerprint"),
                                    b.get("fingerprint"))
    delta = _cross_delta(a, b)
    multi_any = _is_multi(a) or _is_multi(b)
    if as_json:
        payload = {
            "run_ids": [run_id_a, run_id_b],
            "fingerprint_diffs": diffs,
            "comparable": not diffs,
            "delta": dict((label, {"a": pair[0], "b": pair[1]})
                          for label, pair, _ in delta),
        }
        if multi_any:
            # 多轮：轮次与分任务聚合（两侧 n==1 键集不变）
            payload["repeat"] = {"a": a.get("repeat"), "b": b.get("repeat")}
            payload["per_task"] = {"a": a.get("per_task"),
                                   "b": b.get("per_task")}
        if with_evidence:
            payload["evidence"] = {run_id_a: _evidence_report(run_id_a),
                                   run_id_b: _evidence_report(run_id_b)}
        print(json.dumps(payload, ensure_ascii=False, indent=2))
        return exitcode.EXIT_OK
    print("跨 run 分析：%s vs %s（输入：两份 summary.json 摘要层）"
          % (run_id_a, run_id_b))
    if diffs:
        print("  指纹比对：不一致 %d 项（逐条如下）" % len(diffs))
        for line in diffs:
            print("    - %s" % line)
        print("  注意：指纹不一致（不可比），以下差值仅参考")
    else:
        print("  指纹比对：一致（可比）")
    if multi_any:
        # 多轮：轮次行（任一侧多轮 → 主指标已换成功率/每次均值口径）
        rep_a = a.get("repeat") if isinstance(a.get("repeat"), dict) else {}
        rep_b = b.get("repeat") if isinstance(b.get("repeat"), dict) else {}
        print("  repeat：a=%s b=%s（任一侧多轮：主指标为成功率/每次"
              "执行均值口径）" % (_fmt(rep_a.get("n")), _fmt(rep_b.get("n"))))
    print("  主指标差值（%s → %s）：" % (run_id_a, run_id_b))
    rows = []
    for label, pair, is_rate in delta:
        fmt = console_mod._pct if is_rate else _fmt
        rows.append((label, fmt(pair[0]), fmt(pair[1]),
                     _delta(pair[0], pair[1], is_rate)))
    for line in console_mod.render_table(
            ("项目", "a（%s）" % run_id_a, "b（%s）" % run_id_b,
             "差值(b-a)"), rows):
        print("  %s" % line)
    if with_evidence:
        _print_evidence(run_id_a)
        _print_evidence(run_id_b)
    return exitcode.EXIT_OK


def _cross_delta(a: Dict[str, Any], b: Dict[str, Any]
                 ) -> List[Tuple[str, Tuple[Any, Any], bool]]:
    """(标签, (a值, b值), 是否比例) 列表——比例行按百分数展示。

    值一律原样取自两份 summary.json（--json 输出为数据层原值）；
    展示名与单 run 统一总结块一致（base轮/插件轮、Agent框架数据、
    组件数据）。
    """
    out: List[Tuple[str, Tuple[Any, Any], bool]] = []
    out.append(("samples", (a.get("samples"), b.get("samples")), False))
    arms_a = a.get("arms") if isinstance(a.get("arms"), dict) else {}
    arms_b = b.get("arms") if isinstance(b.get("arms"), dict) else {}
    if _is_multi(a) or _is_multi(b):
        # 多轮口径：绝对量随轮数放大不可比 → 成功率/每次执行均值
        # （老 run 无这些键 → null 并列展示，方向仅参考）
        keys = ("tasks", "runs", "success_rate", "avg_tokens_per_run",
                "avg_llm_steps", "avg_tool_steps", "avg_wall_duration_s",
                "cost_per_resolved")
    else:
        keys = ("resolved", "unresolved", "total_tokens", "llm_steps",
                "tool_steps", "wall_duration_s", "cost_per_resolved")
    for arm in _ARMS:
        sa = arms_a.get(arm) if isinstance(arms_a.get(arm), dict) else {}
        sb = arms_b.get(arm) if isinstance(arms_b.get(arm), dict) else {}
        for key in keys:
            out.append(("%s.%s" % (_ARM_LABELS[arm],
                                   _KEY_LABELS.get(key, key)),
                        (sa.get(key), sb.get(key)),
                        key == "success_rate"))
    sav_a = a.get("savings") if isinstance(a.get("savings"), dict) else {}
    sav_b = b.get("savings") if isinstance(b.get("savings"), dict) else {}
    fr_a = sav_a.get("framework_real") if isinstance(
        sav_a.get("framework_real"), dict) else {}
    fr_b = sav_b.get("framework_real") if isinstance(
        sav_b.get("framework_real"), dict) else {}
    out.append(("Agent框架数据.差值比例",
                (fr_a.get("rate"), fr_b.get("rate")), True))
    tp_a = sav_a.get("token-compressor_panel") if isinstance(
        sav_a.get("token-compressor_panel"), dict) else {}
    tp_b = sav_b.get("token-compressor_panel") if isinstance(
        sav_b.get("token-compressor_panel"), dict) else {}
    out.append(("组件数据.差值比例",
                (tp_a.get("rate"), tp_b.get("rate")), True))
    ft_a = sav_a.get("full_text") if isinstance(
        sav_a.get("full_text"), dict) else {}
    ft_b = sav_b.get("full_text") if isinstance(
        sav_b.get("full_text"), dict) else {}
    out.append(("组件数据.全文节省率",
                (ft_a.get("rate"), ft_b.get("rate")), True))
    out.append(("cost_per_resolved（run 级）",
                (a.get("cost_per_resolved"), b.get("cost_per_resolved")),
                False))
    return out


# ---------------------------------------------------------------------------
# CLI 入口
# ---------------------------------------------------------------------------

def run(args: Any, logger: Optional[Any] = None) -> int:
    """cli 挂接：args.run_ids（1~2 个）/ with_evidence / json。"""
    run_ids = [str(r) for r in (getattr(args, "run_ids", None) or [])]
    if not 1 <= len(run_ids) <= 2:
        sys.stderr.write("参数错误：analyze 接受 1~2 个 run_id\n")
        return exitcode.EXIT_ARGS
    if len(set(run_ids)) != len(run_ids):
        sys.stderr.write("参数错误：两个 run_id 相同（无意义比对）\n")
        return exitcode.EXIT_ARGS

    as_json = bool(getattr(args, "json", False))
    with_evidence = bool(getattr(args, "with_evidence", False))

    summaries: List[Dict[str, Any]] = []
    for rid in run_ids:
        summary, err = _load_summary(rid)
        if err is not None:
            sys.stderr.write("%s\n" % err)
            return exitcode.EXIT_FAIL
        if summary.get("valid") is not True:
            # M6 §4：valid=false 拒出结论（退出码 5，只打印 invalid_reason）
            reason = _invalid_reason(rid)
            if as_json:
                print(json.dumps({"run_id": rid, "valid": False,
                                  "invalid_reason": reason},
                                 ensure_ascii=False, indent=2))
            else:
                print("run %s 无效（valid=false），拒绝出结论：%s"
                      % (rid, reason))
            return EXIT_INVALID_RUN
        summaries.append(summary)

    if len(summaries) == 1:
        return analyze_single(summaries[0], run_ids[0],
                              with_evidence=with_evidence, as_json=as_json)
    return analyze_cross(summaries[0], summaries[1], run_ids[0], run_ids[1],
                         with_evidence=with_evidence, as_json=as_json)
