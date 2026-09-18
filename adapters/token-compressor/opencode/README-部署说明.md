# TokenCompressor v1 + Opencode 插件 — 部署说明（源码构建版）

本目录是 opencode 适配器的部署载荷。**仓库不含预编译二进制**：
`bin/` 与 `checksums.sha256` 均由本机源码构建生成（git 忽略），
完整流程 = **构建 → 打包进 bin/ → ./install.sh**。

## 目标机要求

- Linux x86_64，glibc ≥ 2.34（2021 年后的主流发行版均可）
- Rust 工具链 ≥ 1.85（workspace 使用 edition 2024）；rusqlite 为 bundled 编译，需 gcc/cc
- `git`、`patch`（给 rtk 打补丁用）、`python3`（install.sh 合并配置用）
- 已安装 opencode（1.18.x 验证过）
- **首次构建需联网**：clone rtk v0.43.0 + 拉取 cargo 依赖
  （`just` 可选：没有就用下面「方式 B」的等价手工命令）

## 第一步：构建（在仓库根目录，二选一）

### 方式 A：有 just

```bash
just build-all          # = setup-rtk + 编译 CLI + 编译 rtk + 安装 toon
just package-opencode   # = 产物拷入本目录 bin/ + 生成 checksums.sha256
```

### 方式 B：无 just（手工等价命令，逐条可复刻）

```bash
cd <仓库根目录>          # 即本目录的 ../../../..

# 1) 拉取 rtk v0.43.0 源码并打补丁（幂等：目录已存在则跳过 clone）
[ -f third_party/rtk/Cargo.toml ] || git clone --depth 1 --branch v0.43.0 \
    https://github.com/rtk-ai/rtk.git third_party/rtk
patch --forward -p1 --no-backup-if-mismatch \
    -d third_party/rtk < third_party/patches/rtk-token-compressor-stats.patch
patch --forward -p1 --no-backup-if-mismatch \
    -d third_party/rtk < third_party/patches/rtk-pytest-error-report.patch

# 2) 编译 token-compressor CLI（workspace：cli/schema/stats 三个 crate）
cargo build --release
#    产物: target/release/token-compressor

# 3) 编译 rtk（独立 workspace，产物在它自己的 target/ 下）
cargo build --release --manifest-path third_party/rtk/Cargo.toml
#    产物: third_party/rtk/target/release/rtk

# 4)（可选）安装 toon 独立二进制
cargo install toon-format --version 0.5.0 --locked

# 5) 打包进本目录 bin/（注意 CLI 产物要改名为 token-compressor-v1）
cd adapters/token-compressor/opencode
mkdir -p bin
cp ../../../target/release/token-compressor          bin/token-compressor-v1
cp ../../../third_party/rtk/target/release/rtk       bin/rtk
chmod 755 bin/token-compressor-v1 bin/rtk

# 6) 生成 checksums.sha256（uninstall.sh 用它做文件归属校验）
sha256sum bin/token-compressor-v1 bin/rtk \
    plugin/token-compressor-v1.plugin.ts plugin/tool_categories.json \
    plugin/schema_demo.plugin.ts > checksums.sha256

# 7) 自检
bin/token-compressor-v1 --version   # 期望: token-compressor 0.7.1
bin/rtk --version                   # 期望: rtk 0.43.0
```

> 补丁只需打一次：`patch --forward` 重复执行会报 "Reversed (or previously applied)"，
> 属正常，可忽略；或先 `rm -rf third_party/rtk` 再从第 1) 步重来。

## 包内容

| 路径 | 说明 |
|---|---|
| `bin/token-compressor-v1` | token-compressor CLI（第一步构建生成，git 忽略） |
| `bin/rtk` | rtk 0.43.0，shell 命令改写所用（第一步构建生成，git 忽略） |
| `plugin/token-compressor-v1.plugin.ts` | opencode v1 文件插件（日志只写文件，不打终端） |
| `plugin/tool_categories.json` | 插件必需的工具分类表，**必须与 plugin.ts 同目录**（插件按 `import.meta.dirname` 查找） |
| `plugin/schema_demo.plugin.ts` | 可选：超大 schema 演示工具，用于验证 schema 压缩（默认**不**安装） |
| `plugin/node_modules/zod` | 固化的 zod 4.1.8（MIT），保证插件 `import { z } from "zod"` 离线可解析，勿删 |
| `config/opencode-plugin-snippet.jsonc` | opencode.jsonc 的 plugin 配置片段（install.sh 会自动合并，`$HOME` 自动展开） |
| `install.sh` / `uninstall.sh` | 一键安装 / 卸载脚本 |
| `checksums.sha256` | 第一步生成（git 忽略），卸载时校验文件归属 |
| `docs/CHANGELOG.md` | 组件变更历史 |

## 第二步：安装

```bash
./install.sh                # 默认不装 schema_demo 演示插件
./install.sh --with-demo    # 需要验证 schema 压缩时加装演示工具
```

`bin/` 缺失时脚本会直接报错并提示回到第一步构建。

脚本动作（可重复执行、先备份再改配置）：
1. `bin/*` → `~/.local/bin/`（token-compressor-v1、rtk）
2. `plugin/*` → `~/.local/share/token-compressor/opencode-plugin/`，并创建日志目录
   `~/.local/share/token-compressor/log/`
3. 把插件条目合并进 `~/.config/opencode/opencode.jsonc` 的 `plugin` 数组
   （旧版 `opencode.json` 会自动迁移为 jsonc；同时写入
   `permission: {"bash": {"rtk*": "allow"}}` 免去 rtk 命令的确认弹窗）：

```jsonc
["~/.local/share/token-compressor/opencode-plugin/token-compressor-v1.plugin.ts",
 { "toon_compression": true,
   "verbose": false,
   "path": "~/.local/bin/token-compressor-v1",
   "rtk_path": "~/.local/bin/rtk" }]
```

（plugin.ts 内二进制解析顺序：options.path/rtk_path → PATH → `~/.local/bin` → `/usr/bin`，
故上述显式 path 最稳妥。）

## 启用与验证

插件默认**不加载**（完全静默），需要环境变量总开关：

```bash
TOKEN_COMPRESSOR_ENABLED=1 opencode run "say hello"

# 插件日志只写文件，不进终端、也不进 opencode.log：
grep 'token-compressor:plugin' ~/.local/share/token-compressor/log/opencode-plugin.log | tail
# 期望: INFO "token-compressor-v1已正常加载 (server() started)"
#       step 0: token-compressor -> ~/.local/bin/token-compressor-v1 ; rtk -> ...

# 详细 DEBUG 日志（仍只写文件）：
TOKEN_COMPRESSOR_ENABLED=1 TOKEN_COMPRESSOR_VERBOSE=1 opencode run "..."
# 临时镜像到终端 stderr（仅排障用）：
TOKEN_COMPRESSOR_ENABLED=1 TOKEN_COMPRESSOR_DEBUG_STDERR=1 opencode run "..."

# 压缩统计
~/.local/bin/token-compressor-v1 stats summary
```

四功能验证：在会话里让模型跑 shell 命令（如 `ls -al /etc`、读大文件等），
对照日志逐项确认 ① RTK 命令改写 ② 响应压缩 ③ TOON 压缩 ④ schema 压缩
（第④项需 `--with-demo` 安装的演示工具）。

## 卸载

```bash
./uninstall.sh              # 交互式；--force 跳过 sha256/归属校验
```

卸载会还原配置备份、删除 `~/.local/bin` 下**校验归属通过**的二进制与插件目录；
插件自身日志目录保留（便于回看），不需要可手动删除。
