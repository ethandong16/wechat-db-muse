# 来源与许可说明

本项目的 SQLCipher 4 页面格式、WeChat 4.x 数据库结构、ELF 静态分析与 GDB
断点思路参考了以下 MIT 许可的公开项目（仅借鉴算法与公开的数据库表结构，
代码为本项目重新编写）：

- **boujuan/extract-wechat-messages-linux** (MIT, Copyright (c) 2026 Juan Boullosa)
  — WeChat 4.1+ passphrase / PBKDF2 派生流程、ELF xref 定位方法、消息表字段
  （`Name2Id`, `Msg_<md5>`, `WCDB_CT_message_content` 等）。
- **TANGandXUE/wcdb-key-tool** (MIT)
  — Linux GDB 断点捕获 passphrase 的寄存器布局、PBKDF2 + HMAC 校验流程。
- **lyrcsjy/wechat-decrypt** — 参考了其导出的表结构使用方式（联系人表、
  `local_type` 解码、zstd 解压），代码未直接复制。
- **Code-Hex/MuseKnock**、Muse 社区文档 — hook 协议（`HATCH_HOOK_RUNTIME`、
  `silent`/`wake`、`HATCH_HOOK_DRY_RUN`）与沙盒 `$HOME` 持久化说明。

Python 依赖：

- `cryptography` (Apache-2.0 / BSD)
- `zstandard` (BSD)
- `sqlcipher3-binary` (SQLCipher BSD / sqlite3 binding MIT)
