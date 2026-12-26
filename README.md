# wxdump-muse

**只读微信 4.x（Linux）本地数据库 → 聊天记录 → 每日摘要 → Muse。**

不 hook 微信、不注入、不模拟点击、不用通知转发；在 Linux 上正常登录微信，只读取它写出的
SQLCipher 加密数据库文件：快照 → 用缓存的一次性 passphrase 派生各库 key → 只读查询 →
导出 JSONL / 明文 SQLite → 生成工作群摘要（@我 / 需拍板 / 待办 / 知悉 + 回复草稿）。

> 适合在 Muse 的 Linux 沙盒（或任意 Linux 桌面）里做个人微信工作群自动摘要。
> 只用于**你自己账号、自己设备**上的数据。

## 功能

- **一次性密钥捕获**：微信 4.1+ 不落盘密钥，只在登录时于进程内派生。`capture-key`
  用 GDB 在 WCDB 密钥派生函数上设一次断点，只读一次寄存器/内存后立即 detach；ELF
  静态分析自动定位函数偏移（无需每次更新手工逆向）。之后所有同步都不碰进程。
- **只读快照**：`rsync` 复制 `db_storage/`（含 `-wal`/`-shm`）到自己的 workspace，
  **不关闭、不挂起微信**。WAL 帧由 SQLite 自动回放（sqlcipher3 直接用派生 key 打开）。
- **解析微信 4.x 库**：`contact.db`（备注/昵称）、`Name2Id`、`Msg_<md5(username)>`、
  zstd 解压、`local_type` 解码（文本 / `[文件]` / `[链接]` / `[小程序]` …）、剥离群聊
  `wxid_xxx:\n` 前缀、自己消息标记为 `我`、私聊可选。
- **增量导出**：按 `create_time` 游标 + 确定性 `id` 去重，写入
  `~/workspace/wechat-inbox/<日期>.jsonl`。
- **摘要**：`wechat-summarize.py` 过滤寒暄，分类「需我回答 / 需拍板 / 待办·需跟进 / 知悉」，
  抽取截止线索并生成回复草稿；产出 `~/workspace/daily/<日期>.md` 和可发主对话的紧凑摘要。
- **Muse 集成**：hook 探针只对 `message_*.db*` 做 size/mtime 哈希（零 token 静默，变化才
  `wake`，带冷却）；没有 hook 权限时附带 5 分钟定时任务 prompt。
- **明文导出**：`decrypt` 用 `sqlcipher_export` 导出 WAL 一致的明文 SQLite；`dump` 导出任意
  范围聊天记录 JSONL。

## 快速开始

依赖：Linux x86-64、Python ≥ 3.10、`rsync`、`gdb`、已登录的微信 4.1+。

```bash
# 1) 安装到 $HOME（包+venv、run.sh、摘要脚本、hook 探针、配置模板）
bash scripts/install.sh

# 2) 一次性捕获 passphrase（等待期间在微信里退出登录再重新登录一次）
sudo -E ~/workspace/wechat-db/venv/bin/wxdump-muse capture-key

# 3) 同步 + 生成摘要
bash ~/workspace/wechat-relay/run.sh --force

# 4) 可选：导出聊天记录 / 明文库
~/workspace/wechat-db/venv/bin/wxdump-muse dump --all --out ~/workspace/wechat-db/export.jsonl
~/workspace/wechat-db/venv/bin/wxdump-muse decrypt --out ~/workspace/wechat-db/decrypted
```

Muse 上跑微信（含无显示器 Xvfb + 二维码截图）、hook / 定时任务注册、VM 重建恢复与排错：
见 [`docs/muse-deployment.md`](docs/muse-deployment.md)。

**风控与降低风险**（推荐“微信留在稳定主机、Muse 只离线读快照”的部署模式）：
见 [`docs/risk.md`](docs/risk.md)。

## CLI

| 命令 | 作用 |
|---|---|
| `wxdump-muse status [--json]` | 发现的账号/目录、微信进程、passphrase 状态、密钥校验、上次同步 |
| `wxdump-muse snapshot` | 只读快照 `db_storage` |
| `wxdump-muse peek` | 廉价变化检测（文件 size/mtime 哈希；hook 用） |
| `wxdump-muse capture-key [--timeout 180]` | 一次性 GDB 捕获 passphrase（需 root/`CAP_SYS_PTRACE`） |
| `wxdump-muse sync [--all\|--since-ts N\|--since-hours N] [--include-private] [--include-media] [--groups a,b]` | 快照 → 查询 → 增量追加 inbox JSONL + batch |
| `wxdump-muse decrypt [--out DIR] [--use-existing]` | 导出明文 SQLite（WAL 一致） |
| `wxdump-muse dump --out FILE [--all\|--since-hours N] [...]` | 导出聊天记录 JSONL |

