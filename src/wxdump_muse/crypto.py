"""SQLCipher 4 primitives used by WeChat 4.x (WCDB).

Page layout (page size 4096, reserve 80 = IV 16 + HMAC 64):

  page 1:  [salt 16][ciphertext 4000][IV 16][HMAC 64]
  page N:  [ciphertext 4016][IV 16][HMAC 64]

Key derivation used by WeChat 4.1+ WCDB:
  enc_key = PBKDF2-HMAC-SHA512(passphrase, per-db salt, 256000, 32)

HMAC validation:
  mac_salt = salt XOR 0x3a (16 bytes)
  mac_key  = PBKDF2-HMAC-SHA512(enc_key, mac_salt, 2, 32)
  HMAC-SHA512(mac_key, page1[16:4032] || LE32(1)) == page1[4032:4096]

This module implements: key derivation, page-1 verification and pure-Python
AES-256-CBC page decryption (no sqlcipher binary needed).  For querying we
prefer sqlcipher3 (see exporter) because it replays WAL frames correctly.
"""
from __future__ import annotations

import hashlib
import hmac as hmac_mod
import struct
from pathlib import Path

from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes

PAGE_SIZE = 4096
SALT_SIZE = 16
KEY_SIZE = 32
IV_SIZE = 16
HMAC_SIZE = 64
RESERVE_SIZE = IV_SIZE + HMAC_SIZE  # 80
SQLITE_HEADER = b"SQLite format 3\x00"
KDF_ITERATIONS = 256000


def derive_key(passphrase: bytes, salt: bytes, iterations: int = KDF_ITERATIONS) -> bytes:
    """Derive the per-database 32-byte AES key (WCDB 4.1+ passphrase mode)."""
    if not isinstance(passphrase, (bytes, bytearray)) or not passphrase:
        raise ValueError("passphrase must be non-empty bytes")
    if len(salt) != SALT_SIZE:
        raise ValueError("salt must be 16 bytes")
    return hashlib.pbkdf2_hmac("sha512", bytes(passphrase), bytes(salt), iterations, dklen=KEY_SIZE)


def derive_mac_key(enc_key: bytes, salt: bytes) -> bytes:
    mac_salt = bytes(b ^ 0x3A for b in salt)
    return hashlib.pbkdf2_hmac("sha512", enc_key, mac_salt, 2, dklen=KEY_SIZE)


def verify_page1(enc_key: bytes, page1: bytes) -> bool:
    """True iff enc_key validates the HMAC stored in page 1."""
    if len(enc_key) != KEY_SIZE or len(page1) != PAGE_SIZE:
        return False
    salt = page1[:SALT_SIZE]
    if salt == SQLITE_HEADER[:SALT_SIZE]:
        return False  # plaintext SQLite, not an encrypted DB
    mac_key = derive_mac_key(enc_key, salt)
    stored = page1[PAGE_SIZE - HMAC_SIZE:]
    mac = hmac_mod.new(mac_key, page1[SALT_SIZE:PAGE_SIZE - RESERVE_SIZE + IV_SIZE], hashlib.sha512)
    mac.update(struct.pack("<I", 1))
    return hmac_mod.compare_digest(mac.digest(), stored)


def is_plain_sqlite(page1: bytes) -> bool:
    return page1[:16] == SQLITE_HEADER


def is_encrypted_db(path: Path) -> bool:
    try:
        with open(path, "rb") as fh:
            head = fh.read(16)
    except OSError:
        return False
    return len(head) == 16 and head != SQLITE_HEADER


def read_salt(path: Path) -> bytes:
    with open(path, "rb") as fh:
        page1 = fh.read(PAGE_SIZE)
    if len(page1) < PAGE_SIZE or is_plain_sqlite(page1):
        raise ValueError(f"{path}: not an encrypted SQLCipher4 database")
    return page1[:SALT_SIZE]


def decrypt_page(enc_key: bytes, page: bytes, page_no: int) -> bytes:
    """Decrypt one 4096-byte SQLCipher page to a plaintext SQLite page."""
    if len(enc_key) != KEY_SIZE:
        raise ValueError("enc_key must be 32 bytes")
    if len(page) != PAGE_SIZE:
        raise ValueError("page must be 4096 bytes")
    iv = page[PAGE_SIZE - RESERVE_SIZE:PAGE_SIZE - RESERVE_SIZE + IV_SIZE]
    cipher = Cipher(algorithms.AES(enc_key), modes.CBC(iv)).decryptor()
    if page_no == 1:
        plain = cipher.update(page[SALT_SIZE:PAGE_SIZE - RESERVE_SIZE]) + cipher.finalize()
        return SQLITE_HEADER + plain + b"\x00" * RESERVE_SIZE
    plain = cipher.update(page[:PAGE_SIZE - RESERVE_SIZE]) + cipher.finalize()
    return plain + b"\x00" * RESERVE_SIZE


def decrypt_database(src: Path, dst: Path, enc_key: bytes) -> int:
    """Pure-Python page decrypt of the main DB file (does NOT replay WAL).

    Returns the number of pages written.  For WAL-consistent plaintext prefer
    ``export_plain_database()`` (sqlcipher3).
    """
    size = src.stat().st_size
    if size < PAGE_SIZE:
        raise ValueError(f"{src}: file smaller than one page")
    with open(src, "rb") as fh:
        page1 = fh.read(PAGE_SIZE)
    if not verify_page1(enc_key, page1):
        raise ValueError("key does not validate page 1 HMAC")
    total_pages = (size + PAGE_SIZE - 1) // PAGE_SIZE
    dst.parent.mkdir(parents=True, exist_ok=True)
    written = 0
    with open(src, "rb") as fin, open(dst, "wb") as fout:
        for page_no in range(1, total_pages + 1):
            page = fin.read(PAGE_SIZE)
            if not page:
                break
            if len(page) < PAGE_SIZE:
                page += b"\x00" * (PAGE_SIZE - len(page))
            fout.write(decrypt_page(enc_key, page, page_no))
            written += 1
    return written
