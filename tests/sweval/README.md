# sweval

离线 SWE-bench 评测工具：同一环境跑 base（不带插件）/ plugin（带 token-compressor 插件）双轮对照，测量 token 节省率并给出门槛结论；`--repeat N` 可开多轮实验（每任务重复 N 次，报告转成功率/均值口径）。

每个任务在其专属镜像的容器内执行：agent 的全部命令直接跑在容器里，与宿主环境隔离；容器复用宿主网络出口，内网源/代理配置自动生效。

## 快速开始

前提：x86_64 + Python 3.10~3.13，已完成安装（见下节），docker 可用。

典型流程：外网机选任务导出镜像 tar → tar 送达内网机 → 评测 → 查看报告。

```bash
# 0. 环境体检（docker / opencode / token-compressor / rtk / 磁盘余量）
sweval checkout

# 1. 外网机：选任务，拉取镜像并导出 tar 到交付池
sweval task add django__django-12708 scikit-learn__scikit-learn-10297
#   不带参数且在终端时进入交互选择；产物 = ~/.local/share/sweval/task-img/<任务名>.tar

# 2. 将 tar 送达内网机，放入同一交付池目录 ~/.local/share/sweval/task-img/

# 3. 内网机：确认任务已注册（list 自动同步池内 tar）
sweval task list

# 4. 开始评测（自动激活会话并 docker load 镜像）
sweval run
# 或指定任务：
sweval run --ids django__django-12708,scikit-learn__scikit-learn-10297
# 多轮实验（每任务重复 3 轮，报告为成功率/均值口径）：
sweval run --repeat 3

# 5. 查看结果（run 完成时终端会打印 run_id；sweval history 可随时翻历史）
sweval analyze <run_id>                             # 单 run：与 run 收尾逐字一致的总结块
cat ~/.local/share/sweval/runs/<run_id>/summary.md  # 人读报告
sweval analyze <run_id1> <run_id2>                  # 跨 run：指纹比对 + 指标差值
```

`run` 完成时的终端输出（run_id 形如 `20261105T075546-e83c9b`，下为单任务 repeat=1 实例）：

```
run 完成：20261105T075546-e83c9b
run 20261105T075546-e83c9b 总结（输入：summary.json 摘要层）
Agent框架: opencode    有效性: valid=True    门槛: 通过
样本: 任务 1，repeat=1（base轮 1 次、插件轮 1 次）

Token 消耗（单位：tokens）

Agent框架数据
+-----------------------+--------+
| 项目                  | 值     |
+-----------------------+--------+
| base轮token消耗       | 11941  |
| plugin轮token消耗     | 7447   |
| 差值(base轮-plugin轮) | 4494   |
| 差值比例(差值/base轮) | 37.64% |
+-----------------------+--------+

组件数据
+-----------------------------------+--------+
| 项目                              | 值     |
+-----------------------------------+--------+
| 压缩前tokens(before)              | 20615  |
| 压缩后tokens(after)               | 14358  |
| 差值(before-after)                | 6257   |
| 差值比例(差值/before)             | 30.35% |
| 全文节省率(差值/plugin轮实际消耗) | 28.42% |
+-----------------------------------+--------+

能力与步数
+-----------------------+---------+---------+
| 项目                  | base轮  | 插件轮  |
+-----------------------+---------+---------+
| 成功率(resolved/runs) | 100.00% | 100.00% |
| resolved              | 1       | 1       |
| 平均tokens/次         | 11941.0 | 7447.0  |
| 平均llm步/次          | 48.0    | 44.0    |
| 平均tool步/次         | 107.0   | 98.0    |
| 平均耗时(秒)/次       | 916.2   | 853.4   |
+-----------------------+---------+---------+

状态分布
+----------+--------+--------+----------+
| 状态     | base轮 | 插件轮 | 两轮合计 |
+----------+--------+--------+----------+
| resolved | 1      | 1      | 2        |
+----------+--------+--------+----------+

cost_per_resolved: run级=9694.0（base轮=11941.0，插件轮=7447.0）

分任务明细（1 个）
+----------------------+--------+----------+----------+--------+-----+------+----------+-------+---------------------+
| 任务                 | 轮     | state    | resolved | tokens | llm | tool | 耗时(秒) | patch | panel_saved/records |
+----------------------+--------+----------+----------+--------+-----+------+----------+-------+---------------------+
| django__django-12708 | base轮 | resolved | True     | 11941  | 48  | 107  | 916.2    | True  | -                   |
| django__django-12708 | 插件轮 | resolved | True     | 7447   | 44  | 98   | 853.4    | True  | 6257 / 71           |
+----------------------+--------+----------+----------+--------+-----+------+----------+-------+---------------------+

指纹: 完整

注：
1. Agent框架为 opencode（取自 run 配置 config.agent 字段）。
2. Agent框架数据：差值 = base轮token消耗 - plugin轮token消耗；差值比例 = 差值 / base轮token消耗。
3. 组件数据：差值 = 压缩前tokens(before) - 压缩后tokens(after)（逐条记录求和）；差值比例 = 差值 / before；全文节省率 = 差值 / plugin轮实际消耗。
4. 每轮差值 = 该轮全部任务的 (base轮tokens - plugin轮tokens) 之和；mean 为各轮均值，variance 为总体方差（仅 repeat>1 时有）。
5. 成功率 = resolved / runs；cost_per_resolved = 总token消耗 / resolved 数。
6. 分任务聚合表「平均panel_saved/records」列（仅插件轮有值，base轮为 -）：panel_saved 为该任务插件轮组件压缩节省的 tokens（Σtokens_saved，即组件数据差值的逐任务值），panel_records 为压缩记录条数（每条对应一次压缩）；「平均」= 该任务各轮插件轮的均值（repeat=1 即单次原值）。分任务明细表「panel_saved/records」列为同一口径的单次值。

报告: ~/.local/share/sweval/runs/20261105T075546-e83c9b/summary.md
证据目录: ~/.local/share/sweval/runs/20261105T075546-e83c9b
```

