from __future__ import annotations

import os
import time
import unittest
from pathlib import Path

from wxdump_muse import discover, snapshot
from tests._helpers import TempDirTestCase


class DiscoverSnapshotTest(TempDirTestCase):
    def _make_fake_root(self) -> Path:
        root = self.tmp / "xwechat_files"
        acc = root / "wxid_abc123_6225"
        msg = acc / "db_storage" / "message"
        contact = acc / "db_storage" / "contact"
        msg.mkdir(parents=True)
        contact.mkdir(parents=True)
        (msg / "message_0.db").write_bytes(b"\x00" * 8192)
        (msg / "message_0.db-wal").write_bytes(b"\x00" * 1024)
        (msg / "message_fts.db").write_bytes(b"not a message shard")
        (contact / "contact.db").write_bytes(b"\x00" * 8192)
        return root

    def test_find_account_and_wxid(self) -> None:
        root = self._make_fake_root()
        account = discover.find_account(data_root=root)
        self.assertEqual(account.name, "wxid_abc123_6225")
        self.assertEqual(account.wxid, "wxid_abc123")
        self.assertEqual(account.db_storage, root / "wxid_abc123_6225" / "db_storage")
        self.assertEqual([p.name for p in snapshot.message_db_files(account.db_storage)], ["message_0.db"])
        self.assertEqual(len(snapshot.all_encrypted_dbs(account.db_storage)), 2)

    def test_account_override(self) -> None:
        root = self._make_fake_root()
        other = root / "wxid_zzz_1111" / "db_storage" / "message"
        other.mkdir(parents=True)
        (other / "message_0.db").write_bytes(b"\x00" * 4096)
        self.assertEqual(discover.find_account(data_root=root, account="wxid_zzz").name, "wxid_zzz_1111")
        with self.assertRaises(discover.DiscoveryError):
            discover.find_account(data_root=root, account="nope")

    def test_snapshot_copies_and_signature(self) -> None:
        root = self._make_fake_root()
        account = discover.find_account(data_root=root)
        snap = snapshot.snapshot_account(account, self.tmp / "snapshots")
        self.assertTrue((snap / "db_storage" / "message" / "message_0.db").exists())
        self.assertTrue((snap / "db_storage" / "message" / "message_0.db-wal").exists())
        sig1 = snapshot.snapshot_signature(snap / "db_storage")
        sig_live = snapshot.snapshot_signature(account.db_storage)
        self.assertEqual(sig1, sig_live)
        # modifying the live shard changes the signature
        time.sleep(1.1)
        (account.db_storage / "message" / "message_0.db-wal").write_bytes(b"\x01" * 2048)
        sig2 = snapshot.snapshot_signature(account.db_storage)
        self.assertNotEqual(sig1, sig2)

    def test_snapshot_signature_ignores_unrelated_files(self) -> None:
        root = self._make_fake_root()
        account = discover.find_account(data_root=root)
        sig1 = snapshot.snapshot_signature(account.db_storage)
        (account.db_storage / "contact" / "contact.db-wal").write_bytes(b"\x02" * 512)
        sig2 = snapshot.snapshot_signature(account.db_storage)
        self.assertEqual(sig1, sig2)

    def test_discover_live_machine(self) -> None:
        """Opt-in test against the real machine's WeChat data (set WXD_LIVE_TEST=1)."""
        import os
        if os.environ.get("WXD_LIVE_TEST") != "1":
            self.skipTest("set WXD_LIVE_TEST=1 to test against real WeChat data on this machine")
        try:
            account = discover.find_account()
        except discover.DiscoveryError:
            self.skipTest("no WeChat data on this machine")
        self.assertTrue(account.db_storage.is_dir())


if __name__ == "__main__":
    unittest.main()
