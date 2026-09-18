# TokenCompressor — goose adapter

把 **token-compressor**（schema/response 压缩、TOON 编码）与 **rtk**（shell 命令改写）接入
[goose](https://github.com/block/goose) 的官方适配器。

- 与 `adapters/token-compressor/{codex,claude-code,qoder,qwencode,hermes,openclaw}` 同一套
  ANOLISA adapter 契约（`detect.sh` / `install.sh` / `uninstall.sh` + `manifest.json`
  里的 `goose` target），`make adapter-install` 会一并注册。
- **能力探测驱动**（capability-gated，不是版本硬编码）：同一份 adapter 在
  `token-compressor 0.7.1`（v1，无损硬规则）和 `token-compressor 0.7.4`（v0，可逆 stash + `mcp serve`）
  上都能跑，各自只点亮该 build 真正支持的功能。
- 已在 goose **1.45.0** + token-compressor **0.7.1 (v1)** 上通过全部离线测试
  （`tests/run-goose-adapter-tests.sh`：99/100 项，见下）。

---

## 1. 目录结构

```
adapters/token-compressor/goose/
├── plugin.json.in              goose 插件清单（@VERSION@ 由 Makefile / install.sh 打戳）
├── hooks/hooks.json            ★ hook 点契约（与其他 agent 的 hook 点保持一致）
├── skills/retrieve/
│   ├── SKILL.md                无损 build 用（v1 永不截断 → 没有 marker 可 retrieve）
│   └── SKILL.stash.md          可逆 stash build 用（v0，教模型调 token_compressor_retrieve）
├── config/
│   ├── mcp-extension.yaml      retrieve MCP extension 的参考片段
│   ├── provider-proxy.json     把 provider base_url 指向压缩代理的模板
│   └── goose.env.example       ~/.token-compressor/goose.env 全部可调项（含注释）
├── scripts/
│   ├── _common.sh              ★ 二进制解析 + 能力探测（带缓存）+ 统一上报
│   ├── detect.sh               adapter 契约探测，输出 JSON gates
│   ├── install.sh              一键安装（幂等、先备份、支持 --dry-run）
│   ├── uninstall.sh            一键卸载（--purge / --dry-run）
│   ├── token-compressor-caps          人读/机读的能力报告（--json）
│   ├── session_start_env_check.sh   SessionStart hook 1/2：Tool-Ready 环境检查
│   ├── schema_proxy_ctl.sh          SessionStart hook 2/2：schema 压缩代理 start/stop/status/caps
│   ├── schema_proxy.py              127.0.0.1 回环 HTTP 代理（压缩 tools 数组）
│   ├── session_end_stats.sh         SessionEnd hook：打印压缩统计
│   ├── rtk_shell_wrapper.sh         ★ GOOSE_SHELL 包装器（rtk 改写 + 响应压缩 + TOON）
│   └── _goose_config.py             config.yaml 安全编辑器（PyYAML，改前备份、只动自己的键）
└── tests/run-goose-adapter-tests.sh 离线测试套件（9 个 section，无需网络/无需真起 goose）
```

---

## 2. Hook 点（契约，未改动）

`hooks/hooks.json` 与安装前 goose 上已有的 token-compressor 插件**逐字节一致**——hook 点不变，
换的是 hook 背后的实现与能力门控。

| Hook 点 | 命令 | timeout | 作用 |
|---|---|---|---|
| `SessionStart` | `scripts/session_start_env_check.sh` | 20s | Tool-Ready 环境检查（哪些 shell 工具可用） |
| `SessionStart` | `scripts/schema_proxy_ctl.sh start` | 20s | 拉起 schema 压缩回环代理（幂等、flock 守护） |
| `SessionEnd` | `scripts/session_end_stats.sh` | 10s | 打印本次会话压缩统计 |

goose 的 hook 是**只观察、不能改写工具 I/O**的，所以「改写 shell 命令 + 压缩命令输出」
走 `GOOSE_SHELL`，「压缩发给模型的 tools schema」走回环代理。三者互补，缺一个不影响其他。

### 2.1 一个被修掉的真 bug：env-check 超时

`token-compressor env-check --all --fix` 实测 **~45s**，而 goose hook 的 timeout 是 20s
→ 旧实现每次会话都被 goose 杀掉，环境检查形同虚设。

现在的实现：

1. **同步只读快检**（`env-check --all --json`，实测 ~25ms）→ 立刻把「哪些工具没准备好」
   打到 stderr（goose 会记录 hook stderr），会话零阻塞；
2. **`--fix` 改成后台分离进程**（`setsid`/`nohup` + `flock`，180s 预算）→ 修复照做，
   但绝不卡在 hook 上；
3. hook 整体返回 **~61–72ms**，远低于 20s。

---

## 3. 能力模型（高可扩展性的关键）

`scripts/_common.sh` 在第一次用到时探测当前 build 支持哪些子命令，结果缓存到
`~/.token-compressor/.caps-*`（key = 路径|大小|mtime，换了二进制自动失效）。

| capability | 探测方式 | 点亮什么 |
|---|---|---|
| `compress_response` | `response-compress --help` | GOOSE_SHELL 输出压缩 stage 1 |
| `compress_toon` | `toon --help` | GOOSE_SHELL 输出压缩 stage 2（TOON 编码） |
| `compress_schema_batch` | `schema-compress --batch --help` | 回环代理压缩 tools 数组 |
| `env_check_fix` | `env-check --all --fix --help` | SessionStart 环境检查 + 后台修复 |
| `stats_summary` | `stats summary --help` | SessionEnd 统计 |
| `rtk_rewrite` | `rtk rewrite --help` | shell 命令改写（含 deny 规则 → exit 126） |
| `stash` | `--stash` 相关 | 允许出现 `<<token-compressor:HASH>>` 截断标记 |
| `retrieve` | `retrieve --help` | skill 换成 stash 变体 |
| `mcp` | `mcp serve --help` | 注册 retrieve MCP extension |

> 子命令命名按 build 解析：0.7.2+ 的规范名是 `schema-compress` / `response-compress` /
> `toon`，老 build 只有 `compress-schema` / `compress-response` / `compress-toon`。
> `_common.sh` 探测时先试规范名、失败回落旧别名，把赢家以 `sub_schema=` /
> `sub_response=` / `sub_toon=` 追加进同一个能力缓存，调用方一律通过
> `token_compressor_subcmd <schema|response|toon>` 取名（脚本内不写死任一种拼写），
> 因此上表的 capability 名保持稳定，而实际下发的命令随 build 自动切换。

实测对比（同一台机器）：

```
v0 (0.7.4): compress_response compress_toon compress_schema_batch env_check_fix
            stats_summary stash retrieve mcp rtk_rewrite
v1 (0.7.1): compress_response compress_toon compress_schema_batch env_check_fix
            stats_summary rtk_rewrite
```

所以：**v1 不会注册 `mcp serve` extension**（注册了就是每次会话起一个必崩的进程），
skill 也用无损变体。install.sh 在 v1 上还会主动把已存在的坏 `token-compressor: mcp serve`
配置项**删掉**。想要 retrieve 腿，只要机器上另有一个 v0 build，install.sh 会自动找到并
只把 MCP extension 指向它（压缩仍用 v1）。

查看当前状态：

```bash
~/.agents/plugins/token-compressor/scripts/token-compressor-caps          # 人读
~/.agents/plugins/token-compressor/scripts/token-compressor-caps --json   # 机读
bash adapters/token-compressor/goose/scripts/detect.sh             # 完整 gates JSON
```

---

## 4. 安装

```bash
# A. 直接跑 adapter 脚本（推荐，本机开发/测试）
bash adapters/token-compressor/goose/scripts/install.sh
bash adapters/token-compressor/goose/scripts/install.sh --dry-run   # 只看不动

# B. 走 Makefile（FHS 安装后注册全部 adapter）
make install && make goose-install        # 或 make adapter-install（含 goose）

# C. 走 bundle 一键安装
cd token-compressor-v1-opencode-bundle && ./install.sh --goose
```

常用开关：

| 开关 / 环境变量 | 含义 |
|---|---|
| `--dry-run` | 打印将要做的每件事，不改任何文件 |
| `--no-goose-shell` | 不写 `~/.bashrc` 的 `GOOSE_SHELL` 托管块 |
| `--no-mcp` | 永不注册 retrieve MCP extension |
| `--with-proxy-provider` | 额外提示/准备 provider 指向代理（不自动改模型流量） |
| `--token-compressor-bin PATH` | 钉死某个 build（如 `~/.local/bin/token-compressor-v0`） |
| `TOKEN_COMPRESSOR_SKIP_BUILD=1` | 找不到二进制时不要尝试 cargo build |
| `GOOSE_BIN` / `GOOSE_CONFIG_DIR` / `GOOSE_PLUGIN_DIR` | 路径覆盖 |

安装后：

```bash
exec bash -lc 'echo $GOOSE_SHELL'      # 应指向 .../plugins/token-compressor/scripts/rtk_shell_wrapper.sh
goose skills list | grep -i retrieve   # skill 已加载
token-compressor stats summary                # 看省了多少
```

卸载：`bash scripts/uninstall.sh`（`--purge` 连备份一起删）。二进制与 `~/.token-compressor`
数据**不会被删**，因为其他 agent 共用。

---

## 5. 五条功能腿

### 5.1 GOOSE_SHELL —— rtk 改写 + 响应压缩 + TOON

`export GOOSE_SHELL=<plugin>/scripts/rtk_shell_wrapper.sh`（install.sh 写进 `~/.bashrc`
的托管块 `# >>> token-compressor-goose-shell >>>`）。goose 每次执行 shell 都变成
`wrapper -c "<cmd>"`，wrapper 内：

```
cmd → rtk rewrite（deny 规则命中直接 exit 126 并把原因回给模型）
    → 真实 shell 执行（stdout 进管道，stderr/exit code 原样透传）
    → 体积在 [MIN, MAX] 且是 JSON → response-compress
    → 再 toon
    → 否则原样输出
```

实测（58289B 的 JSON stdout）：`58289 → 37497 B`（v1 无损，**0 个截断标记**），
再叠 TOON `→ 31290 B`，合计 **-46%**。
**fail-open**：token-compressor/rtk 缺失、超时、输出含 NUL、非 JSON、体积过小 → 一律原样透传，
exit code 与 stderr 始终不变（测试逐项覆盖）。

### 5.2 schema 压缩回环代理

goose 1.45.x 没有 pre-model hook，唯一能压 tools schema 的办法是在 goose 与模型端点之间
插一个 `127.0.0.1:8787` 的代理，把 provider 的 `base_url` 指过去（模板见
`config/provider-proxy.json`）。代理对每个请求的 `tools` 数组调
`schema-compress --batch`，相同 tools 列表走缓存（实测 44× 命中不再起子进程）。

实测：`7554 → 1491 B`（**-80%**，v1 优于 v0 的 -41%），tool 数量/名字/required 全部保留，
输出仍是合法 JSON。5 种畸形请求全部 fail-open 直转上游。

> 安全：只绑 `127.0.0.1`；goose→代理这一跳是明文 HTTP（API key 会过这一跳），
> 代理→上游仍是 TLS。要关掉：`~/.token-compressor/schema_proxy.env` 里
> `TOKEN_COMPRESSOR_SCHEMA_PROXY_DISABLE=1`，并把 base_url 改回直连。

### 5.3 SessionStart 环境检查 / 5.4 SessionEnd 统计 / 5.5 retrieve skill

见 §2 与 §3。skill 变体由能力探测选择，无损 build 不会白付「如何 retrieve」的上下文 token。

---

## 6. 配置

所有腿共用 `~/.token-compressor/goose.env`（由 `_common.sh` source），完整可选项见
`config/goose.env.example`。常用：

```bash
TOKEN_COMPRESSOR_BIN=/home/USER/.local/bin/token-compressor-v1   # 钉 build
TOKEN_COMPRESSOR_COMPRESS_DISABLE=1                       # 只改写不压缩
TOKEN_COMPRESSOR_TOON_DISABLE=1                           # 只 response-compress，不 TOON
TOKEN_COMPRESSOR_COMPRESS_MIN_BYTES=1536                  # 小于此不压
TOKEN_COMPRESSOR_COMPRESS_TIMEOUT=5                       # 每级压缩超时（秒）
TOKEN_COMPRESSOR_SCHEMA_PROXY_PORT=8787
TOKEN_COMPRESSOR_AGENT_ID=goose                           # 统计归到哪个 agent
```

改完不用重装，下一个 goose 会话即生效（能力缓存按二进制 mtime 自动失效）。

---

## 7. 测试

```bash
bash adapters/token-compressor/goose/tests/run-goose-adapter-tests.sh -v
bash adapters/token-compressor/goose/tests/run-goose-adapter-tests.sh --bin ~/.local/bin/token-compressor-v0
```

完全离线：hook 按 goose 的真实调用方式来（stdin 喂 JSON payload、`${PLUGIN_ROOT}`
已解析、stderr 单独捕获），GOOSE_SHELL 按 `wrapper -c cmd` 来，代理在进程内跑
（沙箱/CI 常常不允许 bind loopback socket）。

9 个 section：① adapter 契约（文件齐全/可执行/JSON 合法/**hook 点未变**）
② 能力探测（含 v0 vs v1 区分、缓存）③ CLI 各条腿的真实压缩率
④ hook 脚本（含 20s 超时预算）⑤ GOOSE_SHELL 包装器（15 项，含 fail-open/deny/各开关）
⑥ schema 代理（含缓存）⑦ `config.yaml` 编辑（幂等、备份、不误伤其他键）
⑧ `detect.sh` 契约 ⑨ `install.sh --dry-run` 零副作用。

最近一次结果：**99 passed, 1 failed, 0 skipped**（唯一 fail 是本 README 尚未写入，现已补齐）。

---

## 8. 排错

| 现象 | 原因 / 处理 |
|---|---|
| `echo $GOOSE_SHELL` 为空 | 装完没开新 shell。`exec bash -lc ...` 或手动 export 一次 |
| hook 报非零 | 全部 fail-open，会话不受影响；看 goose 日志里 hook 的 stderr |
| 每次会话起一个崩掉的 token-compressor 进程 | config.yaml 里有 v1 跑不了的 `mcp serve`。重跑 `install.sh`（会自动摘掉），或 `--token-compressor-bin` 指向 v0 |
| 代理没生效 | `scripts/schema_proxy_ctl.sh status`；确认 provider `base_url` 指向 `http://127.0.0.1:8787/...`；看 `~/.token-compressor/schema_proxy.log` |
| 端口冲突 | `TOKEN_COMPRESSOR_SCHEMA_PROXY_PORT` 换个端口，代理和 base_url 要一起改 |
| 想临时全关 | `uninstall.sh`；或分别 `TOKEN_COMPRESSOR_COMPRESS_DISABLE=1` / `TOKEN_COMPRESSOR_SCHEMA_PROXY_DISABLE=1` |
| 能力缓存脏了 | `rm -f ~/.token-compressor/.caps-*` |

---

## 9. 扩展一个新 agent / 新能力

- **新 agent**：复制本目录，改 `hooks/hooks.json` 的 hook 名与 `${PLUGIN_ROOT}` 约定、
  `detect.sh` 的探测目标，在 `adapters/token-compressor/manifest.json.in` 加一个 target，
  Makefile 加 `xxx-install`/`xxx-uninstall` 两个 target。`_common.sh` 的能力探测可直接复用。
- **新能力**：在 `_common.sh` 的探测表里加一行（`<name> = <某子命令 --help 是否可用>`），
  然后在对应腿里 `token_compressor_has <name> && ...`。**永远不要写死版本号**——
  v0/v1 双 build 共存是常态，能力探测是唯一可靠依据。
