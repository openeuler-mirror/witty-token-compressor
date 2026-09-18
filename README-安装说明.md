# token-compressor（社区版：goose + opencode 双适配器，源码构建）

本仓库只保留 **goose / opencode 两个 SDK 的插件 + 可编译的 Rust 源码**（MIT 许可），
不包含其它 SDK（claude-code / codex / openclaw / qoder / qwencode / hermes）。

> **与内网交付包的区别：本仓库不随包分发预编译二进制。**
> 所有二进制（token-compressor CLI、rtk）都需要你从源码构建，
> 再由 `just package-opencode` 放入 opencode 适配器的 `bin/` 后执行安装脚本。

## 目录说明

```
token-compressor/
├── Cargo.toml / Cargo.lock / justfile      # Rust workspace + 构建编排
├── LICENSE                                 # MIT
├── crates/                                 # 源码：cli / schema / stats 三个 crate
├── third_party/patches/                    # rtk 的两个补丁（rtk 源码由 just setup-rtk 联网拉取）
└── adapters/token-compressor/
    ├── manifest.json / manifest.json.in
    ├── goose/                              # goose 插件（脚本 + hooks + skills + 配置模板）
    │   ├── scripts/install.sh uninstall.sh detect.sh schema_proxy.py ...
    │   ├── hooks/hooks.json
    │   ├── plugin.json.in
    │   ├── skills/retrieve/{SKILL.md,SKILL.stash.md}
    │   ├── config/{goose.env.example,mcp-extension.yaml,provider-proxy.json}
    │   └── tests/                              # run-goose-adapter-tests.sh（离线自检）+ mock_llm.py（无密钥 E2E mock，见 3.8）
    └── opencode/                           # opencode 插件（源码构建后安装）
        ├── install.sh uninstall.sh
        ├── bin/                            # ← 构建产物落位处（git 忽略，由 just package-opencode 生成）
        ├── plugin/{token-compressor-v1.plugin.ts, schema_demo.plugin.ts,
        │           tool_categories.json, node_modules/zod}   # zod 4.1.8 已固化，勿删
        ├── config/opencode-plugin-snippet.jsonc
        ├── docs/CHANGELOG.md
        └── checksums.sha256                # ← 由 just package-opencode 生成（git 忽略）
```

> 目录层级不能改动：goose 的 `scripts/install.sh` 通过 `../../../..` 反查源码根目录，
> 必须保持 `adapters/token-compressor/goose/scripts/` 相对 `Cargo.toml` 的 4 层关系。

## 〇、构建前置条件

