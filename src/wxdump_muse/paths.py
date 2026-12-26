"""Filesystem locations used by wxdump-muse.

Everything that must survive a Muse VM rebuild lives under $HOME:

  ~/workspace/wechat-relay/            (WXD_HOME) scripts, state, snapshots
  ~/workspace/wechat-inbox/            daily JSONL files (same schema as the relay)
  ~/workspace/daily/                   daily markdown digests
  ~/.config/wechat-db-reader/          passphrase + derived key cache (0600)
"""
from __future__ import annotations

import os
from pathlib import Path


def user_home() -> Path:
    return Path(os.environ.get("HOME", str(Path.home()))).expanduser()


def wechat_home() -> Path:
    return Path(os.environ.get("WXD_HOME", str(user_home() / "workspace" / "wechat-relay"))).expanduser()


def inbox_dir() -> Path:
    return Path(os.environ.get("WXD_INBOX_DIR", str(user_home() / "workspace" / "wechat-inbox"))).expanduser()


def daily_dir() -> Path:
    return Path(os.environ.get("WXD_DAILY_DIR", str(user_home() / "workspace" / "daily"))).expanduser()


def config_dir() -> Path:
    return Path(os.environ.get("WXD_CONFIG_DIR", str(user_home() / ".config" / "wechat-db-reader"))).expanduser()


def snapshot_root() -> Path:
    return wechat_home() / "snapshot"


def state_dir() -> Path:
    return wechat_home() / "state"


def plain_db_dir() -> Path:
    return wechat_home() / "decrypted"


def chown_to_sudo_user(path: Path) -> None:
    """When running under sudo, keep files owned by the real user so a
    subsequent non-root sync can read/write them."""
    uid = os.environ.get("SUDO_UID")
    gid = os.environ.get("SUDO_GID")
    if os.geteuid() != 0 or not uid or not gid:
        return
    try:
        os.chown(path, int(uid), int(gid))
    except (OSError, ValueError):
        pass


def ensure_private_dir(path: Path) -> Path:
    path.mkdir(parents=True, exist_ok=True)
    try:
        os.chmod(path, 0o700)
    except OSError:
        pass
    chown_to_sudo_user(path)
    return path
