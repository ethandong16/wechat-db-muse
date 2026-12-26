"""wxdump-muse command line interface."""
from __future__ import annotations

import argparse
import json
import sys
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

from . import capture, crypto, discover, exporter, paths, snapshot, state
from .keystore import KeyStore

EXIT_OK = 0
EXIT_USAGE = 2
EXIT_NO_KEY = 3
EXIT_DISCOVERY = 4
EXIT_CAPTURE = 5


def _tz_name() -> str:
    return os_env("WXD_TZ") or os_env("WECHAT_TZ") or "Asia/Shanghai"


def os_env(name: str) -> str:
    import os
    return os.environ.get(name, "")


def _tz() -> ZoneInfo:
    return ZoneInfo(_tz_name())


def _tz_offset_hours() -> int:
    offset = datetime.now(_tz()).utcoffset()
    return int(offset.total_seconds() // 3600) if offset else 8


def _start_of_today_ts() -> int:
    now = datetime.now(_tz())
    return int(now.replace(hour=0, minute=0, second=0, microsecond=0).timestamp())


def _print_json(obj) -> None:
    print(json.dumps(obj, ensure_ascii=False, default=str))


def _error(message: str) -> None:
    print(f"[wxdump-muse] {message}", file=sys.stderr)


def _env_flag(name: str, default: bool = False) -> bool:
    value = os_env(name).strip().lower()
    if not value:
        return default
    return value in ("1", "true", "yes", "on")


def _discover(args) -> discover.Account:
    return discover.find_account(getattr(args, "data_root", None), getattr(args, "account", None))


def _csv(value: str | None) -> tuple[str, ...]:
    return tuple(p.strip() for p in (value or "").split(",") if p.strip())


def _guard_snapshot(path: Path) -> Path:
    """Refuse to open a database that is not inside our snapshot directory.

    Decryption/query code must only ever see copies; the live WeChat data dir
    must never be opened by SQLCipher (which could create/touch WAL files).
    """
    root = paths.snapshot_root().resolve()
    resolved = path.resolve()
    if root != resolved and root not in resolved.parents:
        raise RuntimeError(f"refusing to open database outside snapshot dir: {resolved}")
    return resolved


def _db_paths(account: discover.Account) -> list[Path]:
    out: list[Path] = []
    contact = account.db_storage / "contact" / "contact.db"
    if contact.exists():
        out.append(contact)
    for shard in sorted((account.db_storage / "message").glob("message_*.db")):
        if shard.name.endswith("_fts.db") or "resource" in shard.name:
            continue
        out.append(shard)
    return out


# ---------------------------------------------------------------------------
# status
# ---------------------------------------------------------------------------


def cmd_status(args) -> int:
    try:
        account = _discover(args)
    except discover.DiscoveryError as exc:
        _error(str(exc))
        return EXIT_DISCOVERY

    ks = KeyStore()
    phrase = ks.load_passphrase()
    contact = account.db_storage / "contact" / "contact.db"
    probe = [p for p in [contact, *snapshot.message_db_files(account.db_storage)[:1]] if p.exists()]
    key_check = None
    if phrase and probe:
        key_check = all(ks.key_for_db(p, phrase) is not None for p in probe)

    sync_state = state.load_json(paths.state_dir() / "sync-state.json", {})
    snap_dir = paths.snapshot_root() / account.name / "db_storage"
    inbox_files = sorted(paths.inbox_dir().glob("*.jsonl")) if paths.inbox_dir().is_dir() else []
    data = {
        "ok": True,
        "account": account.name,
        "wxid": account.wxid,
        "data_root": str(account.data_root),
        "db_storage": str(account.db_storage),
        "message_shards": len(snapshot.message_db_files(account.db_storage)),
        "total_dbs": len(snapshot.all_encrypted_dbs(account.db_storage)),
        "wechat_binary": str(discover.find_wechat_binary() or ""),
        "wechat_pids": discover.find_wechat_pids(),
        "passphrase_cached": bool(phrase),
        "key_check": key_check,
        "snapshot_dir": str(snap_dir),
        "snapshot_exists": snap_dir.is_dir(),
        "last_sync_at": sync_state.get("last_sync_at"),
        "last_export_ts": sync_state.get("last_export_ts"),
        "inbox_files": [p.name for p in inbox_files],
        "config_dir": str(ks.dir),
    }
    if args.json:
        _print_json(data)
        return EXIT_OK

    print(f"账号         : {data['account']} (wxid={data['wxid']})")
    print(f"数据目录     : {data['db_storage']}")
    print(f"数据库       : {data['total_dbs']} 个（消息分片 {data['message_shards']} 个）")
    print(f"微信进程     : {data['wechat_pids'] or '未运行'}")
    print(f"passphrase   : {'已缓存' if data['passphrase_cached'] else '未捕获（需要一次 capture-key）'}")
    if key_check is not None:
        print(f"密钥校验     : {'通过' if key_check else '失败（passphrase 可能已轮换，请重新 capture-key）'}")
    print(f"最近同步     : {data['last_sync_at'] or '从未'}")
    print(f"快照         : {data['snapshot_dir'] if data['snapshot_exists'] else '无'}")
    if not data["passphrase_cached"]:
        print("\n下一步：sudo -E wxdump-muse capture-key   （等待时在微信里退出登录再重新登录一次）")
    return EXIT_OK


# ---------------------------------------------------------------------------
# snapshot
# ---------------------------------------------------------------------------


def cmd_snapshot(args) -> int:
    try:
        account = _discover(args)
        snap = snapshot.snapshot_account(account, paths.snapshot_root())
    except (discover.DiscoveryError, RuntimeError) as exc:
        _error(str(exc))
        return EXIT_DISCOVERY
    _print_json({
        "ok": True,
        "snapshot": str(snap),
        "message_shards": len(snapshot.message_db_files(snap / "db_storage")),
        "signature": snapshot.snapshot_signature(snap / "db_storage"),
    })
    return EXIT_OK


# ---------------------------------------------------------------------------
# peek
# ---------------------------------------------------------------------------


def cmd_peek(args) -> int:
    try:
        account = _discover(args)
    except discover.DiscoveryError as exc:
        _print_json({"ok": False, "changed": False, "error": str(exc)})
        return EXIT_DISCOVERY
    live_sig = snapshot.snapshot_signature(account.db_storage)
    sync_state = state.load_json(paths.state_dir() / "sync-state.json", {})
    synced_sig = sync_state.get("sig") if sync_state.get("account") == account.name else None
    changed = synced_sig is None or synced_sig != live_sig
    _print_json({
        "ok": True,
        "changed": changed,
        "account": account.wxid,
        "has_state": synced_sig is not None,
        "live_sig": live_sig[:12],
        "synced_sig": (synced_sig or "")[:12],
    })
    return EXIT_OK


# ---------------------------------------------------------------------------
# capture-key
# ---------------------------------------------------------------------------


def cmd_capture_key(args) -> int:
    try:
        account = _discover(args)
    except discover.DiscoveryError as exc:
        _error(str(exc))
        return EXIT_DISCOVERY

    print(
        "即将用 GDB 在 WCDB 密钥派生函数上设一次断点（只读一次寄存器/内存后立即 detach）。\n"
        "现在请在微信里【退出登录】再【重新登录】（或重启微信后点登录），等待捕获……",
        file=sys.stderr,
        flush=True,
    )
    try:
        passphrase, info = capture.capture_for_running_wechat(timeout=args.timeout)
    except capture.CaptureError as exc:
        _error(str(exc))
        return EXIT_CAPTURE

    ks = KeyStore()
    verification = ks.validate_passphrase(passphrase, _db_paths(account))
    if verification["valid"] == 0:
        _error(
            "捕获到 32 字节，但没有任何数据库通过 HMAC 校验（可能断点/寄存器布局不匹配）。 "
            "passphrase 未保存；请重试。"
        )
        _print_json({"ok": False, **info, **verification})
        return EXIT_CAPTURE

    ks.save_passphrase(passphrase, meta=info)
    _print_json({
        "ok": True,
        **info,
        "valid": verification["valid"],
        "invalid": verification["invalid"],
        "saved_to": str(ks.passphrase_file),
    })
    return EXIT_OK


# ---------------------------------------------------------------------------
# sync
# ---------------------------------------------------------------------------


def _export_config(args, since_ts: int) -> exporter.ExportConfig:
    include_private = bool(getattr(args, "include_private", False)) or _env_flag("WXD_INCLUDE_PRIVATE")
    include_media = bool(getattr(args, "include_media", False)) or _env_flag("WXD_INCLUDE_MEDIA")
    groups = _csv(getattr(args, "groups", None)) or _csv(os_env("WXD_GROUPS"))
    return exporter.ExportConfig(
        since_ts=max(0, int(since_ts)),
        include_private=include_private,
        include_media=include_media,
        groups=groups,
        tz_offset_hours=_tz_offset_hours(),
    )


def cmd_sync(args) -> int:
    try:
        account = _discover(args)
        snap = snapshot.snapshot_account(account, paths.snapshot_root())
        _guard_snapshot(snap)
    except (discover.DiscoveryError, RuntimeError) as exc:
        _error(str(exc))
        return EXIT_DISCOVERY

    ks = KeyStore()
    phrase = ks.load_passphrase()
    if not phrase:
        _error(
            "no cached WeChat passphrase. Run once:\n"
            "  sudo -E wxdump-muse capture-key\n"
            "then log out and log back in to WeChat while it waits."
        )
        return EXIT_NO_KEY

    state_dir = paths.state_dir()
    paths.ensure_private_dir(state_dir)
    sync_state = state.load_json(state_dir / "sync-state.json", {})
    now = datetime.now()
    since = None
    if getattr(args, "all", False):
        since = 0
    elif getattr(args, "since_ts", None) is not None:
        since = int(args.since_ts)
    elif getattr(args, "since_hours", None) is not None:
        since = int(now.timestamp()) - int(args.since_hours * 3600)
    elif sync_state.get("account") == account.name and sync_state.get("last_export_ts"):
        since = int(sync_state["last_export_ts"]) - 120  # overlap, dedupe by id
    else:
        since = _start_of_today_ts()

    cfg = _export_config(args, since)

    def get_key(path: Path) -> bytes | None:
        return ks.key_for_db(path, phrase)

    try:
        result = exporter.export_messages(
            snap / "db_storage", get_key, cfg, my_wxid=account.wxid
        )
    except exporter.ExportError as exc:
        _error(str(exc))
        return EXIT_NO_KEY

    stats = result.stats
    if stats["shards"] == 0 and snapshot.message_db_files(snap / "db_storage"):
        _error(
            "passphrase could not unlock any message database "
            f"({len(stats['unlock_failed'])} failed). It may have rotated; run capture-key again."
        )
        _print_json({"ok": False, "unlock_failed": stats["unlock_failed"]})
        return EXIT_NO_KEY

    appended = state.append_inbox(result.messages, _tz_name())
    state.write_batch(
        state_dir,
        appended["new_records"],
        meta={"account": account.name, "since_ts": cfg.since_ts},
    )

    max_ct = int(stats.get("max_create_time") or 0)
    new_last = max(int(sync_state.get("last_export_ts") or 0), max_ct) if sync_state.get("account") == account.name else max_ct
    new_sync_state = {
        "ok": True,
        "account": account.name,
        "wxid": account.wxid,
        "last_sync_at": datetime.now().astimezone().isoformat(timespec="seconds"),
        "last_export_ts": new_last,
        "since_ts": cfg.since_ts,
        "sig": snapshot.snapshot_signature(snap / "db_storage"),
        "snapshot": str(snap),
        "batch_count": len(appended["new_records"]),
        "emitted": stats["emitted"],
        "rows_scanned": stats["rows_scanned"],
        "shards": stats["shards"],
        "unlock_failed": stats["unlock_failed"],
    }
    state.save_json(state_dir / "sync-state.json", new_sync_state)
    _print_json({
        "ok": True,
        "account": account.wxid,
        "snapshot": str(snap),
        "since_ts": cfg.since_ts,
        "shards": stats["shards"],
        "rows_scanned": stats["rows_scanned"],
        "emitted": stats["emitted"],
        "batch_count": len(appended["new_records"]),
        "duplicates_skipped": stats["emitted"] - appended["appended"],
        "last_export_ts": new_last,
        "unlock_failed": stats["unlock_failed"],
        "by_type": stats["by_type"],
    })
    return EXIT_OK


# ---------------------------------------------------------------------------
# decrypt
# ---------------------------------------------------------------------------


def cmd_decrypt(args) -> int:
    try:
        account = _discover(args)
        if not getattr(args, "use_existing", False):
            snap = snapshot.snapshot_account(account, paths.snapshot_root())
        else:
            snap = paths.snapshot_root() / account.name
        _guard_snapshot(snap)
    except (discover.DiscoveryError, RuntimeError) as exc:
        _error(str(exc))
        return EXIT_DISCOVERY

    ks = KeyStore()
    phrase = ks.load_passphrase()
    if not phrase:
        _error("no cached passphrase; run capture-key first")
        return EXIT_NO_KEY

    out_dir = Path(args.out).expanduser() if args.out else paths.plain_db_dir()
    paths.ensure_private_dir(out_dir)
    db_root = snap / "db_storage"
    ok_files: list[str] = []
    failed_files: list[str] = []
    for db in snapshot.all_encrypted_dbs(db_root):
        rel = db.relative_to(db_root)
        key = ks.key_for_db(db, phrase)
        if key is None:
            failed_files.append(str(rel))
            continue
        dst = out_dir / rel
        try:
            exporter.export_plain_database(db, key, dst)
            ok_files.append(str(rel))
        except Exception as exc:  # noqa: BLE001 - report per file
            failed_files.append(f"{rel}: {exc}")
    _print_json({
        "ok": bool(ok_files),
        "out": str(out_dir),
        "decrypted": len(ok_files),
        "failed": failed_files,
        "files": ok_files,
        "warning": "解密后的 SQLite 文件是明文聊天记录，用完请删除或留在私有目录",
    })
    if not ok_files:
        return EXIT_NO_KEY
    return EXIT_OK


# ---------------------------------------------------------------------------
# dump (ad-hoc JSONL export of chat records)
# ---------------------------------------------------------------------------


def cmd_dump(args) -> int:
    try:
        account = _discover(args)
        snap = snapshot.snapshot_account(account, paths.snapshot_root())
        _guard_snapshot(snap)
    except (discover.DiscoveryError, RuntimeError) as exc:
        _error(str(exc))
        return EXIT_DISCOVERY

    ks = KeyStore()
    phrase = ks.load_passphrase()
    if not phrase:
        _error("no cached passphrase; run capture-key first")
        return EXIT_NO_KEY

    if args.all:
        since = 0
    elif args.since_ts is not None:
        since = args.since_ts
    elif args.since_hours is not None:
        since = int(datetime.now().timestamp()) - int(args.since_hours * 3600)
    else:
        since = _start_of_today_ts()

    cfg = _export_config(args, since)
    try:
        result = exporter.export_messages(
            snap / "db_storage",
            lambda p: ks.key_for_db(p, phrase),
            cfg,
            my_wxid=account.wxid,
        )
    except exporter.ExportError as exc:
        _error(str(exc))
        return EXIT_NO_KEY

    out = Path(args.out).expanduser()
    out.parent.mkdir(parents=True, exist_ok=True)
    with out.open("w", encoding="utf-8") as fh:
        for message in result.messages:
            fh.write(json.dumps(state.compact(message), ensure_ascii=False) + "\n")
    _print_json({
        "ok": True,
        "out": str(out),
        "count": len(result.messages),
        "since_ts": cfg.since_ts,
        "stats": result.stats,
    })
    return EXIT_OK


# ---------------------------------------------------------------------------
# parser
# ---------------------------------------------------------------------------


def _add_common(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--data-root", default=None, help="override WeChat data root (xwechat_files)")
    parser.add_argument("--account", default=None, help="override account folder or wxid")


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="wxdump-muse",
        description="Read-only WeChat 4.x Linux database reader for Muse (no hooks, no UI automation)",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    p = sub.add_parser("status", help="show discovered account, keys, snapshot and sync state")
    _add_common(p); p.add_argument("--json", action="store_true"); p.set_defaults(func=cmd_status)

    p = sub.add_parser("snapshot", help="copy db_storage read-only into the workspace snapshot")
    _add_common(p); p.set_defaults(func=cmd_snapshot)

    p = sub.add_parser("peek", help="cheap change detector (file mtime/size, no decryption)")
    _add_common(p); p.set_defaults(func=cmd_peek)

    p = sub.add_parser("capture-key", help="one-time: capture the WCDB passphrase via GDB at login")
    _add_common(p)
    p.add_argument("--timeout", type=int, default=180, help="seconds to wait for re-login (default 180)")
    p.set_defaults(func=cmd_capture_key)

    p = sub.add_parser("sync", help="snapshot -> decrypt/query -> append new records to inbox JSONL")
    _add_common(p)
    since = p.add_mutually_exclusive_group()
    since.add_argument("--all", action="store_true", help="export all history from the snapshot")
    since.add_argument("--since-ts", type=int, default=None, help="unix seconds lower bound")
    since.add_argument("--since-hours", type=float, default=None, help="export last N hours")
    p.add_argument("--include-private", action="store_true")
    p.add_argument("--include-media", action="store_true", help="include [图片]/[语音] placeholders")
    p.add_argument("--groups", default=None, help="comma separated group names/usernames to keep")
    p.set_defaults(func=cmd_sync)

    p = sub.add_parser("decrypt", help="export plaintext SQLite copies of every DB into workspace/decrypted")
    _add_common(p)
    p.add_argument("--out", default=None)
    p.add_argument("--use-existing", action="store_true", help="use the current snapshot without re-snapshotting")
    p.set_defaults(func=cmd_decrypt)

    p = sub.add_parser("dump", help="dump chat records to a JSONL file")
    _add_common(p)
    p.add_argument("--out", required=True)
    p.add_argument("--all", action="store_true")
    p.add_argument("--since-ts", type=int, default=None)
    p.add_argument("--since-hours", type=float, default=None)
    p.add_argument("--include-private", action="store_true")
    p.add_argument("--include-media", action="store_true")
    p.add_argument("--groups", default=None)
    p.set_defaults(func=cmd_dump)

    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        return args.func(args)
    except KeyboardInterrupt:
        _error("interrupted")
        return 130


if __name__ == "__main__":
    sys.exit(main())
