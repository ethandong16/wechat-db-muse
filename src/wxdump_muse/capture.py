"""One-time passphrase capture from a running WeChat 4.1+ process (Linux x86-64).

Why this is needed
------------------
WeChat 4.1+ derives every SQLCipher key from a single 32-byte passphrase that is
computed at login and kept only in process memory.  Nothing on disk allows an
offline decrypt.  This module reads that passphrase once using a GDB hardware/
software breakpoint at the WCDB cipher-config function (found by ELF static
analysis, so it survives minor WeChat updates), then detaches immediately.
It does not modify WeChat behaviour, inject code, or touch network traffic.

After capture, all routine syncs only read database files.

Approach follows the MIT-licensed public tools:
  - TANGandXUE/wcdb-key-tool (Linux ELF analysis + GDB script)
  - boujuan/extract-wechat-messages-linux (ELF xref method, MIT)
"""
from __future__ import annotations

import os
import re
import shutil
import struct
import subprocess
import tempfile
import textwrap
from pathlib import Path

from .discover import find_wechat_binary, find_wechat_pids

WCDB_ANCHOR = b"com.Tencent.WCDB.Config.Cipher"
LEA_RSI = b"\x48\x8D\x35"   # lea rsi, [rip+disp32]
LEA_RDI = b"\x48\x8D\x3D"   # lea rdi, [rip+disp32]
FUNC_HEAD = b"\x55\x41\x57"  # push rbp; push r15


class CaptureError(RuntimeError):
    pass


class HookNotFoundError(CaptureError):
    pass


# ---------------------------------------------------------------------------
# ELF static analysis
# ---------------------------------------------------------------------------


def _elf_sections(path: Path) -> dict[str, tuple[int, bytes]]:
    data = path.read_bytes()
    if data[:4] != b"\x7fELF" or data[4] != 2 or data[5] != 1:
        raise HookNotFoundError(f"{path}: not a little-endian ELF64 binary")
    if len(data) < 64:
        raise HookNotFoundError(f"{path}: truncated ELF header")
    e_shoff, = struct.unpack_from("<Q", data, 0x28)
    e_shentsize, e_shnum, e_shstrndx = struct.unpack_from("<HHH", data, 0x3A)
    if e_shnum == 0 or e_shstrndx >= e_shnum or e_shoff == 0:
        raise HookNotFoundError(f"{path}: missing section headers")
    if e_shoff + e_shnum * e_shentsize > len(data):
        raise HookNotFoundError(f"{path}: section headers out of range")
    headers = []
    for i in range(e_shnum):
        off = e_shoff + i * e_shentsize
        headers.append(struct.unpack_from("<IIQQQQ", data, off))
    shstr_off = headers[e_shstrndx][4]
    out: dict[str, tuple[int, bytes]] = {}
    for name, _type, _flags, addr, offset, size in headers:
        end = data.index(b"\0", shstr_off + name)
        sname = data[shstr_off + name:end].decode("ascii", "replace")
        if sname in (".rodata", ".text"):
            out[sname] = (addr, data[offset:offset + size])
    if ".rodata" not in out or ".text" not in out:
        raise HookNotFoundError(f"{path}: missing .rodata/.text sections")
    return out


def _rip_relative_refs(text: bytes, text_va: int, opcode: bytes, target_va: int) -> list[int]:
    hits: list[int] = []
    pos = 0
    n = len(text) - 6
    while True:
        off = text.find(opcode, pos)
        if off == -1 or off > n:
            break
        disp, = struct.unpack_from("<i", text, off + 3)
        if text_va + off + 7 + disp == target_va:
            hits.append(off)
        pos = off + 1
    return hits


