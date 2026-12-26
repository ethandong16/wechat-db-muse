from __future__ import annotations

import hashlib
import sqlite3
import struct
import unittest
from pathlib import Path

from sqlcipher3 import dbapi2 as sqlcipher

from wxdump_muse import crypto, exporter
from tests._helpers import TempDirTestCase, key_for_file, make_encrypted_db

PASS = "test-passphrase"


class CryptoTest(TempDirTestCase):
    def _make_db(self, path: Path, wal: bool = False) -> None:
        conn = sqlcipher.connect(str(path))
        try:
            conn.execute(f"PRAGMA key = '{PASS}'")
            conn.execute("PRAGMA cipher_compatibility = 4")
            conn.execute(f"PRAGMA journal_mode = {'WAL' if wal else 'DELETE'}")
            conn.execute("CREATE TABLE t (a INTEGER, b TEXT)")
            conn.execute("INSERT INTO t VALUES (1, 'hello')")
            conn.execute("INSERT INTO t VALUES (2, '世界')")
            conn.commit()
        finally:
            conn.close()

    def test_derive_and_verify_hmac(self) -> None:
        db = self.tmp / "a.db"
        self._make_db(db)
        self.assertTrue(crypto.is_encrypted_db(db))
        salt = crypto.read_salt(db)
        key = crypto.derive_key(PASS.encode(), salt)
        page1 = db.read_bytes()[:4096]
        self.assertTrue(crypto.verify_page1(key, page1))
        # wrong key fails
        self.assertFalse(crypto.verify_page1(bytes(32), page1))
        self.assertFalse(crypto.verify_page1(crypto.derive_key(b"other", salt), page1))
        # plaintext sqlite is not accepted as an encrypted DB
        self.assertTrue(crypto.is_plain_sqlite(b"SQLite format 3\x00" + b"\x00" * 16))

    def test_pure_python_decrypt_roundtrip(self) -> None:
        db = self.tmp / "a.db"
        self._make_db(db)
        key = key_for_file(db, PASS)
        out = self.tmp / "a-plain.db"
        pages = crypto.decrypt_database(db, out, key)
        self.assertGreater(pages, 1)
        self.assertEqual(out.read_bytes()[:16], b"SQLite format 3\x00")
        conn = sqlite3.connect(str(out))
        try:
            self.assertEqual(conn.execute("PRAGMA integrity_check").fetchone()[0], "ok")
            rows = conn.execute("SELECT a, b FROM t ORDER BY a").fetchall()
        finally:
            conn.close()
        self.assertEqual(rows, [(1, "hello"), (2, "世界")])

    def test_wrong_key_rejected_by_decrypt(self) -> None:
        db = self.tmp / "a.db"
        self._make_db(db)
        with self.assertRaises(ValueError):
            crypto.decrypt_database(db, self.tmp / "bad.db", bytes(32))

    def test_snapshot_replays_wal_frames(self) -> None:
        """A live WAL snapshot (main db + -wal + -shm) queried with sqlcipher3
        and exported to plaintext must contain rows that only exist in WAL."""
        db = self.tmp / "wal.db"
        conn = sqlcipher.connect(str(db))
        try:
            conn.execute(f"PRAGMA key = '{PASS}'")
            conn.execute("PRAGMA cipher_compatibility = 4")
            conn.execute("PRAGMA journal_mode = WAL")
            conn.execute("CREATE TABLE t (a INTEGER, b TEXT)")
            conn.execute("INSERT INTO t VALUES (1, 'in-wal')")
            conn.commit()
            wal = Path(str(db) + "-wal")
            self.assertTrue(wal.exists() and wal.stat().st_size > 0)
            snap = self.tmp / "snap.db"
            snap.write_bytes(db.read_bytes())
            Path(str(snap) + "-wal").write_bytes(wal.read_bytes())
            shm = Path(str(db) + "-shm")
            if shm.exists():
                Path(str(snap) + "-shm").write_bytes(shm.read_bytes())
        finally:
            conn.close()
        # WAL-only row must survive via snapshot
        key = key_for_file(snap, PASS)
        plain = self.tmp / "snap-plain.db"
        exporter.export_plain_database(snap, key, plain)
        check = sqlite3.connect(str(plain))
        try:
            rows = check.execute("SELECT b FROM t").fetchall()
        finally:
            check.close()
        self.assertEqual(rows, [("in-wal",)])

    def test_export_plain_database(self) -> None:
        db = self.tmp / "a.db"
        self._make_db(db)
        key = key_for_file(db, PASS)
        plain = self.tmp / "plain.db"
        exporter.export_plain_database(db, key, plain)
        conn = sqlite3.connect(str(plain))
        try:
            self.assertEqual(conn.execute("SELECT COUNT(*) FROM t").fetchone()[0], 2)
        finally:
            conn.close()

    def test_derive_key_lengths(self) -> None:
        key = crypto.derive_key(b"secret", b"0" * 16, iterations=10)
        self.assertEqual(len(key), 32)
        with self.assertRaises(ValueError):
            crypto.derive_key(b"", b"0" * 16)
        with self.assertRaises(ValueError):
            crypto.derive_key(b"x", b"short")


if __name__ == "__main__":
    unittest.main()
