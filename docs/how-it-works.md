# 工作原理

## 1. 为什么需要一次 `capture-key`

Linux 微信 4.x 用 WCDB（SQLCipher 4）加密本地数据库：

- 页面大小 4096，保留 80 字节 = IV 16 + HMAC 64
- `page 1 = [salt 16][ciphertext 4000][IV 16][HMAC 64]`
- `page N = [ciphertext 4016][IV 16][HMAC 64]`
- 每个库有自己的 16 字节 salt
- 微信 4.1+ 的密钥派生：
  `enc_key = PBKDF2-HMAC-SHA512(passphrase, salt, 256000, 32)`

**磁盘上没有 passphrase**。微信 4.1+ 只在登录时计算它并留在进程内存里（4.0.x 是直接在内存里缓存 raw enc_key，本项目不覆盖旧版）。因此：

- 纯离线只有密文，无解；
- 一次性在登录瞬间用调试器断点读一次 32 字节 passphrase，之后就能完全离线用文件解密；
- 这是唯一需要“碰进程”的步骤：GDB 只读寄存器和内存，读到后立即 detach，不修改微信、不注入、不碰网络。

## 2. 一次性 passphrase 捕获

`src/wxdump_muse/capture.py`：

1. `/opt/wechat/wechat` 是 PIE ELF64。在 `.rodata` 里找到锚点字符串
   `com.Tencent.WCDB.Config.Cipher`。
2. 在 `.text` 里顺着 rip-relative `lea rsi, [...]` 交叉引用找到消费者函数
   （`lea rsi` 指向锚点；其前面 7 字节附近有 `lea rdi` 指向匿名配置结构；
   `lea rsi` 再引用该结构；向前 ≤0x500 字节走到 `55 41 57` 函数头）。
3. 读取 `/proc/<pid>/maps` 得到运行时基址，断点地址 = base + offset。
4. `gdb -batch` 附加上去，在断点命中时读 `$rsi/$rdx`（`ptr,len=32`）或结构体布局
   （`*(u64*)(rsi+8)` 指针、`*(u64*)(rsi+16)==32`），打印 `WECHAT_PASSPHRASE=<hex>`。
5. 用每个库的 page-1 HMAC 验证：派生 key、`mac_key = PBKDF2(enc_key, salt^0x3a, 2)`、
   `HMAC-SHA512(mac_key, page1[16:4032] || LE32(1)) == page1[4032:4096]`。
   只有至少一个库通过才保存。

- 4.1.13.29 上算出的 offset：`0x87ac790`（每次重新计算，不写死）。
- 需要 root / `CAP_SYS_PTRACE`（或者 `kernel.yama.ptrace_scope=0`）。
- 捕获期间需要在微信里退出登录再重新登录一次，才会触发派生调用。
- passphrase 缓存在 `~/.config/wechat-db-reader/passphrase.json`（0600），
  派生出的每库 key 缓存在 `keys.json`（0600，按 salt 缓存，salt 变化会自动重算）。
- 微信轮换 passphrase 后，HMAC 校验失败，`sync` 返回退出码 3，重新 `capture-key` 即可。

## 3. 只读快照与 WAL

`src/wxdump_muse/snapshot.py`：

- 默认数据源：`~/Documents/xwechat_files/<wxid>_<后缀>/db_storage/`
  （也支持 `~/.local/share/WeChat_Data/xwechat_files`、Flatpak 目录；用
  `WECHAT_DATA_ROOT` / `WXD_ACCOUNT` 覆盖）。
- 用 `rsync -aH --delete`（没有 rsync 时用 `shutil.copytree`）把整个账号目录复制到
  `~/workspace/wechat-relay/snapshot/<账号>/`，包含 `-wal` / `-shm`。
- **不关闭、不挂起微信**。SQLite 会校验 WAL 帧，撕裂的尾帧被忽略；极端不一致时再 sync 一次。
- `snapshot_signature()` 只对 `message_*.db` / `-wal` / `-shm` 的 `(name,size,mtime)`
  做哈希，用于 hook 的 `peek` 廉价变化检测（不解密、不读 key、不联网）。