def find_hook_offset(binary: Path) -> int:
    """Return the virtual address (relative to image base) of the WCDB
    cipher-config function consumed at login.

    Chain: anchor string -> lea rsi in caller -> anon config struct in .text ->
           lea rsi xref -> walk back to function prologue.
    """
    sections = _elf_sections(Path(binary))
    rodata_va, rodata = sections[".rodata"]
    text_va, text = sections[".text"]

    candidates: list[int] = []
    pos = 0
    while True:
        ao = rodata.find(WCDB_ANCHOR, pos)
        if ao == -1:
            break
        pos = ao + 1
        anchor_va = rodata_va + ao
        for f1 in _rip_relative_refs(text, text_va, LEA_RSI, anchor_va):
            if f1 < 7 or text[f1 - 7:f1 - 4] != LEA_RDI:
                continue
            unk_disp, = struct.unpack_from("<i", text, f1 - 4)
            unk_va = text_va + f1 + unk_disp
            for f2 in _rip_relative_refs(text, text_va, LEA_RSI, unk_va):
                for c in range(f2, max(0, f2 - 0x500) - 1, -1):
                    if text[c:c + 3] == FUNC_HEAD:
                        va = text_va + c
                        if va not in candidates:
                            candidates.append(va)
                        break
    if not candidates:
        raise HookNotFoundError(
            f"{binary}: WCDB cipher-config function not found (anchor xref chain failed). "
            "WeChat version may be unsupported."
        )
    return sorted(candidates)[0]


# ---------------------------------------------------------------------------
# ptrace / GDB capture
# ---------------------------------------------------------------------------


def _read_ptrace_scope() -> int:
    try:
        return int(Path("/proc/sys/kernel/yama/ptrace_scope").read_text().strip())
    except (OSError, ValueError):
        return -1


def _check_attach_permission(pid: int) -> None:
    status = Path(f"/proc/{pid}/status")
    try:
        for line in status.read_text().splitlines():
            if line.startswith("TracerPid:"):
                tracer = int(line.split(":", 1)[1].strip())
                if tracer not in (0,):
                    raise CaptureError(f"WeChat (pid {pid}) is already traced by pid {tracer}")
    except OSError as exc:
        raise CaptureError(f"cannot read {status}: {exc}") from exc

    scope = _read_ptrace_scope()
    if os.geteuid() != 0 and scope > 0:
        raise CaptureError(
            f"ptrace_scope={scope}: attaching to WeChat needs root (or CAP_SYS_PTRACE). "
            "Run with sudo:  sudo -E wxdump-muse capture-key\n"
            "or temporarily allow ptrace for your user:  sudo sysctl -w kernel.yama.ptrace_scope=0\n"
            "Alternatively launch WeChat as your own child under the tracer."
        )


def find_runtime_base(pid: int, binary_path: Path) -> int:
    maps = Path(f"/proc/{pid}/maps").read_text(encoding="utf-8")
    name = binary_path.name
    fallback: int | None = None
    for line in maps.splitlines():
        parts = line.split()
        if len(parts) < 6 or not parts[5].endswith("/" + name):
            continue
        start = int(parts[0].split("-")[0], 16)
        if "r" in parts[1] and "x" in parts[1]:
            return start
        if fallback is None:
            fallback = start
    if fallback is not None:
        return fallback
    raise CaptureError(f"could not find the memory mapping of {name} in /proc/{pid}/maps")


_GDB_SCRIPT = textwrap.dedent(
    """\
    set pagination off
    set confirm off
    attach {pid}
    python
    import gdb

    class CaptureBreakpoint(gdb.Breakpoint):
        def stop(self):
            try:
                rsi = int(gdb.parse_and_eval("$rsi"))
                rdx = int(gdb.parse_and_eval("$rdx"))
                # layout A: rsi = passphrase ptr, rdx = length 32
                if rsi and rdx == 32:
                    raw = gdb.selected_inferior().read_memory(rsi, 32).tobytes()
                    print("WECHAT_PASSPHRASE=" + raw.hex())
                    gdb.execute("detach")
                    gdb.execute("quit")
                    return True
                # layout B: rsi points to a struct { ..., u64 ptr at +8, u64 size at +16 }
                if rsi:
                    import struct as _struct
                    try:
                        size_val = int(gdb.parse_and_eval("*(unsigned long long*)($rsi+16)"))
                        if size_val == 32:
                            key_ptr = int(gdb.parse_and_eval("*(unsigned long long*)($rsi+8)"))
                            if key_ptr:
                                raw = gdb.selected_inferior().read_memory(key_ptr, 32).tobytes()
                                print("WECHAT_PASSPHRASE=" + raw.hex())
                                gdb.execute("detach")
                                gdb.execute("quit")
                                return True
                    except Exception:
                        pass
            except Exception as exc:
                print("CAPTURE_ERROR=" + str(exc))
            return False

    CaptureBreakpoint("*{breakpoint_addr:#x}")
    end
    continue
    quit
    """
)


