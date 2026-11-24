# Copyright (c) KylinSoft Co., Ltd. 2026.All rights reserved.
# sweval is licensed under MIT LICENSE.
# See LICENSE file for more details.

# -*- coding: utf-8 -*-
"""sweval 统一 CLI 入口。

Step 1：--version / checkout / task list / task doctor（只读）。
Step 2：task add / enable / disable / activate / release（写操作，M1）。
Step 3：task remove（流程 D：交互勾选 + 释放量预览 + y/n 确认 + 精确回收，
        --purge 连带删池 tar）。
Step 4：task info（只读详情）+ task doctor --fix（自动修复 #9/#14/#15）。
Step 5：agent 适配层（M3：sweval/agent/ 的 AgentAdapter + OpencodeAdapter，
        供 M4 runner 消费；本步不新增 CLI 命令）。
Step 6：runner 端到端最小闭环（M4：run / resume / gc；指标计算归 M5/M6）。
Step 7：M5 指标计算（metrics.json，runner 收尾内部产出，无新增 CLI 命令）。
Step 8：M6 汇总报告（summary.json / summary.md 由 run/resume 收尾自动
        产出；本步新增 analyze 命令：单/跨 run 分析 + 门槛判定）。
"""

import argparse
import sys
from typing import List, Optional

from . import __version__
from .agent import registry as agent_registry
from .component import registry as component_registry
from .core import exitcode, log, paths
from .core.checks import has_fail, render_json, render_text
from .env import checks as env_checks
from .report import analyze as analyze_cmd
from .runner import history as history_cmd
from .runner import run as run_cmd  # run.py 含 run / resume / gc 三个入口
from .taskset.commands import activate as activate_cmd
from .taskset.commands import add as add_cmd
from .taskset.commands import doctor as doctor_cmd
from .taskset.commands import enable as enable_cmd
from .taskset.commands import info as info_cmd
from .taskset.commands import list as list_cmd
from .taskset.commands import release as release_cmd
from .taskset.commands import remove as remove_cmd
from .taskset.schema import TasksetError, VALID_STATES


