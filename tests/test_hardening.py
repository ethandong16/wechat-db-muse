from __future__ import annotations

import os
import stat
import unittest
from pathlib import Path
from unittest import mock

from wxdump_muse import paths, snapshot, state
from wxdump_muse.cli import _guard_snapshot
from wxdump_muse.keystore import KeyStore
from tests._helpers import TempDirTestCase


class HardeningTest(TempDirTestCase):
    def test_append_inbox_permissions_and_dedupe(self) -> None:
        home = self.tmp / "home"
        home.mkdir()
        env = {
            "HOME": str(home),
            "WXD_HOME": str(home / "workspace" / "wechat-relay"),
            "WXD_INBOX_DIR": str(home / "workspace" / "wechat-inbox"),
        }
        record = {
            "id": "abc123", "chat": "群", "chatType": "group", "sender": "张三",
            "text": "hi", "ts": 1798286400000,
        }
        with mock.patch.dict(os.environ, env):
            result = state.append_inbox([record], "Asia/Shanghai")
            self.assertEqual(result["appended"], 1)
            f = Path(env["WXD_INBOX_DIR"]) / "2026-12-26.jsonl"
            self.assertTrue(f.exists())
            self.assertEqual(stat.S_IMODE(f.stat().st_mode), 0o600)
            self.assertEqual(stat.S_IMODE(f.parent.stat().st_mode), 0o700)
            # second append is deduped by id
            self.assertEqual(state.append_inbox([record], "Asia/Shanghai")["appended"], 0)
            # batch + generic json files are 0600
            batch = state.write_batch(Path(env["WXD_HOME"]) / "state", [record])
            self.assertEqual(stat.S_IMODE(batch.stat().st_mode), 0o600)
            generic = Path(env["WXD_HOME"]) / "state" / "x.json"
            state.save_json(generic, {"a": 1})
            self.assertEqual(stat.S_IMODE(generic.stat().st_mode), 0o600)

    def test_keystore_permissions(self) -> None:
        home = self.tmp / "home2"
        home.mkdir()
        with mock.patch.dict(
            os.environ,
            {"HOME": str(home), "WXD_CONFIG_DIR": str(home / ".config" / "wechat-db-reader")},
        ):
            ks = KeyStore()
            ks.save_passphrase(b"x" * 32)
            self.assertEqual(stat.S_IMODE(ks.dir.stat().st_mode), 0o700)
            self.assertEqual(stat.S_IMODE(ks.passphrase_file.stat().st_mode), 0o600)

    def test_snapshot_signature_ignores_shm_but_not_wal(self) -> None:
        root = self.tmp / "snapdata"
        msg = root / "message"
        msg.mkdir(parents=True)
        (msg / "message_0.db").write_bytes(b"\x00" * 4096)
        (msg / "message_0.db-wal").write_bytes(b"\x00" * 100)
        (msg / "message_0.db-shm").write_bytes(b"\x00" * 100)
        sig1 = snapshot.snapshot_signature(root)
        (msg / "message_0.db-shm").write_bytes(b"\x01" * 200)
        self.assertEqual(sig1, snapshot.snapshot_signature(root))
        (msg / "message_0.db-wal").write_bytes(b"\x01" * 120)
        self.assertNotEqual(sig1, snapshot.snapshot_signature(root))

    def test_guard_snapshot_rejects_live_paths(self) -> None:
        home = self.tmp / "home3"
        home.mkdir()
        with mock.patch.dict(os.environ, {"HOME": str(home), "WXD_HOME": str(home / "ws")}):
            inside = paths.snapshot_root() / "acct" / "db_storage"
            inside.mkdir(parents=True)
            self.assertEqual(_guard_snapshot(inside), inside.resolve())
            live = home / "Documents" / "xwechat_files" / "acct" / "db_storage"
            live.mkdir(parents=True)
            with self.assertRaises(RuntimeError):
                _guard_snapshot(live)


if __name__ == "__main__":
    unittest.main()
