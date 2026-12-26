"""Locate the WeChat Linux install, account folder and running process.

WeChat 4.x for Linux stores account data in one of:
  ~/Documents/xwechat_files/<wxid>_<suffix>/db_storage/
  ~/.local/share/WeChat_Data/xwechat_files/<wxid>_<suffix>/db_storage/
  ~/.var/app/com.tencent.wechat/data/xwechat_files/...           (Flatpak)

The account folder name looks like ``wxid_abc123_6225``; the part before the
last underscore is the wxid.
"""
from __future__ import annotations

import os
import shutil
from dataclasses import dataclass
from pathlib import Path

from .paths import user_home

DATA_ROOT_REL_CANDIDATES = (
    "Documents/xwechat_files",
    ".local/share/WeChat_Data/xwechat_files",
    ".var/app/com.tencent.wechat/data/xwechat_files",
)


class DiscoveryError(RuntimeError):
    pass


@dataclass
class Account:
    data_root: Path
    account_dir: Path
    wxid: str

    @property
    def name(self) -> str:
        return self.account_dir.name

    @property
    def db_storage(self) -> Path:
        return self.account_dir / "db_storage"


def candidate_data_roots() -> list[Path]:
    env = os.environ.get("WECHAT_DATA_ROOT") or os.environ.get("WXD_DATA_ROOT")
    if env:
        return [Path(env).expanduser()]
    home = user_home()
    return [home / rel for rel in DATA_ROOT_REL_CANDIDATES]


def _newest_message_mtime(root: Path) -> float:
    best = 0.0
    if not root.is_dir():
        return best
    try:
        accounts = [p for p in root.iterdir() if p.is_dir()]
    except OSError:
        return best
    for acc in accounts:
        msg_dir = acc / "db_storage" / "message"
        if not msg_dir.is_dir():
            continue
        for db in msg_dir.glob("message_*.db"):
            try:
                best = max(best, db.stat().st_mtime)
            except OSError:
                pass
    return best


def _wxid_from_account_dir(name: str) -> str:
    # wxid_xxx_6225 -> wxid_xxx; numeric OpenIM ids may not contain "_"
    if "_" in name:
        return name.rsplit("_", 1)[0]
    return name


def list_accounts(data_root: Path) -> list[Account]:
    out: list[Account] = []
    if not data_root.is_dir():
        return out
    for entry in sorted(data_root.iterdir()):
        if not entry.is_dir() or not (entry / "db_storage").is_dir():
            continue
        out.append(Account(data_root=data_root, account_dir=entry, wxid=_wxid_from_account_dir(entry.name)))
    return out


def find_account(
    data_root: str | os.PathLike | None = None,
    account: str | None = None,
) -> Account:
    override = os.environ.get("WXD_ACCOUNT") or account
    roots = [Path(data_root).expanduser()] if data_root else candidate_data_roots()

    candidates: list[tuple[float, Account]] = []
    for root in roots:
        for acc in list_accounts(root):
            if override and override not in (acc.name, acc.wxid):
                continue
            newest = _newest_message_mtime(root)  # root-level score refined below
            msg_dir = acc.db_storage / "message"
            acc_newest = 0.0
            if msg_dir.is_dir():
                for db in msg_dir.glob("message_*.db"):
                    try:
                        acc_newest = max(acc_newest, db.stat().st_mtime)
                    except OSError:
                        pass
            candidates.append((acc_newest or newest, acc))

    if not candidates:
        searched = "\n  ".join(str(p) for p in roots)
        raise DiscoveryError(
            "no WeChat account data found"
            + (f" matching {override!r}" if override else "")
            + f". Looked under:\n  {searched}\n"
            "Set WECHAT_DATA_ROOT / WXD_ACCOUNT if the data lives elsewhere."
        )

    candidates.sort(key=lambda item: item[0], reverse=True)
    return candidates[0][1]


def find_wechat_binary() -> Path | None:
    env = os.environ.get("WECHAT_BIN")
    candidates: list[Path] = []
    if env:
        candidates.append(Path(env))
    candidates.extend([Path("/opt/wechat/wechat"), Path("/usr/bin/wechat"), Path("/usr/bin/weixin")])
    for name in ("wechat", "weixin"):
        found = shutil.which(name)
        if found:
            candidates.append(Path(found))
    for cand in candidates:
        try:
            if cand.exists():
                return cand.resolve()
        except OSError:
            continue
    return None


def find_wechat_pids() -> list[int]:
    """Return PIDs of the main WeChat process (exe ends with /wechat)."""
    pids: list[int] = []
    proc = Path("/proc")
    for entry in proc.iterdir():
        if not entry.name.isdigit():
            continue
        try:
            exe = os.readlink(entry / "exe")
        except OSError:
            continue
        if os.path.basename(exe) == "wechat":
            pids.append(int(entry.name))
    return sorted(pids)