def build_parser():
    # type: () -> argparse.ArgumentParser
    parser = argparse.ArgumentParser(
        prog="sweval",
        description="离线 SWE-bench 评测（token-compressor token 节省率）",
        epilog="典型流程：checkout → task add（外网，tar 落数据仓）→ tar "
               "送达内网机 → task activate → run → analyze → task release\n"
               "数据目录：~/.local/share/sweval（镜像池 task-img/ 在其下；"
               "$SWEVAL_DATA_DIR 可覆盖）\n"
               "退出码：0 成功 / 1 失败 / 2 参数错\n"
               "        3 sha256 不符（run 复用为 run_id 冲突）\n"
               "        4 磁盘不足（run 复用为 activate 失败）\n"
               "        5 需外网不可达（analyze 复用为 run 无效、拒出结论）",
        formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--version", action="version",
                        version="sweval %s" % __version__)
    sub = parser.add_subparsers(dest="command", metavar="COMMAND",
                                required=True)

    p_checkout = sub.add_parser(
        "checkout", help="环境体检（宿主机 / docker / opencode 前置条件）",
        description="环境体检（E-1：#1~#5、#13、#16~#24）：Python 与依赖、"
                    "docker 可用性与磁盘余量、opencode 与 token-compressor "
                    "插件是否"
                    "就绪。全 PASS 退出 0，任一 FAIL 退出 1。")
    p_checkout.add_argument("--json", action="store_true",
                            help="以 JSON 输出检查结果")
    p_checkout.add_argument("--deep", action="store_true",
                            help="追加 #23：真实跑一次 opencode 验证插件已加载"
                                 "（会产生一次真实 LLM 调用）")
    p_checkout.add_argument("--min-disk", type=int, default=40, metavar="GIB",
                            help="磁盘余量下限（GiB，默认 40）")
    p_checkout.set_defaults(func=_cmd_checkout)

    p_task = sub.add_parser(
        "task", help="任务集管理（添加 / 启用 / 激活 / 回收 / 删除）",
        description="任务集管理：数据集是唯一元数据源（直读随仓 jsonl），"
                    "index.json 落本机实测事实（两态 registered/active，"
                    "enabled 正交），数据仓池 tar（task-img/）是唯一分发"
                    "介质；ID 支持 instance_id 全等或 repo 前缀匹配。")
    task_sub = p_task.add_subparsers(dest="task_command", metavar="SUBCOMMAND",
                                     required=True)

    p_list = task_sub.add_parser(
        "list", help="列出任务集（先池同步后渲染）",
        description="列出任务集：先探测数据仓镜像池并做池同步（离线校验 "
                    "tar 完整性与镜像名、将数据集中已知且校验通过的 tar "
                    "补注册进 index——mv 落池后无需 activate 即可看到），"
                    "再按 index 渲染。数据集全集的浏览与选择入口在 task "
                    "add 的交互界面。表格列 INSTANCE_ID / STATE / ENABLED "
                    "/ TAR（池在场性），--json 输出完整条目。空集也返回 "
                    "0。")
    p_list.add_argument("--dataset", metavar="PATH",
                        help="数据集 jsonl 路径（池校验用；默认包内置 "
                             "data/SWE-bench_Lite_test.jsonl）")
    p_list.add_argument("--state", choices=VALID_STATES,
                        help="只列该状态的任务（缺省列全部）")
    p_list.add_argument("--json", action="store_true",
                        help="以 JSON 输出任务列表（含镜像指纹与 tar 在场位）")
    p_list.set_defaults(func=_cmd_task_list)

    p_doctor = task_sub.add_parser(
        "doctor", help="任务集体检（index 与镜像一致性）",
        description="任务集体检（E-2：#9、#14、#15）：#9 active 任务镜像 "
                    "missing / 指纹不符；#14 本地孤儿镜像（无 active 记录"
                    "引用）；#15 孤儿会话（work/ 残留 + 镜像残留）。docker "
                    "不可用时三项降级 WARN 不判 FAIL。只读，除非给 --fix。")
    p_doctor.add_argument("--fix", action="store_true",
                          help="自动修复可修项（#9 自动 release / #14 精确"
                               " rmi / #15 逐镜像回收）")
    p_doctor.add_argument("--confirm", action="store_true",
                          help="配合 --fix：破坏性动作（release / 镜像与"
                               "会话回收）前逐项 y/n 确认")
    p_doctor.add_argument("--json", action="store_true",
                          help="以 JSON 输出检查结果")
    p_doctor.set_defaults(func=_cmd_task_doctor)

    p_add = task_sub.add_parser(
        "add", help="从官方数据集选任务入交付池（需外网）",
        description="流程 A'（外网机执行）：从官方数据集挑任务 → docker pull "
                    "评测镜像 → docker save 原子落数据仓池 tar（task-img/"
                    "<id>.tar，目录即清单）→ 实测镜像指纹写 index"
                    "（registered）。池 tar 是唯一分发介质，送达内网机"
                    "（mv 进其数据仓 task-img/）后 task activate 直接 load。"
                    "无参数且在终端时进入分级交互勾选。",
        parents=[add_cmd.build_arg_parser()])
    p_add.set_defaults(func=_cmd_task_add)

    p_enable = task_sub.add_parser(
        "enable", help="启用任务（只改 enabled 位）",
        description="启用任务（只改 enabled 位，不动 state）。默认评测集 = "
                    "registered/active 且 enabled；被禁用的任务 run 时不会"
                    "入选。")
    p_enable.add_argument("ids", nargs="*", metavar="ID",
                          help="任务 instance_id 或 repo 前缀（可多个）；"
                               "无参数且在终端时进入开关编辑（勾 = 启用）")
    p_enable.add_argument("--all", action="store_true",
                          help="作用于任务集中的全部任务")
    p_enable.set_defaults(action="enable", func=_cmd_task_enable)

    p_disable = task_sub.add_parser(
        "disable", help="禁用任务（只改 enabled 位）",
        description="禁用任务（只改 enabled 位，不动 state，不删任何数据）。"
                    "禁用后该任务不进入默认评测集，可随时 enable 恢复。")
    p_disable.add_argument("ids", nargs="*", metavar="ID",
                           help="任务 instance_id 或 repo 前缀（可多个）；"
                                "无参数且在终端时进入开关编辑（勾 = 启用）")
    p_disable.add_argument("--all", action="store_true",
                           help="作用于任务集中的全部任务")
    p_disable.set_defaults(action="disable", func=_cmd_task_enable)

    p_activate = task_sub.add_parser(
        "activate", help="激活会话（load 池 tar）",
        description="激活会话（流程 B'）：从数据仓池 task-img/<id>.tar docker "
                    "load 镜像 → 实测镜像指纹与 index 比对 → 落会话三件套"
                    "（tasks.json / eval.jsonl / prompts/），并打印 "
                    "session_id（run 与 release 都吃这个号）。任务状态转 "
                    "active。",
        parents=[activate_cmd.build_arg_parser()])
    p_activate.set_defaults(func=_cmd_task_activate)

    p_release = task_sub.add_parser(
        "release", help="回收会话（删容器 + rmi 镜像）",
        description="回收会话（流程 C'）：删残留容器 → 引用计数（末位引用才 "
                    "rmi 镜像）→ 任务状态回 registered、清 active_session。"
                    "work/<sid>/ 下证据文件（tasks.json / eval.jsonl / "
                    "prompts/ / 日志）一律保留；池 tar 常驻不动。已回收的"
                    "会话重跑幂等收尾。")
    p_release.add_argument("session_id", nargs="?", default="",
                           metavar="SESSION_ID",
                           help="要回收的会话号（sweval task activate 输出）；"
                                "给了 --all 时必须省略")
    p_release.add_argument("--all", action="store_true",
                           help="回收 index 中全部 active 会话（与 SESSION_ID "
                                "互斥；逐个回收，任一失败不中断，末尾汇总）")
    p_release.set_defaults(func=_cmd_task_release)

    p_remove = task_sub.add_parser(
        "remove", help="删除任务（回收镜像 / 会话，--purge 连删池 tar）",
        description="流程 D：交互勾选 → 释放量预览 → y/n 确认 → 精确回收"
                    "（镜像 + 残留会话）并从 index 摘除条目；--purge 连带"
                    "删池 tar（该任务彻底离场）。不做 docker prune；active "
                    "任务需 --force 先内联 release。")
    p_remove.add_argument("ids", nargs="*", metavar="ID",
                          help="任务 instance_id 或 repo 前缀（可多个）；"
                               "无参数且在终端时进入删除勾选（初始全不勾，"
                               "active 需 --force）")
    p_remove.add_argument("-y", "--yes", action="store_true", dest="yes",
                          help="跳过删除前 y/n 二次确认（非终端必用）")
    p_remove.add_argument("--force", action="store_true",
                          help="对 active 任务先内联 release 再删除")
    p_remove.add_argument("--purge", action="store_true",
                          help="连带删除数据仓池 <id>.tar（默认保留）")
    p_remove.set_defaults(func=_cmd_task_remove)

    p_info = task_sub.add_parser(
        "info", help="查看任务详情（基本信息 + 提示词）",
        description="只读查看单个任务（数据集全集检索，不必已注册）：index "
                    "条目字段（state/enabled/镜像/会话）与评测提示词。提示词"
                    "优先读 active 会话落盘的 prompts/<instance_id>.txt，"
                    "否则读数据集记录。终端默认截断预览，--full 全量；--json "
                    "机器可读（恒全量）。")
    p_info.add_argument("task_id", metavar="ID",
                        help="任务 instance_id 或唯一 repo 前缀")
    p_info.add_argument("--dataset", metavar="PATH",
                        help="数据集 jsonl 路径（默认用包内置 "
                             "data/SWE-bench_Lite_test.jsonl）")
    p_info.add_argument("--full", action="store_true",
                        help="终端模式全量展示提示词（默认超长截断）")
    p_info.add_argument("--json", action="store_true",
                        help="JSON 输出（提示词恒全量）")
    p_info.set_defaults(func=_cmd_task_info)

    # ---- M4 runner（Step 6） ----------------------------------------------
    p_run = sub.add_parser(
        "run", help="端到端评测（base 轮 / 插件轮对照）",
        description="端到端评测：分配 run_id → 复查环境 → activate 会话 → 预热"
                    "轮（插件就绪 + 计数归零）→ 逐任务串行跑 base 轮 / 插件轮"
                    " → swebench eval → 合并计数库 + release 会话 → 落盘 "
                    "runs/<run_id>/（run.log、run.json、metrics.json、"
                    "summary.json/md 与各轮 context.json / patch.diff）。")
    p_run.add_argument("--ids", default="", metavar="A,B",
                       help="任务 instance_id（逗号分隔；缺省取 enabled 且 "
                            "installed/active 全集）")
    p_run.add_argument("--repeat", type=int, default=1, metavar="N",
                       help="多轮实验轮数：每任务重复 N 轮串行执行"
                            "（每轮 base/plugin 各一次，jobs 恒 1）；"
                            "N>1 时 summary 为成功率/均值口径并附逐轮明细")
    p_run.add_argument("--model", default=None, metavar="M",
                       help="agent 模型名（透传 opencode --model）")
    p_run.add_argument("--agent", default=None, metavar="NAME",
                       choices=agent_registry.known_agents(),
                       help="agent 框架名（默认 opencode；候选自 agent "
                            "注册表，新框架注册后自动出现在此）")
    p_run.add_argument("--component", default=None, metavar="NAME",
                       choices=component_registry.known_components(),
                       help="被测组件名（默认 token-compressor；候选自组件"
                            "注册表，新组件注册后自动出现在此）")
    p_run.add_argument("--agent-timeout", type=int, default=None,
                       dest="agent_timeout", metavar="S",
                       help="单轮 agent 超时秒数（缺省按 --env-mode 取："
                            "ready 1800 / bare 3600——bare 要装依赖建 venv，"
                            "耗时更长；双轮共用）")
    p_run.add_argument("--eval-timeout", type=int, default=900,
                       dest="eval_timeout", metavar="S",
                       help="单轮 swebench eval 超时秒数（默认 900）")
    p_run.add_argument("--retries", type=int, default=1, metavar="N",
                       help="可重试失败（超时/429/5xx）的额外重试次数"
                            "（默认 1，总尝试 = N+1）")
    p_run.add_argument("--no-warmup", action="store_true", dest="no_warmup",
                       help="跳过预热轮（插件依赖就绪 + 计数归零）")
    p_run.add_argument("--jobs", type=int, default=1, metavar="N",
                       help="并行度（M4 仅支持 1：串行是 M5 隔离前提）")
    p_run.add_argument("--env-fallback",
                       choices=("ask", "auto", "warn", "skip", "abort"),
                       default="ask", dest="env_fallback",
                       help="任务 conda 环境不可用时的处置（E-plan §4.7）："
                            "ask=启动前汇总交互询问（非 TTY 退化 auto，默认）；"
                            "auto=不询问直接回退纯代码模式（该任务对照无效）；"
                            "warn=带警告继续用已就绪环境（仅导入烟测未通过时"
                            "有效，该任务证据强度降级；其余失败点无环境可带，"
                            "降级为回退纯代码模式）；"
                            "skip=跳过该任务记 env_error；abort=中止 run")
    p_run.add_argument("--env-mode", choices=("ready", "bare"),
                       default="ready", dest="env_mode",
                       help="agent 工作环境模式：ready=注入镜像提取的 conda "
                            "环境（开箱即用，默认）；bare=宿主机裸环境"
                            "（复现 intranet_package：agent 自建 venv 自装"
                            "依赖，需自行处理 pip 源可达性）")
    p_run.add_argument("--overwrite", action="store_true",
                       help="run_id 目录冲突时删除重建（默认拒绝，退出码 3）")
    p_run.set_defaults(func=_cmd_run)

    p_resume = sub.add_parser(
        "resume", help="断点续跑（只补缺失的轮）",
        description="断点续跑：粒度 = 轮（base / 插件），只补 state∈{timeout, "
                    "env_error} 或 result.json 缺失的轮；已完成的轮结果原样"
                    "沿用。未显式覆盖的参数一律沿用 run.json 里的记录，收尾"
                    "同样重算指标与 summary。")
    p_resume.add_argument("run_id", metavar="RUN_ID",
                          help="sweval run 输出的 run 号")
    p_resume.add_argument("--retries", type=int, default=-1, metavar="N",
                          help="覆盖 run.json 记录的重试次数（默认沿用）")
    p_resume.add_argument("--env-fallback",
                          choices=("ask", "auto", "warn", "skip", "abort"),
                          default=None, dest="env_fallback",
                          help="覆盖 run.json 记录的 env 失败处置（默认沿用）")
    p_resume.add_argument("--env-mode", choices=("ready", "bare"),
                          default=None, dest="env_mode",
                          help="覆盖 run.json 记录的环境模式（默认沿用）")
    p_resume.set_defaults(func=_cmd_resume)

    p_history = sub.add_parser(
        "history", help="列出已有 run（只读）",
        description="只读列出历史 run：扫 runs/ 下各 run.json，"
                    "表格列 run_id / 起止时间（本地时区）/ 状态 / 是否有效 / "
                    "任务数，最新在前。run.json 缺失或损坏的目录记 ? 行。")
    p_history.add_argument("--limit", type=int, default=20, metavar="N",
                           help="只显示最新 N 条（默认 20；--json 恒全量）")
    p_history.add_argument("--json", action="store_true",
                           help="JSON 输出（含 run 目录路径，恒全量）")
    p_history.set_defaults(func=_cmd_history)

    p_gc = sub.add_parser(
        "gc", help="回收历史 runs/ 与 work/（按 mtime 或指定 run）",
        description="回收历史 runs/ 与 work/ 目录：按 mtime（--older-than "
                    "Nd）或精确指定（--run-id）；index 中 active 会话的 "
                    "work/<sid> 与正在执行的 run 一律跳过。不动镜像、"
                    "bundle 与 tasks/（那是 task remove 的活）。")
    p_gc.add_argument("--older-than", default="", metavar="ND",
                      dest="older_than",
                      help="如 30d：只清最后修改早于 N 天的目录（与 "
                           "--run-id 二选一）")
    p_gc.add_argument("--run-id", default=None, metavar="RUN_ID",
                      dest="run_id",
                      help="精确删除指定 run 的 runs/<RUN_ID>/ 目录（与 "
                           "--older-than 二选一；running 的 run 拒删）")
    p_gc.add_argument("--dry-run", action="store_true", dest="dry_run",
                      help="只列清单与预计释放量，不删除")
    p_gc.set_defaults(func=_cmd_gc)

    # ---- M6 report（Step 8） ----------------------------------------------
    p_analyze = sub.add_parser(
        "analyze", help="单/跨 run 分析（门槛判定 + 节省率）",
        description="单/跨 run 分析（M6）：门槛判定 + token 节省率 + 主指标差值。"
                    "默认只读 run 根摘要层（summary.json / metrics.json / "
                    "run.json）；summary 标 valid=false 时拒出结论并退出 5。"
                    "给 1 个 RUN_ID = 单 run 分析；2 个 = 跨 run 指纹比对 + "
                    "差值（两个号不能相同）。")
    p_analyze.add_argument("run_ids", nargs="+", metavar="RUN_ID",
                           help="run 号（1 个 = 单 run 分析；2 个 = 跨 run "
                                "指纹比对 + 主指标差值；超过 2 个报参数错）")
    p_analyze.add_argument("--with-evidence", action="store_true",
                           dest="with_evidence",
                           help="允许下钻证据目录（base/<iid>/、plugin/<iid>/；"
                                "默认只 open run 根摘要层文件）")
    p_analyze.add_argument("--json", action="store_true",
                           help="以 JSON 输出分析结果")
    p_analyze.set_defaults(func=_cmd_analyze)

    return parser


