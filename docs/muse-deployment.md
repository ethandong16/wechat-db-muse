# Muse 部署指南

## 1. 前置条件

- Linux x86-64（Muse VM 或任意本机）
- `python3` ≥ 3.10（建议 3.12）、`rsync`、`gdb`
- 已安装并登录的 Linux 微信 4.1+（官方 `.deb` / AUR `wechat-bin`）
- 需要 root 或 `CAP_SYS_PTRACE` 做一次 `capture-key`

## 2. 安装

在仓库目录里执行：

```bash
bash scripts/install.sh
```

布局：

```
~/workspace/wechat-db/              包源码 + venv + launch/qr 脚本
~/workspace/wechat-relay/           run.sh、wechat-summarize.py、state/、snapshot/
~/workspace/wechat-inbox/           <日期>.jsonl
~/workspace/daily/                  <日期>.md
~/.config/wechat-db-reader/         config.env、passphrase.json、keys.json（0600）
~/hooks/scripts/wechat-db-hook.sh   Muse hook 探针
```

## 3. 在 Muse 上跑微信

- 有桌面/浏览器桌面：直接打开微信登录即可。
- **降低账号风控风险**：优先考虑把微信留在稳定网络的主机、只把加密快照同步给 Muse 的部署方式，
  见 [`risk.md`](risk.md)。如果必须在 Muse 上登录，见该文档第 4 节与 `wechat-muse-launch.sh` 的启动冷却。
- 无显示器（headless）：

```bash
~/workspace/wechat-db/wechat-muse-launch.sh      # 需要时自动起 Xvfb :99
~/workspace/wechat-db/wechat-qr.sh ~/workspace/wechat-qr.png   # 截二维码给手机扫
```

- 登录后保持在线；数据目录在 `~/Documents/xwechat_files/<wxid>_<后缀>/`（位于 `$HOME`，VM 重建后保留）。
- Muse 沙盒重建后系统目录（`/opt/wechat`、apt 包、Xvfb）会丢，数据不动：
  重新安装微信并执行 `wechat-muse-launch.sh` 即可；可把这段放进平台开机钩子/hook prompt。

## 4. 一次性捕获 passphrase

```bash
sudo -E ~/workspace/wechat-db/venv/bin/wxdump-muse status
sudo -E ~/workspace/wechat-db/venv/bin/wxdump-muse capture-key
# 等待期间在微信里：退出登录 → 重新登录（或重启微信后点登录）
```

- 需要 `ptrace` 权限：用 `sudo -E`，或临时 `sudo sysctl -w kernel.yama.ptrace_scope=0`。
- 成功后 passphrase 存到 `~/.config/wechat-db-reader/passphrase.json`（0600，自动 chown 回 `SUDO_UID`）。
- 之后无需 root；不用再碰微信进程。

## 5. 冒烟与验证

```bash
~/workspace/wechat-db/venv/bin/wxdump-muse status
bash ~/workspace/wechat-relay/run.sh --force
cat ~/workspace/daily/$(date +%F).md
```

- 补全量聊天记录：`wxdump-muse dump --all --out ~/workspace/wechat-db/export-all.jsonl`
- 导出明文 SQLite：`wxdump-muse decrypt --out ~/workspace/wechat-db/decrypted`

## 6. 接入 Muse 触发

### 6.1 Hook（推荐）

在目标对话里让 Muse 用 hooks 工具注册：

- id：`wechat-db`
- 脚本：`~/hooks/scripts/wechat-db-hook.sh`
- 轮询：30 秒；脚本超时：20 秒
- 交付：当前对话
- prompt：`~/workspace/wechat-relay/hook-definition.json` 里的 `prompt` 字段
- 先 dry-run，通过后再 enable

hook 本身只跑 `wxdump-muse peek`（message 库文件的 size/mtime 哈希），不读密钥、不解密，
无变化 `silent`（零 token），有变化才 `wake`；脚本自带 120 秒冷却（`WECHAT_HOOK_COOLDOWN`）。

### 6.2 定时任务（无 hook 权限时）

把 `muse/cron-prompt.md`（安装后在 `~/workspace/wechat-relay/cron-prompt.md`）整段作为
scheduled task prompt：

- 周期 5 分钟、时区 `Asia/Shanghai`、超时 180 秒、交付主对话
- 无新消息时 `run.sh` 打印 `【微信摘要】无新消息。`，prompt 要求静默
- 首次没有 key 时 `run.sh` 退出码 3，prompt 会提醒先跑 `capture-key`

## 7. 配置

`~/.config/wechat-db-reader/config.env`（0600）：

| 变量 | 默认 | 说明 |
|---|---|---|
| `WXD_TZ` | `Asia/Shanghai` | 日报/时间戳时区 |
| `WECHAT_DATA_ROOT` | 自动发现 | 覆盖 `xwechat_files` 根目录 |
| `WXD_ACCOUNT` | 自动发现 | 账号目录名或 wxid |
| `WECHAT_BIN` | 自动发现 | 微信二进制路径 |
| `WXD_INCLUDE_PRIVATE` | `0` | 是否纳入私聊 |
| `WXD_INCLUDE_MEDIA` | `0` | 是否输出 `[图片]` 等占位 |
| `WXD_GROUPS` | 空 | 群名/username 白名单（逗号分隔） |
| `WECHAT_HOOK_COOLDOWN` | `120` | hook 唤醒冷却秒数 |
| `WXD_HOME` / `WXD_INBOX_DIR` / `WXD_DAILY_DIR` / `WXD_CONFIG_DIR` | 见 README | 目录覆盖 |

## 8. 排错

| 现象 | 处理 |
|---|---|
| `capture-key` 报 ptrace 权限 | `sudo -E ... capture-key`，或临时 `sysctl kernel.yama.ptrace_scope=0` |
| `capture-key` 超时 / 断点未命中 | 等待期间在微信里退出登录再重新登录；确认微信 4.1+；看 gdb 末尾输出 |
| `sync` 退出码 3 | 没 passphrase 或已失效 → 重新 `capture-key` |
| `sync` 退出码 4 | 找不到账号/快照失败 → 检查 `WECHAT_DATA_ROOT`、`WXD_ACCOUNT`、`status` |
| hook 反复 wake | 看 `~/workspace/wechat-relay/state/sync.err`；调大 `WECHAT_HOOK_COOLDOWN` |
| 微信在重建后没起来 | 重装官方 Linux 微信；运行 `wechat-muse-launch.sh`；数据仍在 `$HOME/Documents` |
| 摘要没有 @我 | 在 `~/.config/wechat-db-reader/config.env` 里加 `ME_NAMES=你的微信昵称`（逗号分隔多个） |

> 摘要脚本读取 `ME_NAMES`、`MY_NAMES`、`INCLUDE_PRIVATE`、`WECHAT_TZ`。
> `run.sh` 会 source `~/.config/wechat-db-reader/config.env` 后再调用摘要脚本，
> 所以把 `ME_NAMES` 写在那里即可；它也会回退读取 `~/.config/wechat-relay/config.env`。

## 9. 更新与卸载

- 更新代码：重新执行 `bash scripts/install.sh`（保留 `~/.config/wechat-db-reader/` 与已捕获的 key）。
- 卸载：删除 `~/workspace/wechat-db/`、`~/workspace/wechat-relay/`、`~/hooks/scripts/wechat-db-hook.sh`；
  清掉 `~/.config/wechat-db-reader/`（含 passphrase/keys）；不需要时一并删除 `~/workspace/wechat-inbox/`、`~/workspace/daily/`。
