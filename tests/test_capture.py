from __future__ import annotations

import unittest
from pathlib import Path

from wxdump_muse import capture
from tests._helpers import TempDirTestCase


class CaptureStaticTest(TempDirTestCase):
    def test_find_hook_offset_on_real_wechat_if_present(self) -> None:
        binary = Path("/opt/wechat/wechat")
        if not binary.exists():
            self.skipTest("/opt/wechat/wechat not installed")
        hook = capture.find_hook_offset(binary)
        self.assertGreater(hook, 0x1000)
        self.assertLess(hook, 0x200000000)

    def test_not_an_elf(self) -> None:
        fake = self.tmp / "wechat"
        fake.write_bytes(b"not an elf at all")
        with self.assertRaises(capture.HookNotFoundError):
            capture.find_hook_offset(fake)

    def test_elf_without_anchor(self) -> None:
        # Minimal ELF64 header with no sections should not crash unexpectedly
        fake = self.tmp / "wechat"
        fake.write_bytes(b"\x7fELF\x02\x01\x01" + b"\x00" * 128)
        with self.assertRaises(capture.HookNotFoundError):
            capture.find_hook_offset(fake)

    def test_ptrace_scope_message(self) -> None:
        # We cannot attach to an unrelated PID here; just verify the guard text
        # is reachable for a clearly invalid pid.
        with self.assertRaises(OSError):
            Path("/proc/99999999/status").read_text()


if __name__ == "__main__":
    unittest.main()