def _taskset_logger():
    # type: () -> "logging.Logger"
    # task 命令族公共咽喉点：首个 task 命令把数据仓骨架（task-img/）落位，
    # 与 audit 日志建 logs/ 同机理——安装冒烟跑 task list 即目录就位，
    # 用户 mv 镜像 tar 的目标目录天然存在。
    paths.ensure(paths.image_pool_dir())
    return log.get_logger("sweval.taskset",
                          audit_path=paths.logs_dir() / "taskset.log")


def _cmd_checkout(args):
    # type: (argparse.Namespace) -> int
    logger = log.get_logger("sweval.env")
    results = env_checks.run_checks(min_disk_gib=args.min_disk,
                                     deep=args.deep, logger=logger)
    if args.json:
        print(render_json(results))
    else:
        print(render_text(results))
    return exitcode.EXIT_FAIL if has_fail(results) else exitcode.EXIT_OK


def _cmd_task_list(args):
    # type: (argparse.Namespace) -> int
    return list_cmd.run(args, _taskset_logger())


def _cmd_task_doctor(args):
    # type: (argparse.Namespace) -> int
    return doctor_cmd.run(args, _taskset_logger())


def _cmd_task_add(args):
    # type: (argparse.Namespace) -> int
    return add_cmd.run(args, _taskset_logger())