`sweval analyze <run_id>` 输出与上面 `run ... 总结` 到 `报告:` 的部分逐字一致。

## 安装与卸载

```bash
bash install.sh                        # 推荐：含 swebench 离线安装与冒烟检查
# 或免安装运行：
PYTHONPATH=<本目录>/src python3 -m sweval <命令>
```

要求与手动安装细节见 `install.sh`；彻底卸载（swebench 依赖 + 数据目录）用 `bash uninstall.sh`（`--keep-data` 保留数据）。

rpm 方式安装（`rpm -ivh sweval-*.rpm`）时，代码装在私有前缀 `/usr/lib/sweval`（含 sweval 本体、swebench 与全部依赖，不进系统 site-packages），命令入口 `/usr/bin/sweval`。卸载用 `rpm -e sweval`，卸载后自动校验并逐条报告残留，机器即恢复原状。数据目录 `~/.local/share/sweval` 按设计保留，需彻底清理时以运行 sweval 的用户执行 `rm -rf ~/.local/share/sweval`。

## 命令总览

| 命令 | 用途 |
|------|------|
| `sweval checkout` | 环境体检（只读） |
| `sweval task <sub>` | 任务集管理（add / list / info / enable / disable / activate / release / doctor / remove） |
| `sweval run` | 端到端评测：双轮对照 + 指标 + 汇总落盘 |
| `sweval resume` | 断点续跑（轮粒度） |
| `sweval history` | 列出历史 run（只读） |
| `sweval gc` | 回收历史 runs/ 与 work/ |
| `sweval analyze` | 单/跨 run 分析（只读） |

---

## sweval checkout

环境体检。逐项输出 `OK / WARN / FAIL / SKIP` 及修复建议。

| 参数 | 说明 |
|------|------|
| `--json` | 以 JSON 输出检查结果 |
| `--deep` | 追加真实运行一次 opencode 验证插件已加载（产生一次真实 LLM 调用） |
| `--min-disk GIB` | 磁盘余量下限（默认 40） |

退出码：0 = 无 FAIL；1 = 存在 FAIL。

---

## sweval task

