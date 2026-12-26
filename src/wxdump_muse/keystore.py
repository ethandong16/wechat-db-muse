"""Cache the WeChat WCDB passphrase and derived per-database keys.

Files (directory mode 0700, files mode 0600):
  ~/.config/wechat-db-reader/passphrase.json  {"passphrase_hex": ..., "captured_at": ...}
  ~/.config/wechat-db-reader/keys.json        {"keys": {salt_hex: enc_key_hex}}
"""
from __future__ import annotations

import json
import os
import time
from pathlib import Path

from . import crypto, paths


def _write_private(path: Path, data: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    try:
        os.write(fd, data.encode("utf-8"))
    finally:
        os.close(fd)
    os.replace(tmp, path)
    try:
        os.chmod(path, 0o600)
    except OSError:
        pass
    paths.chown_to_sudo_user(path)


class KeyStore:
    def __init__(self, directory: Path | None = None):
        self.dir = paths.ensure_private_dir(directory or paths.config_dir())
        self.passphrase_file = self.dir / "passphrase.json"
        self.keys_file = self.dir / "keys.json"
        self._passphrase: bytes | None = None
        self._loaded_passphrase = False
        self._keys: dict[str, str] = self._load_keys()

    # ------------------------------------------------------------------ passphrase
    def load_passphrase(self) -> bytes | None:
        if self._loaded_passphrase:
            return self._passphrase
        self._loaded_passphrase = True
        if not self.passphrase_file.exists():
            self._passphrase = None
            return None
        try:
            data = json.loads(self.passphrase_file.read_text(encoding="utf-8"))
            self._passphrase = bytes.fromhex(data["passphrase_hex"])
        except (OSError, ValueError, KeyError, json.JSONDecodeError):
            self._passphrase = None
        return self._passphrase

    def save_passphrase(self, passphrase: bytes, meta: dict | None = None) -> None:
        payload = {"passphrase_hex": passphrase.hex(), "captured_at": int(time.time())}
        if meta:
            payload.update(meta)
        _write_private(self.passphrase_file, json.dumps(payload, ensure_ascii=False, indent=2))
        self._passphrase = passphrase
        self._loaded_passphrase = True

    # ------------------------------------------------------------------ key cache
    def _load_keys(self) -> dict[str, str]:
        if not self.keys_file.exists():
            return {}
        try:
            data = json.loads(self.keys_file.read_text(encoding="utf-8"))
            keys = data.get("keys", {})
            return {str(k): str(v) for k, v in keys.items() if isinstance(k, str)}
        except (OSError, ValueError, json.JSONDecodeError):
            return {}

    def _save_keys(self) -> None:
        _write_private(self.keys_file, json.dumps({"keys": self._keys}, ensure_ascii=False, indent=2))
        try:
            os.chmod(self.keys_file, 0o600)
        except OSError:
            pass

    def key_for_db(self, db_path: Path, passphrase: bytes | None = None) -> bytes | None:
        """Return the 32-byte AES key for one DB, or None if unavailable/invalid.

        Validates page 1's HMAC on every lookup; stale cached keys are replaced
        when the DB salt changed (WeChat re-keyed it).
        """
        try:
            with open(db_path, "rb") as fh:
                page1 = fh.read(crypto.PAGE_SIZE)
        except OSError:
            return None
        if len(page1) != crypto.PAGE_SIZE or crypto.is_plain_sqlite(page1):
            return None
        salt_hex = page1[:crypto.SALT_SIZE].hex()

        cached_hex = self._keys.get(salt_hex)
        if cached_hex:
            try:
                cached = bytes.fromhex(cached_hex)
                if crypto.verify_page1(cached, page1):
                    return cached
            except ValueError:
                pass
            self._keys.pop(salt_hex, None)

        phrase = passphrase if passphrase is not None else self.load_passphrase()
        if not phrase:
            return None
        key = crypto.derive_key(phrase, page1[:crypto.SALT_SIZE])
        if not crypto.verify_page1(key, page1):
            return None
        self._keys[salt_hex] = key.hex()
        self._save_keys()
        return key

    def validate_passphrase(self, passphrase: bytes, db_paths: list[Path]) -> dict:
        """Derive + HMAC-check every DB. Returns counts and derived keys in memory."""
        valid = 0
        invalid = 0
        errors: list[str] = []
        for path in db_paths:
            try:
                key = self.key_for_db(path, passphrase)
            except Exception as exc:  # noqa: BLE001 - report per-file failure
                key = None
                errors.append(f"{path.name}: {exc}")
            if key is None:
                invalid += 1
            else:
                valid += 1
        return {"valid": valid, "invalid": invalid, "errors": errors[:5]}