def _cmd_task_enable(args):
    # type: (argparse.Namespace) -> int
    return enable_cmd.run(args, _taskset_logger())


def _cmd_task_activate(args):
    # type: (argparse.Namespace) -> int
    return activate_cmd.run(args, _taskset_logger())


def _cmd_task_release(args):
    # type: (argparse.Namespace) -> int
    return release_cmd.run(args, _taskset_logger())


def _cmd_task_remove(args):
    # type: (argparse.Namespace) -> int
    return remove_cmd.run(args, _taskset_logger())


def _cmd_task_info(args):
    # type: (argparse.Namespace) -> int
    return info_cmd.run(args, _taskset_logger())


def _cmd_run(args):
    # type: (argparse.Namespace) -> int
    # runner 自建 audit（runs/<run_id>/run.log），不吃全局 taskset.log
    return run_cmd.run(args, None)


def _cmd_resume(args):
    # type: (argparse.Namespace) -> int
    return run_cmd.resume(args, None)


def _cmd_history(args):
    # type: (argparse.Namespace) -> int
    # 只读不吃全局日志；结果直接上 stdout
    return history_cmd.run(args, None)


def _cmd_gc(args):
    # type: (argparse.Namespace) -> int
    return run_cmd.gc(args, _taskset_logger())


def _cmd_analyze(args):
    # type: (argparse.Namespace) -> int
    # 只读分析不吃全局日志；结果直接上 stdout
    return analyze_cmd.run(args, None)


def main(argv=None):
    # type: (Optional[List[str]]) -> int
    parser = build_parser()
    args = parser.parse_args(argv)
    func = getattr(args, "func", None)
    if func is None:
        parser.print_help(sys.stderr)
        return exitcode.EXIT_ARGS
    try:
        return func(args)
    except TasksetError as exc:
        sys.stderr.write("任务集错误：%s\n" % exc)
        return exitcode.EXIT_FAIL


if __name__ == "__main__":
    sys.exit(main())