任务两态生命周期：`registered`（已注册，交付池内有镜像 tar）⇄ `active`（会话激活中）；`enabled` 与状态正交，默认评测集 = enabled 的全部任务。

### task add

外网机选任务入交付池：从官方 SWE-bench_Lite 数据集（300 实例）选任务、`docker pull` 镜像、`docker save` 导出 `<任务名>.tar` 到交付池目录并注册。本地已有镜像自动跳过拉取；单任务失败不弃整批，结束后汇总失败清单。选择条件 `ID` / `--repo` / `--search` 可组合取交集；三者皆无且在终端时进入交互选择（`↑↓` 移动、空格勾选、`a` 全选本仓、`d` 详情、回车确认），非 TTY 报参数错误。

| 参数 | 说明 |
|------|------|
| `ID ...` | instance_id（全名或唯一前缀）或 repo 前缀，可多个；0/多命中报错 |
| `--repo R` | 按仓库过滤（`org/name` 或末段名） |
| `--search W` | instance_id / problem_statement 子串过滤 |
| `--dataset PATH` | 数据集 jsonl（默认用包内置 SWE-bench_Lite_test.jsonl） |
| `--out DIR` | 镜像交付池目录（默认 `~/.local/share/sweval/task-img/`） |
| `--dry-run` | 只打印将入库的任务，不执行 docker |
| `--force` | 池内同名 tar 已存在时重下重存（默认跳过） |
| `--keep-image` | 入库后保留本地镜像（连加多任务省重复 pull；默认自动 rmi） |
| `--skip-pull` | 绝不联网：本地无镜像直接报错 |
| `--pull` | 强制重新 pull |

退出码：0 成功（含幂等跳过）；1 失败；2 参数错误；5 疑似外网不可达。

### task list

列出任务集。先自动同步交付池（校验池内 tar、补注册 `registered`），再渲染表格，列为 `INSTANCE_ID / STATE / ENABLED / TAR`（TAR = 池内介质在场性）。空结果也返回 0。

| 参数 | 说明 |
|------|------|
| `--state STATE` | 按状态过滤：`registered` / `active` |
| `--dataset PATH` | 池同步用的数据集 jsonl（默认包内置） |
| `--json` | JSON 输出（含注册表全部字段） |

### task info

只读查看单个任务：注册状态、镜像、所属会话与评测提示词（active 会话落盘的提示词优先，否则取数据集原文）。终端默认截断预览。

| 参数 | 说明 |
|------|------|
| `ID` | 任务 instance_id 或唯一前缀 |
| `--dataset PATH` | 数据集 jsonl（默认包内置） |
| `--full` | 终端模式全量展示提示词 |
| `--json` | JSON 输出（提示词恒全量） |

退出码：0 成功；2 参数错误。

### task enable / disable

启用/禁用任务（只改 `enabled` 位，不动状态、不删数据，可随时互逆恢复）。带 `ID` 直接生效；`--all` 作用于全部任务；无参数且在终端时进入开关编辑列表。交互键位：`↑/↓` 移动、空格切换、`a` 全选/清空、回车生效、`q`/Ctrl+C 取消（rc=0）。

### task activate

激活会话：`docker load` 交付池内镜像 tar（已加载的自动跳过）、写入会话目录三件套 `tasks.json` / `eval.jsonl` / `prompts/`，任务 → `active`。同批重复执行幂等复用；失败自动回收本次产物。`run` 会在需要时自动调用本命令，也可手动执行。

| 参数 | 说明 |
|------|------|
| `ID ...` | instance_id 或 repo 前缀；缺省取全部 enabled 任务 |
| `--only ID ...` | 只激活其中的指定任务（从更宽的选择里收窄） |
| `--all` | 激活交付池内全部任务（不看 enabled） |
| `--session SID` | 复用指定会话追加激活 |
| `--from DIR` | 镜像交付池目录（默认数据仓路径） |
| `--dataset PATH` | 数据集 jsonl（默认包内置） |
| `--json` | JSON 输出 session_id / work / tasks |

输出：`session_id=<SID>` / `work=<目录>` / `tasks=<数>：<ID>`。退出码：0 成功；1 失败；2 参数错误。

### task release