退出码：`0` 成功 · `2` 用法/配置 · `3` 无有效 passphrase · `4` 找不到账号/快照失败 · `5` 捕获失败。

配置：`~/.config/wechat-db-reader/config.env`（0600），变量见
[`muse/config.example.env`](muse/config.example.env)；`WECHAT_DATA_ROOT` / `WXD_ACCOUNT` /
`WECHAT_BIN` 可覆盖自动发现。

## 导出记录

```json
{"id":"d2bf61c1cee62c5b","chat":"产品讨论群","chatType":"group","sender":"张三",
 "text":"@我 明天下午的评审你参加吗？","ts":1798286400000,
 "iso":"2026-12-26T20:00:00+08:00","mentionsMe":false,"mentionAll":false,
 "app":"wechat-db","appName":"微信","device":"linux","chatId":"123456@chatroom","serverId":101}
```

样例输入和生成的日报见 [`examples/`](examples/)。
字段、表结构与解码规则见 [`docs/how-it-works.md`](docs/how-it-works.md)。

## 项目结构

```
src/wxdump_muse/          核心包
  crypto.py               SQLCipher 4 KDF / page-1 HMAC / 逐页 AES-CBC
  keystore.py             passphrase + per-DB key 缓存（0600）
  capture.py              ELF 静态分析 + GDB 断点捕获 passphrase
  discover.py             数据目录 / 账号 / 微信进程发现
  snapshot.py             只读快照 + 变化签名
  exporter.py             sqlcipher3 只读查询 → 规范化聊天记录
  state.py                inbox JSONL / batch 状态
  cli.py                  wxdump-muse 命令
muse/                      Muse 侧：run.sh、wechat-summarize.py、hook 探针、cron prompt、配置模板
scripts/                   install.sh、push-snapshot.sh、headless 启动与二维码截图
tests/                     26 个单元测试（合成 SQLCipher 库 + 真实 ELF 断点定位）
docs/                      实现原理、Muse 部署指南、风控说明
examples/                  样例 inbox 与日报输出
```

## 开发与测试

```bash
make venv      # uv venv .venv && uv pip install -e .
make test      # python -m unittest discover -s tests -v
make check     # py_compile + bash -n
```

测试覆盖：密钥派生 / HMAC 校验 / 逐页解密 / 错误 key 拒绝；WAL 快照回放；合成微信 4.x
库（群聊/私聊、zstd、appmsg、系统消息、媒体、前缀剥离、备注名、时间/群过滤）；导出
JSONL 联动摘要；账号发现与快照签名；真实微信二进制的 ELF 断点定位。真实机器测试需
显式 `WXD_LIVE_TEST=1`。

## 安全与隐私

- 只读：不注入、不 hook 微信、不改数据库/二进制、不关闭微信、不模拟界面、不用云端微信或第三方协议。
- 采集端与处理端可分离：`scripts/push-snapshot.sh` 把加密 `xwechat_files` 同步给 Muse，Muse 无需登录微信（见 `docs/risk.md`）。
- 降噪与防抖：`peek` 忽略 `-shm`；hook 120 秒冷却；`wechat-muse-launch.sh` 300 秒启动冷却；`capture-key` 超时会恢复被调试器停住的微信。
- 权限：snapshot/inbox/daily/decrypted/state 目录 0700、文件 0600；`sync`/`decrypt`/`dump` 只打开 snapshot 副本，拒绝线上数据库路径。
- 唯一一次进程访问是 `capture-key` 的 GDB 断点读内存后立即 detach；需要 root / `CAP_SYS_PTRACE`。
- `~/.config/wechat-db-reader/`（0700）：`passphrase.json`、`keys.json` 0600；
  `sudo -E` 时自动 chown 回原用户。
- 快照是加密副本；`decrypted/` 与 `dump` 输出是明文聊天记录，请放在私有目录，用完删除。
- 本仓库不包含任何真实账号的数据库、密钥、聊天记录或个人标识。

## 已知限制

- 仅支持 Linux x86-64 微信 4.1+（4.0.x 内存扫描路线未包含）；企业微信不适用。
- 首次必须有一次登录期间的 passphrase 捕获；微信轮换 passphrase 后需重捕（`sync` 返回 3）。
- 微信必须在线并处于登录状态才能产生新消息。
- live WAL 快照是 best-effort；极端不一致时重跑 `sync`。
- 媒体仅占位符/跳过，不解密图片 `.dat`；群成员未在联系人表时显示 `wxid_…`/`未知成员`。
- 微信大版本更新可能改变 WCDB 函数布局；`capture-key` 找不到断点需适配。

## License

MIT。第三方致谢与许可见 [`LICENSE`](LICENSE)、[`NOTICE.md`](NOTICE.md)。