## 4. 解密与查询

- 打开方式：`sqlcipher3.connect(snapshot_db)` → `PRAGMA key = "x'<enc_key>'"`（原始密钥形式，
  跳过 SQLCipher 自带 KDF）→ `PRAGMA cipher_compatibility = 4`。这样 WAL 帧会被 SQLite 自动回放。
- `decrypt`/`export_plain_database()` 用 `ATTACH ... KEY ''` + `sqlcipher_export()` 导出明文 SQLite。
- `crypto.decrypt_database()` 提供纯 Python 逐页 AES-256-CBC 解密（只用主库文件，不回放 WAL），
  用于测试或没有 sqlcipher3 的场景。

## 5. 微信 4.x 数据库结构与解析

`contact/contact.db`：

```sql
SELECT username, alias, remark, nick_name FROM contact;
```

显示名优先 `remark` → `nick_name` → `alias` → `username`；自己发的消息（`sender == my_wxid`）记为 `我`。

`message/message_N.db`：

- `Name2Id(rowid, user_name)`：`real_sender_id` → `wxid`；同时建立 `md5(user_name)` → 会话用户名。
- 每个会话一张表 `Msg_<md5(username)>`（群聊 username 以 `@chatroom` / `@openim` 结尾）。
- 读取的列（存在才读）：
  `local_id, server_id, local_type, sort_seq, real_sender_id, create_time, status, message_content, WCDB_CT_message_content`
- `local_type = (subType << 32) | type`：
  - 1 文本；3 图片；34 语音；42 名片；43 视频；47 表情；48 位置；49 appmsg；50 通话；10000/10002 系统消息
- `WCDB_CT_message_content == 4` 时 `message_content` 是 zstd 压缩，否则是 UTF-8 文本。
- 文本消息是 type 1；type 49 从 XML 提取 `<title>/<type>`，输出 `[文件] xxx`、`[链接] xxx`、`[小程序] xxx`、`[转发] xxx` 等。
- 群聊正文可能以 `wxid_xxx:\n` 开头，若前缀能在 `Name2Id` 中找到则剥掉。
- 图片/语音/视频/表情默认跳过（`--include-media` 才输出 `[图片]` 等占位），系统消息始终跳过。

导出的每条记录：

```json
{
  "id": "d2bf61c1cee62c5b",
  "chat": "产品讨论群",
  "chatType": "group",
  "sender": "张三",
  "text": "@我 明天下午的评审你参加吗？",
  "ts": 1798286400000,
  "iso": "2026-12-26T20:00:00+08:00",
  "mentionsMe": false,
  "mentionAll": false,
  "app": "wechat-db",
  "appName": "微信",
  "device": "linux",
  "chatId": "123456@chatroom",
  "serverId": 101
}
```

- `id = sha256(chat_username|分片名|Msg 表|local_id|create_time|server_id)[:16]`（幂等去重）。
- `ts` 是毫秒；`iso` 按配置时区输出（默认 Asia/Shanghai）。
- 增量：`since_ts` 默认取上次导出的 `max(create_time) - 120s`（本地 JSONL 按 `id` 去重）；
  首次默认从当地当天 00:00 开始；`--all` 或 `--since-hours N` 可覆盖。

## 6. 摘要衔接

`muse/wechat-summarize.py` 读取 `~/workspace/wechat-inbox/<日期>.jsonl`，过滤寒暄，
分类为「需我回答 / 需拍板 / 待办·需跟进 / 知悉」，抽取截止线索并生成回复草稿，
写 `~/workspace/daily/<日期>.md` 并打印可发主对话的紧凑摘要。`muse/run.sh`
把 `sync` 的 `last-batch.json` 交给它做“本轮新增”摘要。

## 7. 只读边界

做：只读复制数据库文件；在快照上用 key 查询/导出；一次性 GDB 捕获 passphrase。
不做：注入/hook 微信、改二进制、改数据库、关闭或挂起微信、UI 自动化、登录云端微信、
第三方协议、把聊天记录或密钥写到公开位置。
