# 风控与降低风险

先给结论：**没有“零风险”保证**。按本项目的默认用法（官方 Linux 微信 + 一次性只读密钥捕获 +
纯文件同步 + 不自动发消息），主要风险不来自“读数据库”，而来自**微信登录环境**（云 VM、
数据中心 IP、频繁重建/重新登录）以及唯一一次 `capture-key`（GDB 附加进程）。

## 1. 风险来源

| 行为 | 风险 | 说明 |
|---|---|---|
| 只读复制 `db_storage`、解密查询、生成摘要 | 极低 | 纯本地文件操作，不改微信、不联网、不发消息 |
| 一次性 `capture-key`（GDB 断点读 passphrase） | 低～中 | 理论上属于调试器附加；若微信未来加强反调试可能被检测或导致登录异常。社区同类工具未见封号报告，但这是经验而非保证 |
| 在云 VM / 数据中心 IP 登录个人微信 | **中**（最现实的风险点） | 异地/数据中心 IP、频繁重新登录容易触发登录验证、临时限制，通常不是直接永久封号 |
| 自动回复、群发、加好友 | 高 | 本项目不做；不要把这些接到摘要输出上 |
| 非官方客户端/协议库、改客户端、写回数据库 | 高 | 本项目不做；保持只读 |

## 2. 项目已内置的降低风险措施

- **只读保护**：`sync` / `decrypt` / `dump` 只允许打开 `~/workspace/wechat-relay/snapshot/`
  下的副本（`_guard_snapshot`）；绝不会用 SQLCipher 打开线上 `db_storage`，也不会改微信文件。
- **不联网、不发消息、无遥测**：CLI 与摘要脚本没有任何出站请求，没有发送微信消息的代码路径。
- **`capture-key` 最小化进程接触**：命中一次立即 detach；若等待超时被终止，会检查 WeChat
  是否被留在 `T` 状态并 `SIGCONT` 恢复，避免把客户端卡住。passphrase/keys 只在
  `~/.config/wechat-db-reader/`（0700，文件 0600）。
- **不关闭、不挂起微信**：快照是 live copy（`rsync`），不依赖退出客户端。
- **减少无谓唤醒**：`peek` 的变化签名只看 `message_*.db` 和 `-wal`，忽略频繁变动的 `-shm`；
  hook 唤醒默认 120 秒冷却。
- **启动防抖**：`wechat-muse-launch.sh` 在检测到已在运行时不重启；崩溃循环有 300 秒冷却
  （`WECHAT_LAUNCH_COOLDOWN`），避免反复拉起/重新登录。
- **最小权限落盘**：snapshot/inbox/daily/decrypted/state 目录 0700，文件 0600（`umask 077`）。
- **不自动登录/不自动提交验证**：脚本只启动官方客户端，登录/扫码/验证都由人完成。

## 3. 低风险部署模式（推荐，Muse 不登录微信）

把“收消息的微信”留在**网络稳定的个人桌面**（家用宽带、固定设备），Muse 只做离线读取：

```
稳定主机（家用/办公网络）                          Muse / 处理机
微信官方 Linux 客户端 ← 你正常使用                   不登录微信、不跑客户端
   │ 一次性 capture-key（在这台机器上）                 │
   │                                                   │
   └─ scripts/push-snapshot.sh user@muse ── rsync 加密 db_storage ─▶ ~/workspace/wechat-relay/source/xwechat_files
                                                       │
                                                       └─ wxdump-muse sync（只读 + 解密 + 摘要）
```

步骤：

1. 在**稳定主机**上安装并登录微信、运行 `capture-key`（一次）。
2. 在 Muse 上执行 `bash scripts/install.sh`（一次）。
3. 把 `~/.config/wechat-db-reader/{passphrase.json,keys.json}` 从稳定主机拷到 Muse
   同一路径（`chmod 600`）。
4. 在稳定主机上定时推送加密数据（cron / systemd timer，每 1–5 分钟）：

   ```bash
   scripts/push-snapshot.sh user@muse-host
   ```

5. 在 Muse 的 `~/.config/wechat-db-reader/config.env` 设置：

   ```
   WECHAT_DATA_ROOT=$HOME/workspace/wechat-relay/source/xwechat_files
   ```

6. Muse 上 `wxdump-muse status` 应看到同步过来的账号；`run.sh --force` 生成摘要。
   `peek` 的变化签名会在新文件同步后触发 hook，不需要 Muse 登录微信。

这种模式下，唯一与微信进程的接触发生在你自己的稳定主机上（一次性），Muse 端
只有文件读取 —— 云 VM 的 IP/设备风控问题彻底消失。

## 4. 如果必须在 Muse 上跑微信

- **固定出口 IP**：尽量让 VM 使用稳定 IP；避免频繁换节点、跨地区漂移。
- **减少重建/重启**：给 `wechat-muse-launch.sh` 保留默认 300 秒启动冷却；不要写
  “每分钟强行重启微信”的循环。
- **减少登录次数**：登录态保存在 `$HOME/.xwechat` 与 `$HOME/Documents/xwechat_files`，VM 重建后
  先尝试直接启动客户端；需要验证时按提示正常完成，不要绕过验证、不要频繁重复扫码。
- **少用主号**：如果账号风险承受度低，考虑用备用号加入工作群；先用非关键账号试几天。
- **不自动回复**：摘要只发 Muse 主对话，由你决定是否回复；不要接自动发消息/群发。
- **不要**改微信二进制、注入 `LD_PRELOAD`/hook、改数据库、使用第三方协议库。
- **唯一一次 `capture-key`**：确认没有其它调试器同时附加；等待期间尽快完成“退出→重新登录”；
  捕获成功后就不要再反复运行。

## 5. 操作清单

- [ ] 明确是个人账号、个人设备；不在公共/共享账号上跑。
- [ ] 优先使用第 3 节的低风险模式（微信不在云 VM 登录）。
- [ ] 若在 Muse 跑微信：固定 IP/节点、启动冷却开启、不自动重登。
- [ ] 不在任何地方自动发送微信消息。
- [ ] 不把 `decrypted/`、`dump`、`passphrase.json`、`keys.json` 上传或提交到仓库。
- [ ] 看到登录验证/异常提示时：正常完成验证，暂停自动流程，不要频繁重试。
- [ ] 关注微信版本更新后 `capture-key` 是否仍能定位断点；不确定时先不捕获。

## 6. 不能保证的部分

- 微信/腾讯是否在某个版本中加入调试器检测、是否会因 `capture-key` 触发限制，无法保证。
- 本项目不会自动回复、群发或修改客户端；但如果你自行把摘要接到发送渠道，风险由该行为决定。
- 本文是工程风险说明，不构成法律或平台合规意见；请仅操作你自己账号、自己设备上的数据。