def _resume_if_stopped(pid: int) -> bool:
    """After killing the tracer, make sure WeChat isn't left in T state."""
    import signal
    import time

    for _ in range(10):
        try:
            status = Path(f"/proc/{pid}/status").read_text()
        except OSError:
            return False
        state = ""
        tracer = 0
        for line in status.splitlines():
            if line.startswith("State:"):
                state = line.split(":", 1)[1].strip()[:1]
            elif line.startswith("TracerPid:"):
                try:
                    tracer = int(line.split(":", 1)[1].strip() or 0)
                except ValueError:
                    tracer = 0
        if tracer == 0:
            if state in ("T", "t"):
                try:
                    os.kill(pid, signal.SIGCONT)
                    return True
                except OSError:
                    return False
            return False
        time.sleep(0.2)
    return False


def capture_passphrase(pid: int, binary_path: Path, hook_offset: int, timeout: int = 180) -> bytes:
    """Attach GDB, wait for the WCDB KDF call at login, read the passphrase.

    The user must log out / log back in (or restart the client and press the
    login button) during the wait window so the passphrase derivation runs.
    """
    if shutil.which("gdb") is None:
        raise CaptureError("gdb not found; install it first (apt install gdb)")
    _check_attach_permission(pid)
    base = find_runtime_base(pid, binary_path)
    breakpoint_addr = base + hook_offset

    with tempfile.TemporaryDirectory(prefix="wxd-capture-") as tmp:
        script = Path(tmp) / "capture.gdb"
        script.write_text(
            _GDB_SCRIPT.format(pid=pid, breakpoint_addr=breakpoint_addr), encoding="utf-8"
        )
        proc = subprocess.Popen(
            ["gdb", "-q", "--nx", "-batch", "-x", str(script)],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
        )
        try:
            stdout, stderr = proc.communicate(timeout=timeout)
        except subprocess.TimeoutExpired as exc:
            proc.kill()
            try:
                proc.communicate(timeout=5)
            except subprocess.TimeoutExpired:
                pass
            resumed = _resume_if_stopped(pid)
            raise CaptureError(
                f"timed out after {timeout}s waiting for the passphrase derivation. "
                "Make sure WeChat was logged out and logged back in during capture. "
                f"({'WeChat was stopped by the tracer and has been resumed' if resumed else 'WeChat was not left stopped'})"
            ) from exc

    combined = (stdout or "") + "\n" + (stderr or "")
    match = re.search(r"WECHAT_PASSPHRASE=([0-9a-fA-F]{64})", combined)
    if match:
        return bytes.fromhex(match.group(1).lower())

    if "Operation not permitted" in combined or "ptrace" in combined.lower():
        raise CaptureError(
            "gdb could not attach (ptrace denied). Run with sudo, or set kernel.yama.ptrace_scope=0."
        )
    err = re.search(r"CAPTURE_ERROR=(.*)", combined)
    if err:
        raise CaptureError(f"capture error: {err.group(1).strip()}")
    snippet = "\n".join(combined.strip().splitlines()[-8:])
    raise CaptureError(
        "no passphrase captured; the WCDB KDF breakpoint never fired. "
        "Log out of WeChat and log back in while capture is waiting.\n"
        f"gdb tail:\n{snippet}"
    )


def capture_for_running_wechat(timeout: int = 180) -> tuple[bytes, dict]:
    """Discover pid/binary, find hook, capture. Returns (passphrase, info)."""
    pids = find_wechat_pids()
    if not pids:
        raise CaptureError("WeChat is not running (no /proc/<pid>/exe ending in /wechat)")
    pid = pids[0]
    binary = find_wechat_binary()
    if binary is None:
        raise CaptureError("WeChat binary not found (/opt/wechat/wechat or on PATH)")
    hook = find_hook_offset(binary)
    passphrase = capture_passphrase(pid, binary, hook, timeout=timeout)
    return passphrase, {"pid": pid, "binary": str(binary), "hook_offset": hex(hook)}
