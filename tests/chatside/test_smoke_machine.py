"""The smoke test of the build runs a program built for this machine, also on a Mac.

``chatside/smoke.py`` skips its run checks for a program that cannot run on the machine. It took each Mac program for
such a one, so on a Mac the run checks never ran. It now reads the system and the processor from the program's header
and compares them with the machine's. These tests make the headers of each kind and name the machine through the
functions that ``smoke.py`` reads it from, so a Mac is proved on this machine too; one test runs the smoke test on a
made-up Mac program as if on a Mac, and the run checks start.
"""
from __future__ import annotations

import struct
import sys
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO))

from chatside import smoke as smoke_mod  # noqa: E402


def _elf(machine: int) -> bytes:
    return b"\x7fELF\x02\x01\x01" + b"\x00" * 9 + struct.pack("<HH", 2, machine) + b"\x00" * 40


def _macho(cpu: int) -> bytes:
    return b"\xcf\xfa\xed\xfe" + struct.pack("<III", cpu, 0, 2) + b"\x00" * 40


def _universal(*cpus: int) -> bytes:
    head = b"\xca\xfe\xba\xbe" + struct.pack(">I", len(cpus))
    for at, cpu in enumerate(cpus):
        head += struct.pack(">IIIII", cpu, 0, 4096 * (at + 1), 64, 12)
    return head + b"\x00" * 40


def _pe(machine: int) -> bytes:
    head = bytearray(b"MZ" + b"\x00" * 126)
    head[0x3C:0x40] = struct.pack("<I", 0x80)
    return bytes(head) + b"PE\x00\x00" + struct.pack("<H", machine) + b"\x00" * 40


PROGRAMS = {
    "linux-x64": _elf(0x3E),
    "linux-arm64": _elf(0xB7),
    "darwin-arm64": _macho(0x0100000C),
    "darwin-x64": _macho(0x01000007),
    "darwin-both": _universal(0x01000007, 0x0100000C),
    "windows-x64": _pe(0x8664),
}

# What platform.system() and platform.machine() say on each machine.
MACHINES = {
    "linux-x64": ("Linux", "x86_64"),
    "linux-arm64": ("Linux", "aarch64"),
    "darwin-arm64": ("Darwin", "arm64"),
    "darwin-x64": ("Darwin", "x86_64"),
    "windows-x64": ("Windows", "AMD64"),
}

# The programs that run on each machine; every other one is foreign there.
RUNS = {
    "linux-x64": {"linux-x64"},
    "linux-arm64": {"linux-arm64"},
    "darwin-arm64": {"darwin-arm64", "darwin-both"},
    "darwin-x64": {"darwin-x64", "darwin-both"},
    "windows-x64": {"windows-x64"},
}


def _on(monkeypatch, machine: str) -> None:
    system, processor = MACHINES[machine]
    monkeypatch.setattr("platform.system", lambda: system)
    monkeypatch.setattr("platform.machine", lambda: processor)


@pytest.mark.parametrize("machine", sorted(MACHINES))
def test_a_program_is_foreign_only_on_another_system_or_processor(tmp_path, monkeypatch, machine):
    _on(monkeypatch, machine)
    for name, head in PROGRAMS.items():
        path = tmp_path / name
        path.write_bytes(head)
        assert smoke_mod._is_foreign(str(path)) is (name not in RUNS[machine]), (machine, name)


def test_a_script_and_a_cut_header_are_read_safely(tmp_path, monkeypatch):
    _on(monkeypatch, "darwin-arm64")
    script = tmp_path / "script"
    script.write_bytes(b"#!/bin/sh\n")
    assert smoke_mod._is_foreign(str(script)) is False
    # A header too short to name its processor is compared by its system only.
    for name, (head, want) in {"mac": (b"\xcf\xfa\xed\xfe\x0c", False),
                               "both": (b"\xca\xfe\xba\xbe\x00\x00\x00\x09", False),
                               "win": (b"MZ\x90", True), "elf": (b"\x7fELF", True)}.items():
        path = tmp_path / name
        path.write_bytes(head)
        assert smoke_mod._is_foreign(str(path)) is want, name


def test_this_machines_own_programs_are_not_foreign():
    # The interpreter that runs this test was built for this machine, whatever it is.
    assert smoke_mod._is_foreign(sys.executable) is False
    kind = smoke_mod._program_kind(sys.executable)
    assert kind is not None and smoke_mod._this_machine()[1] in kind[1]


def test_on_a_mac_the_smoke_test_runs_a_mac_program(tmp_path, monkeypatch):
    _on(monkeypatch, "darwin-arm64")
    program = tmp_path / "erpclaw"
    program.write_bytes(PROGRAMS["darwin-arm64"] + b"opencode/erpclaw/0.0.0-made-up/cli" + b"\x00" * 64)
    program.chmod(0o755)
    seen: list[str] = []
    monkeypatch.setattr(smoke_mod, "check_static", lambda path, out: None)

    def stop(*args, **kwargs):
        seen.append("trial")
        raise ValueError("stop here")

    monkeypatch.setattr(smoke_mod.chat_settings, "trial_env", stop)
    code = smoke_mod.main([str(program), "--work", str(tmp_path / "trial")])
    # The run checks started (their first step is the trial folder) instead of being skipped.
    assert seen == ["trial"]
    assert code == 1


def test_on_linux_the_smoke_test_skips_the_run_checks_of_a_mac_program(tmp_path, monkeypatch, capsys):
    _on(monkeypatch, "linux-x64")
    program = tmp_path / "erpclaw"
    program.write_bytes(PROGRAMS["darwin-arm64"])
    program.chmod(0o755)
    monkeypatch.setattr(smoke_mod, "check_static", lambda path, out: None)
    assert smoke_mod.main([str(program)]) == 0
    assert "smoke: PASS (static checks only)" in capsys.readouterr().out
