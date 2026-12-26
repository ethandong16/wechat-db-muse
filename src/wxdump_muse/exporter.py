"""Read decrypted WeChat 4.x databases and export chat records.

Only reads the snapshot copies under workspace/snapshot/<account>/db_storage.
Uses sqlcipher3 (SQLCipher 4 build) to open the encrypted snapshot directly
with the derived raw key, so pending WAL frames are replayed correctly.

Schema used (WeChat 4.x Linux):
  contact/contact.db : table `contact` (username, alias, remark, nick_name, ...)
  message/message_N.db:
      Name2Id(rowid, user_name)
      Msg_<md5(username)> rows:
        local_id, server_id, local_type, sort_seq, real_sender_id,
        create_time, status, message_content, WCDB_CT_message_content
  local_type = (subType << 32) | type ; type 1=text, 3=image, 34=voice,
  43=video, 47=sticker, 49=appmsg, 10000=system ...
  message_content is zstd-compressed when WCDB_CT_message_content == 4.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import sqlite3
import xml.etree.ElementTree as ET
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path

try:  # imported lazily in a clear error message
    from sqlcipher3 import dbapi2 as sqlcipher
except Exception:  # pragma: no cover - import error is reported when used
    sqlcipher = None

try:
    import zstandard as zstd
except Exception:  # pragma: no cover
    zstd = None

TEXT = 1
IMAGE = 3
VOICE = 34
CARD = 42
VIDEO = 43
STICKER = 47
LOCATION = 48
APPMSG = 49
CALL = 50
SYSTEM = 10000
SYSTEM2 = 10002

APPMSG_LABELS = {
    4: "小程序",
    5: "链接",
    6: "文件",
    19: "视频",
    33: "小程序",
    36: "小程序",
    51: "视频号",
    57: "引用",
    62: "转发",
    2000: "转账",
}

SENDER_PREFIX_RE = re.compile(r"^([A-Za-z0-9_@.\-]{3,64}):\n")


class ExportError(RuntimeError):
    pass


@dataclass
class ExportConfig:
    since_ts: int = 0              # unix seconds; inclusive lower bound
    include_private: bool = False
    include_media: bool = False    # include [图片]/[语音]/... placeholders
    include_appmsg: bool = True    # include [链接]/[文件] + title
    groups: tuple[str, ...] = ()   # optional display-name / username allowlist
    tz_offset_hours: int = 8       # used only for the human-readable iso field


@dataclass
class ExportResult:
    messages: list[dict] = field(default_factory=list)
    stats: dict = field(default_factory=dict)


# ---------------------------------------------------------------------------
# sqlcipher helpers
# ---------------------------------------------------------------------------


def _require_sqlcipher() -> None:
    if sqlcipher is None:
        raise ExportError(
            "sqlcipher3 is not installed. Install dependencies:  pip install -r requirements.txt"
        )


def open_encrypted(path: Path, key: bytes):
    """Open a SQLCipher4 database directly with a raw 32-byte key."""
    _require_sqlcipher()
    conn = sqlcipher.connect(str(path), timeout=15)
    # Raw key form (x'<64 hex>') skips the KDF; cipher compatibility 4 selects
    # the SQLCipher4 page format (4096 / HMAC-SHA512 / 80-byte reserve).
    conn.execute(f"PRAGMA key = \"x'{key.hex()}'\"")
    conn.execute("PRAGMA cipher_compatibility = 4")
    return conn


def export_plain_database(src: Path, key: bytes, dst: Path) -> None:
    """Export a WAL-consistent plaintext SQLite copy using sqlcipher_export()."""
    _require_sqlcipher()
    dst.parent.mkdir(parents=True, exist_ok=True)
    try:
        os.chmod(dst.parent, 0o700)
    except OSError:
        pass
    for suffix in ("", "-wal", "-shm"):
        try:
            Path(str(dst) + suffix).unlink()
        except FileNotFoundError:
            pass
    conn = open_encrypted(src, key)
    try:
        escaped = str(dst).replace("'", "''")
        conn.execute(f"ATTACH DATABASE '{escaped}' AS plain KEY ''")
        conn.execute("SELECT sqlcipher_export('plain')")
        conn.execute("DETACH DATABASE plain")
    finally:
        conn.close()
    try:
        os.chmod(dst, 0o600)
    except OSError:
        pass


# ---------------------------------------------------------------------------
# Content decoding
# ---------------------------------------------------------------------------


def decode_text(blob, ct_flag) -> str:
    if blob is None:
        return ""
    if isinstance(blob, (bytes, bytearray)):
        raw = bytes(blob)
        if int(ct_flag or 0) == 4:
            if zstd is None:
                raise ExportError("zstandard is not installed (needed for compressed messages)")
            try:
                raw = zstd.ZstdDecompressor().decompress(raw, max_output_size=20 * 1024 * 1024)
            except Exception:
                pass
        return raw.decode("utf-8", errors="replace")
    return str(blob)


def _xml_text(content: str, tag: str) -> str:
    try:
        root = ET.fromstring(content)
        text = root.findtext(f".//{tag}")
        if text:
            return text
    except Exception:
        pass
    m = re.search(rf"<{tag}>(.*?)</{tag}>", content, re.DOTALL)
    return m.group(1).strip() if m else ""


def render_content(typ: int, subtype: int, content: str, include_media: bool, include_appmsg: bool) -> str | None:
    """Return display text, or None to skip the message for digest export."""
    if typ == TEXT:
        return content
    if typ == APPMSG:
        if not include_appmsg:
            return None
        title = _xml_text(content, "title")
        try:
            app_type = int(_xml_text(content, "type") or "0")
        except ValueError:
            app_type = 0
        label = APPMSG_LABELS.get(app_type, "分享")
        if title:
            return f"[{label}] {title}"
        return f"[{label}]"
    if typ in (SYSTEM, SYSTEM2):
        return None
    if typ == IMAGE:
        return "[图片]" if include_media else None
    if typ == VOICE:
        return "[语音]" if include_media else None
    if typ == VIDEO:
        return "[视频]" if include_media else None
    if typ == STICKER:
        return "[表情包]" if include_media else None
    if typ == CARD:
        title = _xml_text(content, "nickname")
        return (f"[名片] {title}".strip() if include_media else None)
    if typ == LOCATION:
        return "[位置]" if include_media else None
    if typ == CALL:
        return "[通话]" if include_media else None
    return None


def decode_local_type(local_type: int) -> tuple[int, int]:
    return local_type & 0xFFFFFFFF, local_type >> 32


# ---------------------------------------------------------------------------
# Contacts
# ---------------------------------------------------------------------------


def load_contacts(db_storage: Path, get_key) -> dict[str, dict]:
    contact_db = db_storage / "contact" / "contact.db"
    if not contact_db.exists():
        return {}
    key = get_key(contact_db)
    if key is None:
        raise ExportError(f"cannot unlock {contact_db} (missing/invalid key)")
    conn = open_encrypted(contact_db, key)
    out: dict[str, dict] = {}
    try:
        rows = conn.execute("SELECT username, alias, remark, nick_name FROM contact").fetchall()
        for username, alias, remark, nick_name in rows:
            if not username:
                continue
            out[str(username)] = {
                "alias": alias or "",
                "remark": remark or "",
                "nick_name": nick_name or "",
            }
    finally:
        conn.close()
    return out


def display_name(username: str, contacts: dict[str, dict], my_wxid: str | None = None) -> str:
    if my_wxid and username == my_wxid:
        return "我"
    info = contacts.get(username) or {}
    return info.get("remark") or info.get("nick_name") or info.get("alias") or username


# ---------------------------------------------------------------------------
# Message export
# ---------------------------------------------------------------------------


def _table_columns(conn, table: str) -> set[str]:
    return {row[1] for row in conn.execute(f'PRAGMA table_info("{table}")')}


def _message_id(chat_username: str, shard: str, table: str, local_id, server_id, create_time) -> str:
    payload = f"{chat_username}|{shard}|{table}|{local_id}|{create_time}|{server_id}"
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()[:16]


def _iso_local(ts_seconds: int, tz_offset_hours: int) -> str:
    tz = timezone.utc if tz_offset_hours == 0 else timezone(__import__("datetime").timedelta(hours=tz_offset_hours))
    return datetime.fromtimestamp(ts_seconds, tz).isoformat(timespec="seconds")


def export_messages(
    db_storage: Path,
    get_key,
    config: ExportConfig,
    my_wxid: str | None = None,
) -> ExportResult:
    contacts = load_contacts(db_storage, get_key)
    result = ExportResult()
    stats = {
        "shards": 0,
        "unlock_failed": [],
        "tables": 0,
        "unknown_tables": 0,
        "rows_scanned": 0,
        "emitted": 0,
        "system_skipped": 0,
        "media_skipped": 0,
        "empty_skipped": 0,
        "private_skipped": 0,
        "filtered_chats": 0,
        "by_type": {},
        "max_create_time": 0,
    }

    shards = sorted(
        p for p in (db_storage / "message").glob("message_*.db")
        if not p.name.endswith("_fts.db") and "resource" not in p.name
    )
    for shard in shards:
        key = get_key(shard)
        if key is None:
            stats["unlock_failed"].append(shard.name)
            continue
        stats["shards"] += 1
        conn = open_encrypted(shard, key)
        try:
            names: dict[int, str] = {}
            try:
                for rid, uname in conn.execute("SELECT rowid, user_name FROM Name2Id"):
                    names[int(rid)] = str(uname or "")
            except sqlite3.Error:
                names = {}
            hash_to_user = {
                hashlib.md5(u.encode("utf-8")).hexdigest(): u
                for u in names.values() if u
            }
            tables = [
                r[0] for r in conn.execute(
                    "SELECT name FROM sqlite_master WHERE type='table' AND name LIKE 'Msg_%'"
                )
            ]
            for table in tables:
                chat_username = hash_to_user.get(str(table)[4:])
                if not chat_username:
                    stats["unknown_tables"] += 1
                    continue
                is_group = chat_username.endswith("@chatroom") or chat_username.endswith("@openim")
                chat_type = "group" if is_group else "private"
                if chat_type == "private" and not config.include_private:
                    stats["private_skipped"] += 1
                    continue
                chat_display = display_name(chat_username, contacts, None)
                if config.groups and chat_display not in config.groups and chat_username not in config.groups:
                    stats["filtered_chats"] += 1
                    continue
                stats["tables"] += 1

                cols = _table_columns(conn, str(table))
                wanted = [
                    "local_id", "server_id", "local_type", "sort_seq", "real_sender_id",
                    "create_time", "status", "message_content", "WCDB_CT_message_content",
                ]
                present = [c for c in wanted if c in cols]
                if "create_time" not in cols or "local_type" not in cols:
                    continue
                select = ", ".join(f'"{c}"' for c in present)
                sql = f'SELECT {select} FROM "{table}"'
                params: list = []
                if config.since_ts > 0:
                    sql += " WHERE create_time >= ?"
                    params.append(int(config.since_ts))
                order = [c for c in ("create_time", "sort_seq", "local_id") if c in cols]
                if order:
                    sql += " ORDER BY " + ", ".join(f'"{c}"' for c in order)
                try:
                    rows = conn.execute(sql, params).fetchall()
                except sqlite3.Error:
                    continue

                idx = {c: i for i, c in enumerate(present)}
                for row in rows:
                    stats["rows_scanned"] += 1
                    local_type = int(row[idx["local_type"]] or 0)
                    typ, subtype = decode_local_type(local_type)
                    stats["by_type"][str(typ)] = stats["by_type"].get(str(typ), 0) + 1
                    create_time = int(row[idx["create_time"]] or 0)
                    if create_time > stats["max_create_time"]:
                        stats["max_create_time"] = create_time
                    local_id = row[idx.get("local_id", -1)] if "local_id" in idx else 0
                    server_id = row[idx.get("server_id", -1)] if "server_id" in idx else 0
                    real_sender_id = int(row[idx["real_sender_id"]] or 0) if "real_sender_id" in idx else 0
                    content = decode_text(
                        row[idx["message_content"]] if "message_content" in idx else None,
                        row[idx["WCDB_CT_message_content"]] if "WCDB_CT_message_content" in idx else 0,
                    )

                    if typ in (SYSTEM, SYSTEM2):
                        stats["system_skipped"] += 1
                        continue
                    text = render_content(typ, subtype, content, config.include_media, config.include_appmsg)
                    if text is None:
                        stats["media_skipped"] += 1
                        continue
                    text = text.strip()
                    if not text:
                        stats["empty_skipped"] += 1
                        continue

                    sender_username = names.get(real_sender_id, "")
                    # Group message content can embed "wxid_xxx:\n" before the text.
                    m = SENDER_PREFIX_RE.match(text)
                    if m and m.group(1) in names.values():
                        text = text[m.end():]
                    if sender_username == my_wxid:
                        sender_display = "我"
                    elif sender_username:
                        sender_display = display_name(sender_username, contacts)
                    else:
                        sender_display = "未知成员"

                    mention_all = ("@所有人" in text) or ("@全体成员" in text)
                    ts_ms = create_time * 1000
                    result.messages.append({
                        "id": _message_id(chat_username, shard.name, str(table), local_id, server_id, create_time),
                        "chat": chat_display,
                        "chatType": chat_type,
                        "sender": sender_display,
                        "text": text[:2000],
                        "ts": ts_ms,
                        "iso": _iso_local(create_time, config.tz_offset_hours),
                        "mentionsMe": False,
                        "mentionAll": mention_all,
                        "app": "wechat-db",
                        "appName": "微信",
                        "device": "linux",
                        "chatId": chat_username,
                        "serverId": int(server_id or 0),
                    })
                    stats["emitted"] += 1
        finally:
            conn.close()

    result.messages.sort(key=lambda m: (m["ts"], m["chat"], m["sender"]))
    stats["unlock_failed"] = stats["unlock_failed"][:20]
    result.stats = stats
    return result