回收会话：删除残留容器、`docker rmi` 镜像（被其他 active 会话引用的跳过），任务 → `registered`。交付池 tar 与会话目录（`tasks.json` / `eval.jsonl` / `prompts/` / 日志）一律保留。失败的任务保持 active，重跑本命令幂等收尾。`run` 正常结束后会自动 release。

| 参数 | 说明 |
|------|------|
| `SESSION_ID` | activate 输出的会话号（与 `--all` 互斥，二者必给其一） |
| `--all` | 回收全部 active 会话：逐个回收（任一失败不中断，末尾汇总） |

退出码：0 成功（含幂等重跑收尾、`--all` 无待回收会话）；1 存在回收失败；2 参数错误。

### task doctor

任务集体检：孤儿容器/镜像、半激活会话、注册表与池不一致等。docker 不可用时相关项 WARN 跳过，其余照常。

| 参数 | 说明 |
|------|------|
| `--fix` | 自动修复可修项：回收半激活会话、精确删除孤儿镜像、回收孤儿会话 |
| `--confirm` | 配合 `--fix`：破坏性动作前逐项 y/n 确认（非 TTY 跳过并记失败） |
| `--json` | JSON 输出（`--fix` 进度走 stderr） |

退出码：不带 `--fix`：0 无 FAIL / 1 有 FAIL；带 `--fix`：0 可修项全修复且无 FAIL / 1 其余。

### task remove

删除任务并回收磁盘：`docker rmi` 镜像（被引用跳过）→ 删注册表条目；`--purge` 连带删交付池内 tar。会话证据文件保留。无参数且终端时进入删除勾选（初始全不勾，active 不可勾需 `--force`）；勾选后展示待删清单与预计释放量，y/n 二次确认。

| 参数 | 说明 |
|------|------|
| `ID ...` | instance_id 或 repo 前缀；无参数且 TTY 时进入勾选 |
| `-y` / `--yes` | 跳过二次确认（非终端必用） |
| `--force` | 对 active 任务先内联 release 再删除 |
| `--purge` | 连带删除交付池内该任务的 tar（交付机回收空间用） |

退出码：0 成功（含取消）；1 拒绝或删除失败；2 参数错误。

---

## sweval run

端到端评测。流程：分配 run_id → 环境复查（WARN 升 FAIL）→ 激活会话（池内镜像自动 `docker load`）→ 采集指纹 → 预热轮（插件依赖就绪 + 计数归零）→ 逐任务逐轮（`--repeat N`，默认 1）串行跑 base → plugin 两轮（每轮为该任务启动一个容器，agent 全部命令在容器内执行、生成 patch，swebench eval 判 resolved，采集计数/日志）→ 有效性判定 → 自动 release 会话 → 落盘指标与报告。

| 参数 | 说明 |
|------|------|
| `--ids A,B` | 任务 instance_id（逗号分隔；缺省取 enabled 全集，需要时自动激活） |
| `--model M` | agent 模型名（透传 opencode，格式为 `provider/model_name`, 如 `kylin/glm-5.3`） |
| `--agent NAME` | agent 框架名（默认 opencode） |
| `--component NAME` | 被测组件名（默认 token-compressor） |
| `--agent-timeout S` | 单轮 agent 超时秒数（缺省按 `--env-mode` 取：ready 1800 / bare 3600；双轮共用） |
| `--eval-timeout S` | 单轮 swebench eval 超时秒数（默认 900） |
| `--retries N` | 可重试失败（超时/429/5xx）额外重试次数（默认 1，总尝试 = N+1） |
| `--env-mode MODE` | agent 工作环境：`ready`（默认）= 直接用镜像自带环境，开箱即用；`bare` = 容器内自动预建空 venv，agent 用 pip/python 自行安装依赖 |
| `--env-fallback MODE` | 任务环境准备失败时处置：`ask`（默认）= 启动前汇总交互询问（非 TTY 退化 auto）；`auto` = 回退纯代码模式（该任务对照无效）；`warn` = 带警告继续；`skip` = 跳过记 env_error；`abort` = 中止 run |
| `--no-warmup` | 跳过预热轮 |
| `--overwrite` | run_id 目录冲突时覆盖重建（默认拒绝） |
| `--repeat N` | 多轮实验轮数：每任务重复 N 轮串行执行（每轮 base/plugin 各一次；默认 1；N>1 时报告转成功率与均值口径，附分任务逐轮明细与聚合，repeat 段报每轮差值的 mean/variance） |
| `--jobs N` | 并行度，当前仅支持 1（串行是隔离对照前提） |

