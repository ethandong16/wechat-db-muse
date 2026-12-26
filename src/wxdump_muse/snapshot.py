"""Read-only snapshot of WeChat's encrypted database files.

We never close, suspend or modify WeChat.  We mirror db_storage/ (database
files + WAL/SHM sidecars) into our own workspace and do all decryption and
queries on the copy.  rsync is used when available (fast incremental copy),
otherwise shutil.copytree.

Snapshot consistency with a live WAL database: SQLite validates WAL frame
checksums and ignores a torn tail frame, so copying db + wal + shm is the
standard best-effort approach used by all offline WeChat readers.  If a copy
produces an unreadable DB, run sync again.
"""
from __future__ import annotations

import hashlib
import json
import shutil
import subprocess
import time
from pathlib import Path

from .discover import Account
from .paths import ensure_private_dir

SNAPSHOT_MARKER = ".snapshot.json"


def snapshot_account(account: Account, root: Path, retries: int = 2) -> Path:
    """Mirror account/db_storage to root/<account_name>/db_storage. Returns the
    snapshot account directory."""
    src = account.account_dir
    ensure_private_dir(root)
    dst = root / account.name
    dst.mkdir(parents=True, exist_ok=True)
    ensure_private_dir(dst)
    try:
        dst.chmod(0o700)
    except OSError:
        pass

    last_err: Exception | None = None
    for attempt in range(retries + 1):
        try:
            if shutil.which("rsync"):
                cmd = [
                    "rsync", "-aH", "--delete",
                    "--exclude", "cache/", "--exclude", "temp/",
                    f"{src}/", f"{dst}/",
                ]
                res = subprocess.run(cmd, capture_output=True, text=True, timeout=600)
                if res.returncode != 0:
                    raise RuntimeError(f"rsync failed ({res.returncode}): {res.stderr.strip()[:300]}")
            else:
                if dst.exists():
                    shutil.rmtree(dst)
                shutil.copytree(src, dst, symlinks=True)
            break
        except Exception as exc:  # noqa: BLE001 - retry snapshot once or twice
            last_err = exc
            if attempt < retries:
                time.sleep(2)
    else:
        raise RuntimeError(f"snapshot failed: {last_err}")

    marker = {
        "account": account.name,
        "wxid": account.wxid,
        "source": str(src),
        "snapshot_at": int(time.time()),
    }
    try:
        (dst / SNAPSHOT_MARKER).write_text(json.dumps(marker, ensure_ascii=False, indent=2), encoding="utf-8")
    except OSError:
        pass
    return dst


def message_db_files(db_storage: Path) -> list[Path]:
    msg_dir = db_storage / "message"
    if not msg_dir.is_dir():
        return []
    out: list[Path] = []
    for path in sorted(msg_dir.glob("message_*.db")):
        name = path.name
        if name.endswith("_fts.db") or "resource" in name:
            continue
        out.append(path)
    return out


def all_encrypted_dbs(db_storage: Path) -> list[Path]:
    """All SQLCipher DB files under db_storage (any *.db larger than 4 KiB)."""
    out: list[Path] = []
    for path in sorted(db_storage.rglob("*.db")):
        try:
            if path.stat().st_size >= 4096:
                out.append(path)
        except OSError:
            continue
    return out


def snapshot_signature(db_storage: Path) -> str:
    """Cheap change detector for peek: hash of (path, size, mtime) of every
    message shard + WAL/SHM sidecar. No decryption, no WeChat interaction."""
    entries: list[tuple[str, int, int]] = []
    msg_dir = db_storage / "message"
    if msg_dir.is_dir():
        for path in sorted(msg_dir.iterdir()):
            name = path.name
            if not name.startswith("message_"):
                continue
            # -shm is a shared-memory index that churns on reads; excluding it
            # avoids wake-ups that are not caused by new messages.
            if not (name.endswith(".db") or name.endswith(".db-wal")):
                continue
            try:
                st = path.stat()
            except OSError:
                continue
            entries.append((name, st.st_size, int(st.st_mtime)))
    blob = json.dumps(entries, separators=(",", ":")).encode()
    return hashlib.sha256(blob).hexdigest()
