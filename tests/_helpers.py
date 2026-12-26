"""Shared fixtures for wxdump-muse tests."""
from __future__ import annotations

import os
import shutil
import sqlite3
import tempfile
import unittest
from pathlib import Path

from sqlcipher3 import dbapi2 as sqlcipher

from wxdump_muse import crypto


def make_encrypted_db(path: Path, passphrase: str, script: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlcipher.connect(str(path))
    try:
        conn.execute(f"PRAGMA key = '{passphrase}'")
        conn.execute("PRAGMA cipher_compatibility = 4")
        conn.executescript(script)
        conn.commit()
    finally:
        conn.close()


def key_for_file(path: Path, passphrase: str) -> bytes:
    salt = crypto.read_salt(path)
    return crypto.derive_key(passphrase.encode(), salt)


class TempDirTestCase(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = Path(tempfile.mkdtemp(prefix="wxd-test-"))
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)