须知：

- run_id = `<UTC时间戳>-<6hex>`，全量日志 `runs/<run_id>/run.log`。
- 双轮除插件开关外条件相同；base 轮插件计数 records>0 会判 run 无效（`valid=false`，对照失效）。
- 单轮失败不中止 run；Ctrl-C → `status=interrupted` 保留现场供 resume（rc=130）。
- 每完成一轮即原子增量写 run.json（中断不留半截）。
- 完成后自动 release 会话（镜像回收、证据保留）。

退出码：0 成功；1 环境复查/内部失败；2 参数错误；3 run_id 目录冲突；4 激活失败；130 用户中断。

## sweval resume

断点续跑，粒度 = 轮（多轮实验含 repeat 轮次，断点键 = 任务 × base/plugin × 轮次）：只补 `state∈{timeout, env_error}` 或 `result.json` 缺失的轮，其余原样保留。已完成（无可补）的 run 再 resume 会幂等重拼 metrics.json / summary.json / summary.md（代码升级或产物补齐后免手写脚本刷新），不改 status / finished_at。`status=running` 的 run 拒绝 resume。

| 参数 | 说明 |
|------|------|
| `RUN_ID` | run 号 |
| `--retries N` | 覆盖 run.json 记录的重试次数（默认沿用） |
| `--env-mode` / `--env-fallback` | 覆盖 run.json 记录的对应选项（默认一律沿用） |

## sweval history

只读列出历史 run：表格列 `RUN_ID / STARTED_AT / FINISHED_AT / STATUS / VALID / TASKS`（起止时间转本地时区），最新在前；run.json 缺失或损坏的目录记 `?` 行。

| 参数 | 说明 |
|------|------|
| `--limit N` | 只显示最新 N 条（默认 20；`--json` 恒全量） |
| `--json` | JSON 输出（含 run 目录路径） |

退出码：0 成功；2 参数错误。

## sweval gc

回收历史 `runs/` 与 `work/` 目录。不动镜像与交付池（那是 task remove / release 的活）。**注意会连证据目录一起删**，回收前先 `--dry-run` 看清单。

| 参数 | 说明 |
|------|------|
| `--older-than Nd` | 只清最后修改早于 N 天的目录（跳过 active 会话的 work 与正在执行的 run；与 `--run-id` 二选一） |
| `--run-id RUN_ID` | 精确删除指定 run 的 `runs/<RUN_ID>/`（不动 work/；running 拒删；与 `--older-than` 二选一） |
| `--dry-run` | 只列清单与预计释放量，不删除 |

退出码：0 成功（含无可回收项）；1 存在删除失败或 run 正在执行；2 参数错误。

## sweval analyze

只读分析，不落盘不改动任何产物。默认只读 run 摘要层文件，**不触碰 base/、plugin/ 证据目录**；`--with-evidence` 才下钻核对证据完整性。

- **单 run**（1 个 RUN_ID）：与 `run` 收尾输出逐字一致的总结块——门槛判定、样本数、Agent框架数据 / 组件数据 两张字符表、能力与步数、状态分布、cost_per_resolved、分任务、指纹缺项、6 条口径注。`repeat>1` 转成功率 / 每次执行均值口径。
- **跨 run**（2 个 RUN_ID）：指纹比对（镜像 digest、模型、agent/插件版本、插件配置等，不一致时逐条列出差异项）+ 主指标差值表。指纹一致 → 可比；不一致 → 提示「不可比，以下差值仅参考」（rc 仍为 0）。
- `valid=false` 的 run 拒绝出结论（rc=5，只打印 `invalid_reason`，不输出任何指标数字）。

