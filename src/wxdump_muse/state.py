"""JSONL inbox / batch files, compatible with wechat-summarize.py."""
from __future__ import annotations

import json
import os
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

from . import paths
from .paths import ensure_private_dir

KEEP_FIELDS = (
    "id", "chat", "chatType", "sender", "text", "ts", "iso",
    "mentionsMe", "mentionAll", "app", "appName", "device", "chatId", "serverId",
)


def local_date(ts_ms: int, tz: ZoneInfo) -> str:
    return datetime.fromtimestamp(ts_ms / 1000, tz).strftime("%Y-%m-%d")


def compact(record: dict) -> dict:
    return {k: record.get(k) for k in KEEP_FIELDS if record.get(k) is not None}


def append_inbox(records: list[dict], tz_name: str = "Asia/Shanghai") -> dict:
    """Append records to ~/workspace/wechat-inbox/<local date>.jsonl, deduped by id."""
    tz = ZoneInfo(tz_name)
    inbox_dir = paths.inbox_dir()
    by_date: dict[str, list[dict]] = {}
    for record in records:
        ts = record.get("ts")
        if not isinstance(ts, (int, float)):
            continue
        by_date.setdefault(local_date(int(ts), tz), []).append(record)

    appended = 0
    new_records: list[dict] = []
    ensure_private_dir(inbox_dir)
    for day, items in sorted(by_date.items()):
        path = inbox_dir / f"{day}.jsonl"
        path.parent.mkdir(parents=True, exist_ok=True)
        try:
            os.chmod(path.parent, 0o700)
        except OSError:
            pass
        existing_ids: set[str] = set()
        if path.exists():
            with path.open("r", encoding="utf-8", errors="replace") as fh:
                for line in fh:
                    line = line.strip()
                    if not line:
                        continue
                    try:
                        existing_ids.add(str(json.loads(line).get("id")))
                    except json.JSONDecodeError:
                        continue
        with path.open("a", encoding="utf-8") as fh:
            for item in items:
                mid = str(item.get("id"))
                if not mid or mid in existing_ids:
                    continue
                record = compact(item)
                fh.write(json.dumps(record, ensure_ascii=False) + "\n")
                existing_ids.add(mid)
                appended += 1
                new_records.append(record)
            fh.flush()
            os.fsync(fh.fileno())
        try:
            os.chmod(path, 0o600)
        except OSError:
            pass
    return {"appended": appended, "new_records": new_records}


def write_batch(state_dir: Path, records: list[dict], meta: dict | None = None) -> Path:
    ensure_private_dir(state_dir)
    payload = {
        "pulled_at": datetime.now().astimezone().isoformat(timespec="seconds"),
        "count": len(records),
        "messages": records,
    }
    if meta:
        payload.update(meta)
    path = state_dir / "last-batch.json"
    tmp = path.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
    os.replace(tmp, path)
    try:
        os.chmod(path, 0o600)
    except OSError:
        pass
    return path


def load_json(path: Path, default):
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return default


def save_json(path: Path, data) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    os.replace(tmp, path)
    try:
        os.chmod(path, 0o600)
    except OSError:
        pass