- Linux x86_64（glibc ≥ 2.34），macOS 理论可用但未测试
- Rust 工具链（workspace 使用 edition 2024，需 rustc ≥ 1.85）
- `just`、`git`、`patch`、`python3`（install.sh 合并 opencode 配置用）
- **首次构建需联网**：`just setup-rtk` 会从 GitHub clone [rtk v0.43.0](https://github.com/rtk-ai/rtk)
  并套用 `third_party/patches/` 下的两个补丁；cargo 依赖也需在线拉取。
  离线环境可自行将 rtk v0.43.0 源码放到 `third_party/rtk/` 后手动 `patch` 打补丁。

## 一、构建并打包

```bash
just build-all          # 编译 token-compressor CLI + rtk + toon
just package-opencode   # 把 target/release 产物改名拷入 opencode 适配器 bin/，并生成 checksums.sha256
just verify             # （可选）自检三个二进制
```

`package-opencode` 的落位规则：
`target/release/token-compressor` → `opencode/bin/token-compressor-v1`，
`third_party/rtk/target/release/rtk` → `opencode/bin/rtk`。

> 机器上没有 `just`？可改用逐条等价的手工命令（clone+patch rtk → cargo build →
> 拷贝改名进 bin/ → 生成 checksums），见
> `adapters/token-compressor/opencode/README-部署说明.md` 的「方式 B」。

## 二、安装 opencode 插件

```bash
cd adapters/token-compressor/opencode
./install.sh                # 默认不装 schema_demo 演示工具
# ./install.sh --with-demo  # 需要验证 schema 压缩时再装演示工具
./uninstall.sh              # 卸载（按 checksums.sha256 校验归属后才删文件）
```

安装内容：`~/.local/bin/{token-compressor-v1,rtk}`、
`~/.local/share/token-compressor/opencode-plugin/`（含 node_modules/zod）、
日志目录 `~/.local/share/token-compressor/log/`，
并把插件条目合并进 `~/.config/opencode/opencode.jsonc`（旧 `opencode.json` 自动迁移，原文件先备份）。

插件默认**静默且不自启**：需要 `TOKEN_COMPRESSOR_ENABLED=1` 才加载；
所有诊断日志只写 `~/.local/share/token-compressor/log/opencode-plugin.log`，不打终端。

验证：
```bash
TOKEN_COMPRESSOR_ENABLED=1 opencode run "say hello"
grep 'token-compressor:plugin' ~/.local/share/token-compressor/log/opencode-plugin.log | tail
~/.local/bin/token-compressor-v1 stats summary
```

## 三、安装 goose 插件

> 本节按实测顺序拆成 3.1–3.9。**`./install.sh` 一条命令只完成"部署载荷 + 注册 hook + 写 GOOSE_SHELL"，
> 不会构建 rtk、也不会把 provider 指向 schema 代理**，这两件事必须手工做（见 3.2 / 3.5），
> 否则 `rewrite-command`（rtk 改写）和 `compress-schema`（schema 压缩）两条腿是静默关闭的。

### 3.1 前置检查

```bash
goose --version        # 实测 1.45.0；低于 1.45 的 hook/plugin 契约不保证
cargo --version        # ≥ 1.85（workspace 用 edition 2024）
python3 --version      # 必需：schema 代理是 python3 写的，缺了这条腿直接不起
for c in jq patch just git sqlite3; do printf '%-8s %s\n' "$c" "$(command -v $c || echo MISSING)"; done
```

可选工具缺失的影响（实测结论，缺了不必卡住）：

| 缺失 | 影响 | 替代 |
| --- | --- | --- |
| `jq` | install.sh 打 WARNING，SessionStart env-check 报告降级为原始 JSON | 可忽略，或看 `~/.token-compressor/env_fix.log` |
| `patch` | `just setup-rtk` 打不上 rtk 补丁 | 用 `git apply`（见 3.2） |
| `just` | 无编排入口 | 直接敲 `cargo build` / `git clone`（3.2 全给了手工命令） |
| `sqlite3` | 无法直接查 stats.db | 用 `python3 -c "import sqlite3..."`（3.7 给了现成命令） |
| `git` | 无法 clone rtk | 手工下载 rtk v0.43.0 源码放进 `third_party/rtk/` |

装前（或装后）可先跑一遍**纯离线**的适配器自检套件，不需要模型密钥、不改动你的真实配置：

```bash
bash adapters/token-compressor/goose/tests/run-goose-adapter-tests.sh 2>&1 | tail -8
# 实测结果：120 passed / 0 failed
```

### 3.2 构建二进制（install.sh 不管 rtk，必须自己来）

```bash
cd <仓库根>

# (1) token-compressor CLI
cargo build --release -p token-compressor-cli      # 已拉过依赖可加 --offline
install -m755 target/release/token-compressor ~/.local/bin/token-compressor
~/.local/bin/token-compressor --version            # 实测 v0.7.1

# (2) rtk —— 决定 rewrite-command 这条腿有没有
just setup-rtk                                     # 有 just + patch + 联网：一步到位
# 无 just / 无 patch 的手工等价流程：
git clone --depth 1 --branch v0.43.0 https://github.com/rtk-ai/rtk.git third_party/rtk
cd third_party/rtk
patch --forward -p1 --no-backup-if-mismatch < ../patches/rtk-token-compressor-stats.patch
patch --forward -p1 --no-backup-if-mismatch < ../patches/rtk-pytest-error-report.patch
#   ↑ 没有 patch 命令就用： git apply ../patches/rtk-token-compressor-stats.patch
#                          git apply ../patches/rtk-pytest-error-report.patch
cd ../..
cargo build --release --manifest-path third_party/rtk/Cargo.toml
install -m755 third_party/rtk/target/release/rtk ~/.local/bin/rtk
rtk --version                                      # 实测 0.43.0
```

> **`rtk-token-compressor-stats.patch` 必须打上**：stats.db 里的 `rewrite-command` 行是由打了这个补丁的
> rtk 写入的。装了原版 rtk 也会有改写（记录在 `~/.token-compressor/goose_shell_rewrite.log`），
> 但 stats.db 里查不到 `rewrite-command`，容易被误判成"没触发"。
> `toon` 只在需要 TOON 阶段时构建：`just build-toon`（= `cargo install toon-format --version 0.5.0 --locked`）。

### 3.3 执行安装

```bash
cd adapters/token-compressor/goose/scripts
./install.sh --dry-run      # 先看会改哪些文件，不落盘
./install.sh                # 正式安装
```

**关键：goose 1.45 只认 `XDG_CONFIG_HOME`（实测二进制里没有 `GOOSE_CONFIG_DIR`），
而适配器脚本只认 `GOOSE_CONFIG_DIR`（默认回退 `~/.config/goose`）。**
如果你的 `XDG_CONFIG_HOME` 不是默认值，必须显式对齐，否则插件会装到 goose 根本不读的目录：

```bash
echo "XDG_CONFIG_HOME=${XDG_CONFIG_HOME:-<unset>}"
GOOSE_CONFIG_DIR="${XDG_CONFIG_HOME:-$HOME/.config}/goose" ./install.sh
```

安装成功的标志（逐条对）：

- `Phase 1: token-compressor binary` 打印 `binary: ...`、`capabilities: ...`，且 **没有** `WARNING: rtk not found`
  （出现该 WARNING 说明 3.2 的 rtk 没装好，改写腿是关的）
- `Phase 3: register in <config>/config.yaml` 无报错
- `Phase 6: verify` 打印 `payload verified` + 3 行 `hook ok: ...`
  （SessionStart env-check、SessionStart schema-proxy、SessionEnd stats）
- 末尾 `goose skills list` 段能看到 token-compressor 的 `retrieve` skill 条目

常用环境变量：`GOOSE_BIN` / `GOOSE_CONFIG_DIR` / `GOOSE_PLUGIN_DIR`（默认 `~/.agents/plugins/token-compressor`）/
`TOKEN_COMPRESSOR_INSTALL_PREFIX`（默认 `~/.local`）/ `TOKEN_COMPRESSOR_SOURCE_DIR` /
`TOKEN_COMPRESSOR_SKIP_BUILD=1` / `TOKEN_COMPRESSOR_SCHEMA_PROXY_PORT`（默认 8787）/ `--no-goose-shell`。

### 3.4 让 GOOSE_SHELL 生效（新开 shell）

install.sh 往 `~/.bashrc`（或对应 rc 文件）写了托管块，**当前已打开的 shell 不会自动生效**：

```bash
grep -n 'token-compressor-goose-shell' ~/.bashrc        # 托管块存在
echo "$GOOSE_SHELL"                    # 应打印 .../scripts/rtk_shell_wrapper.sh
```

在非登录/非交互 shell（CI、`sh -c`、别的 rc 文件）里跑 goose，需要手动导出：

```bash
export GOOSE_SHELL=~/.agents/plugins/token-compressor/scripts/rtk_shell_wrapper.sh
```

### 3.5 打开 schema 压缩腿（手工改 provider，install.sh 不会改）

```bash
# (1) 起代理并确认健康（SessionStart hook 也会自动拉起，这里先手动确认）
bash ~/.agents/plugins/token-compressor/scripts/schema_proxy_ctl.sh start </dev/null
curl -s http://127.0.0.1:8787/__token_compressor_health__; echo
bash ~/.agents/plugins/token-compressor/scripts/schema_proxy_ctl.sh status
```

上游地址在 `~/.token-compressor/schema_proxy.env` 的 `TOKEN_COMPRESSOR_SCHEMA_PROXY_UPSTREAM`；
改了要 `stop` 再 `start` 才生效。

```bash
# (2) 看当前用的是哪个 provider
grep -n 'active_provider' ~/.config/goose/config.yaml     # 或 $XDG_CONFIG_HOME/goose/config.yaml
ls ~/.config/goose/custom_providers/
```

```bash
# (3) 备份后把该 provider 的 base_url 指到本地代理（保留原上游 path）
P=~/.config/goose/custom_providers/<name>.json
cp -a "$P" "$P.bak.$(date +%Y%m%d-%H%M%S)"
python3 - "$P" <<'PY'
import json, sys
p = sys.argv[1]
d = json.load(open(p))
print("old base_url:", d.get("base_url"))
# 例：上游是 https://host/compatible-mode/v1 → 代理写成 http://127.0.0.1:8787/compatible-mode/v1
d["base_url"] = "http://127.0.0.1:8787/compatible-mode/v1"
json.dump(d, open(p, "w"), indent=2, ensure_ascii=False)
print("new base_url:", d["base_url"])
PY
```

新建 provider 可直接用模板：`cp adapters/token-compressor/goose/config/provider-proxy.json ~/.config/goose/custom_providers/token-compressor-proxy.json`，
再把 `models[].name`（模板里是 `REPLACE-ME`）、`api_key_env` 填成你的值。

**回滚**：恢复 `$P.bak.*`，或在 `~/.token-compressor/schema_proxy.env` 写
`TOKEN_COMPRESSOR_SCHEMA_PROXY_DISABLE=1` 后 `schema_proxy_ctl.sh stop`。

> **安全提示**：代理只 bind `127.0.0.1`；但 goose → 代理这一跳是**明文 HTTP**，
> API key 会在本机回环上明文过一次（代理 → 上游仍是 TLS）。多用户机器上请自行评估。

### 3.6 密钥自检（401/403 的高频坑）

`~/.config/goose/secrets.yaml` 是 YAML，**`KEY: value` 冒号后必须有空格**。
实测踩过：`CUSTOM_ALIYUN_1_API_KEY:sk-xxxx`（缺空格）会让 goose **整个 secrets.yaml 解析失败**，
所有 provider 的密钥一起读不到，报错看起来像"每个 key 都错了"。

```bash
python3 -c "import yaml,sys; d=yaml.safe_load(open('$HOME/.config/goose/secrets.yaml')); print('OK', list(d or {}))"
# 解析失败会抛 ScannerError；成功则打印 OK + key 名列表（只打印名字，不打印值）
grep -n '^[A-Za-z0-9_]*:[^ ]' ~/.config/goose/secrets.yaml   # 命中即"冒号后缺空格"
```

绕过 goose 直接验密钥，快速区分故障层级：

```bash
curl -s -o /dev/null -w '%{http_code}\n' \
  -H "Authorization: Bearer $YOUR_API_KEY" -H 'Content-Type: application/json' \
  -d '{"model":"<你的模型名>","messages":[{"role":"user","content":"ping"}]}' \
  https://<上游host>/compatible-mode/v1/chat/completions
# 200 = 密钥可用；401 = 密钥错/失效；403 = 密钥有效但无该资源权限（如未购买该端点）
```

### 3.7 验证真的触发了（四种独立取证）

```bash
# (0) 先记基线行数
python3 -c "import sqlite3,os;p=os.path.expanduser('~/.token-compressor/stats.db');print('baseline rows:',sqlite3.connect(p).execute('select count(*) from stats').fetchone()[0]) if os.path.exists(p) else print('no db yet')"

# (1) 跑一次真实会话（让它执行一个会产出大量 stdout 的命令）
goose run -t "用 shell 执行 ls -la /usr/bin，然后把结果原样贴出来"
```

```bash
# (2) 取证 A：stats.db 新增行（没有 sqlite3 也能查）
python3 - <<'PY'
import sqlite3, os
db = os.path.expanduser("~/.token-compressor/stats.db")
c = sqlite3.connect(db)
rows = c.execute("""select id, timestamp, operation, agent_id,
                           before_chars, after_chars, before_tokens, after_tokens
                    from stats order by id desc limit 12""").fetchall()
for r in rows:
    b, a = r[4], r[5]
    pct = (1 - a / b) * 100 if b else 0
    print(f"#{r[0]} {r[1]} {r[2]:<18} agent={r[3]:<7} chars {b}->{a} ({pct:+.1f}%) tokens {r[6]}->{r[7]}")
PY

# (3) 取证 B：改写日志 + 代理日志
tail -n 5 ~/.token-compressor/goose_shell_rewrite.log
tail -n 20 ~/.token-compressor/schema_proxy.log

# (4) 取证 C：goose 侧确实加载并执行了 hook
grep -rn 'Loaded plugin hooks\|Running plugin hook' \
  ~/.local/state/goose/logs/cli/$(date +%Y-%m-%d)/*.log | tail
# 期望：Loaded plugin hooks ... rule_count=3 [SessionStart, SessionEnd] + 3 次 Running plugin hook

# (5) 取证 D：汇总
~/.local/bin/token-compressor stats summary
```

链路 ↔ operation ↔ 触发条件对照（**判断"有没有触发"就看这张表**）：

| operation | 由谁写 | 触发条件 | 没出现说明 |
| --- | --- | --- | --- |
| `compress-schema` | schema 代理（8787） | provider 的 `base_url` 指向代理且有请求经过 | 3.5 没做，或 `SCHEMA_PROXY_DISABLE=1` |
| `compress-response` | GOOSE_SHELL 包装器 | 命令 stdout ≥ `COMPRESS_MIN_BYTES`(默认 1536) | 3.4 没生效，或输出太短 |
| `compress-toon` | GOOSE_SHELL 包装器 | response 压缩后仍适合转 TOON | `TOON_DISABLE=1` 或 toon 二进制缺失 |
| `rewrite-command` | **打了 stats 补丁的 rtk** | rtk 改写命令**且确实省了字节** | rtk 缺失/未打补丁；或命令没有可改写空间（如 `cat 大文件`）——此时改写仍会记进 `goose_shell_rewrite.log` |
| SessionEnd 统计 | `session_end_stats.sh` | 每次 `goose run` 结束 | hook 未注册（回看 3.3 Phase 6） |

> hook 的 stderr **不进 goose 的 INFO 日志**，所以"日志里没看到 hook 输出"≠"没跑"。
> 判断 hook 是否真跑了看副作用：8787 代理进程的启动时间、`~/.token-compressor/env_fix.log` 的 mtime、
> `schema_proxy_ctl.sh status`。

### 3.8 没有可用密钥时的离线复刻（本地 mock，实测通过）

用仓库自带的 `adapters/token-compressor/goose/tests/mock_llm.py`（OpenAI 兼容 mock：
第一轮返回一个 `shell` tool_call，第二轮返回 stop），可以在**无网络、无密钥**下跑完真实 `goose run` 全链路：

```bash
MOCK=/tmp/tc-mock; XDG=$MOCK/xdg; mkdir -p $XDG /tmp/tc-goose-e2e
cp -a ~/.config/goose $XDG/goose                       # 用副本，绝不动原配置
python3 -c "import json;json.dump({'data':[{'i':i,'text':'x'*40} for i in range(1200)]},open('/tmp/tc-goose-e2e/data.json','w'))"
ls -l /tmp/tc-goose-e2e/data.json                      # 造一个 ~68KB 的输入

# (1) 起 mock（9911）
MOCK_CMD="cat /tmp/tc-goose-e2e/data.json" nohup python3 \
  adapters/token-compressor/goose/tests/mock_llm.py 9911 >$MOCK/mock.log 2>&1 &
echo $! > $MOCK/mock.pid

# (2) 起第二个代理（8799）指向上游 mock —— 不要复用正式的 8787
TOKEN_COMPRESSOR_SCHEMA_PROXY_PORT=8799 \
TOKEN_COMPRESSOR_SCHEMA_PROXY_UPSTREAM=http://127.0.0.1:9911 \
TOKEN_COMPRESSOR_SCHEMA_PROXY_AGENT_ID=goose \
  nohup python3 ~/.agents/plugins/token-compressor/scripts/schema_proxy.py >$MOCK/proxy8799.log 2>&1 &
echo $! > $MOCK/proxy.pid          # 一定记 pid：用 pkill 会连正式代理一起杀掉
curl -s http://127.0.0.1:8799/__token_compressor_health__; echo

# (3) 在副本配置里加一个 mock provider 并切过去
cat > $XDG/goose/custom_providers/mock_local.json <<'JSON'
{
  "name": "mock_local",
  "engine": "openai",
  "display_name": "mock-local",
  "api_key_env": "MOCK_API_KEY",
  "base_url": "http://127.0.0.1:8799/compatible-mode/v1",
  "models": [{"name": "mock-model", "context_limit": 128000, "reasoning": false}],
  "supports_streaming": false,
  "requires_auth": true
}
JSON
python3 -c "import re,os;p=os.path.expandvars('$XDG/goose/config.yaml');s=open(p).read();open(p,'w').write(re.sub(r'(?m)^(\s*active_provider:\s*).*$',r'\1mock_local',s))"
grep -n active_provider $XDG/goose/config.yaml

# (4) 跑（注意：XDG_CONFIG_HOME 必须同时给 goose；副本里的 secrets.yaml 若有 3.6 的格式问题先修）
XDG_CONFIG_HOME=$XDG MOCK_API_KEY=mock-key \
GOOSE_SHELL=~/.agents/plugins/token-compressor/scripts/rtk_shell_wrapper.sh \
  goose run -t "run the command the model asks for"

# (5) 按 3.7 取证；然后清理（只杀自己记的 pid，并删掉副本里的密钥文件）
kill $(cat $MOCK/proxy.pid) $(cat $MOCK/mock.pid) 2>/dev/null
rm -f $XDG/goose/secrets.yaml; rm -rf /tmp/tc-goose-e2e
```

实测预期（同一台机器，供对照）：stats.db 一次 `goose run` 新增 5 行，
`compress-schema` 14173→5466 chars(-61.4%)、`compress-response` 68297→33241(-51.3%)、
`compress-toon` 33242→31077(-6.5%)、`rewrite-command` 63359→25700(-59.4%)×2，`agent_id` 均为 `goose`。

### 3.9 卸载 / 回滚

```bash
cd adapters/token-compressor/goose/scripts
./uninstall.sh            # 摘 hook + 删注册；插件载荷移到 ~/.token-compressor/goose-plugin-backups/
./uninstall.sh --purge    # 连备份一起清
```

卸载**不会**删 `~/.token-compressor/stats.db`，也**不会**删 `~/.local/bin/` 下的二进制（历史数据可留证）。
另外需要手工收尾两件事：

- 3.5 改过的 provider `base_url` 要自己改回上游直连（卸载脚本不动你的 provider 配置）；
- 实测 `uninstall.sh` → `install.sh` 往返后 `config.yaml` 与原文件逐字节一致，
  但 `~/.bashrc` 会多出一个空行（无害的小瑕疵，介意的话手工删）。

## 四、开发常用命令

```bash
just test               # 运行三个 crate 的测试（rtk 除外）
cargo test --workspace  # 等效
just clean              # 清理 release 构建产物
just clean-rtk          # 删除已 clone 的 rtk 源码（重新打补丁前用）
```

## 备注

- 已安装到 `~/.agents/plugins/token-compressor`（goose）与
  `~/.local/share/token-compressor/opencode-plugin`（opencode）的运行态**不依赖本仓库**，
  删除本仓库或 target/ 不影响已挂载的插件继续运行。
- `plugin/node_modules/zod` 是固化的 zod 4.1.8（MIT），保证插件
  `import { z } from "zod"` 离线可解析、版本钉死，请勿删除或忽略出 git。
- 许可：本仓库源码为 MIT（见 LICENSE）；rtk 为第三方项目，遵循其上游许可。