| 参数 | 说明 |
|------|------|
| `RUN_ID [RUN_ID]` | 1 个 = 单 run；2 个 = 跨 run（相同 run_id 或超过 2 个报参数错误） |
| `--with-evidence` | 下钻证据目录，核对各轮 result.json / token-compressor-summary.json 存在性 |
| `--json` | JSON 输出 |

退出码：0 正常（含指纹不一致告警）；1 run 目录/summary 缺失；2 参数错误；5 run 无效拒出结论。

---

## 数据目录与 run 产物结构

数据根默认 `~/.local/share/sweval/`，环境变量 `SWEVAL_DATA_DIR` 覆盖。run_id / session_id 均为 `<UTC时间戳>-<6hex>` 格式。

```
~/.local/share/sweval/
├── index.json                        # 任务注册表（状态/enabled/所属会话）
├── task-img/                         # 镜像交付池（<任务名>.tar，目录即清单）
├── work/<session_id>/                # 会话目录（activate 产出，评测证据保留）
│   ├── tasks.json / eval.jsonl / prompts/
├── runs/<run_id>/
│   ├── run.json                      # run 全量状态（config/results/指纹，增量原子写）
│   ├── run.log                       # 全量日志
│   ├── metrics.json                  # 指标全套
│   ├── summary.json / summary.md     # 摘要层 / 人读报告
│   ├── base/<iid>/round-N/           # base 轮证据目录（N = 1..repeat；plugin/ 结构相同）
│   └── plugin/<iid>/round-N/
│       ├── result.json               # 轮终态（state/reason/attempts/usage/eval）
│       ├── patch.diff                # agent 生成的补丁
│       ├── usage.json / token-compressor-summary.json
│       ├── token-compressor-plugin.log[.1]  # 组件运行日志切分归档
│       ├── agent.jsonl / stderr.txt / run.log / attempts/attempt-N/
│       ├── preds.jsonl / eval.log / eval_result.json
│       └── logs/evaluation/...       # swebench 原生产物（判 resolved 依据）
└── logs/                             # 审计日志（taskset.log 等）
```

## 退出码总表

全局语义（checkout / task 系列 / history 等）：

| 码 | 含义 |
|----|------|
| 0 | 成功（含纯 WARN、交互取消） |
| 1 | 存在 FAIL 项或一般失败 |
| 2 | 参数错误 |
| 5 | 疑似外网不可达（仅 task add） |

本地覆盖语义：`run` 3 = run_id 目录冲突、4 = 激活失败、130 = 用户中断；`analyze` 5 = run 无效拒出结论。

## 关键概念

- **Agent框架数据 / 组件数据**：两数都表达 token 差值，但量纲不同，不可直接比较。Agent框架数据 = agent 框架自报的真实 BPE token 差值；组件数据 = 组件面板自报口径折算的启发式 token，全文节省率并入其表。
- **门槛（gate）**：结论的三项否决，任一命中即「未通过」——能力不退化（plugin resolved < base resolved）、run 有效（valid≠true）、指纹完整。样本量只呈现数字不构成否决；节省率不设硬阈值，工具只呈现数字与口径。
- **轮状态机**：`resolved` / `unresolved` / `no_patch` / `timeout` / `env_error` / `metrics_partial`（计数读失败，state 保留但指标缺）。
- **多轮实验（repeat）**：`--repeat N` 每任务串行重复 N 轮（每轮 base/plugin 各一次）；N>1 报告转成功率/每次执行均值口径，门槛能力对比按全轮 resolved 合计。
- **指纹**：run 启动时采集的环境身份（镜像 digest、模型、agent 与插件版本、插件配置实际生效值）；跨 run 指纹不一致时差值仅供参考。
- **术语与显示口径**：一律用「轮」不用「臂/arm」，`base` / `plugin` 在报告中显示为「base轮」/「插件轮」；所有比例在报告与终端一律百分数保留两位小数；表格用 `+ - |` 字符按显示宽度绘制（中日韩全角算 2 列）。

## 来源与许可证

本仓库以 [MIT License](LICENSE) 发布，sweval 代码为麒麟软件自研。评测执行依赖第三方开源项目 swebench：

- `https://github.com/SWE-bench/SWE-bench`

