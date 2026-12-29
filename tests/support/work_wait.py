"""Waiting for a program, not by a fixed number of seconds for each step of its work.

What a program takes to start, to stop or to run its tests is processor work, and the time that takes grows with
the load of the machine. A program that has to start is waited for as long as it is working (`wait_while_working`):
its processor time (with its child programs') is read each window, and a program that gained less than a third of a
tick for each second of the window is idle and is given up on, however loaded the machine is (a program that is
scheduled slowly still gains ticks; an idle one gains about one in ten seconds); nothing is waited for longer than a
ceiling either. Where /proc is not there, a fixed limit applies. A run of a whole test file has one outer limit and
no idle window (`run_with_outer_limit`), and names the test that was running when the limit ended it.
"""
from __future__ import annotations

import os
import signal
import subprocess
import tempfile
import time
from pathlib import Path

TICKS_PER_SECOND_LEAST = 1 / 3


def _stat(pid: int) -> tuple[int, int] | None:
    """(parent, processor ticks) of a process, or None where it is gone or /proc is not there."""
    try:
        fields = Path(f"/proc/{pid}/stat").read_text().rsplit(")", 1)[1].split()
        return int(fields[1]), int(fields[11]) + int(fields[12])
    except (OSError, IndexError, ValueError):
        return None


def cpu_ticks(pid: int) -> int | None:
    root = _stat(pid)
    if root is None:
        return None
    children: dict[int, list[int]] = {}
    for entry in Path("/proc").iterdir():
        if entry.name.isdigit():
            row = _stat(int(entry.name))
            if row is not None:
                children.setdefault(row[0], []).append(int(entry.name))
    total, todo = 0, [pid]
    while todo:
        current = todo.pop()
        row = _stat(current)
        if row is not None:
            total += row[1]
        todo.extend(children.get(current, []))
    return total


def wait_while_working(proc: subprocess.Popen, done, window: float = 20.0, ceiling: float = 900.0,
                       fallback: float = 120.0) -> bool:
    """Wait until done() is true, while the program is working; False when it has exited without done() being true,
    has been idle for a window, or has gone on for `ceiling` seconds (`fallback` seconds without /proc)."""
    began = mark = time.monotonic()
    last = cpu_ticks(proc.pid)
    while not done():
        if proc.poll() is not None:
            return done()
        now = time.monotonic()
        if last is None:
            if now - began > fallback:
                return False
        elif now - began > ceiling:
            return False
        elif now - mark >= window:
            ticks = cpu_ticks(proc.pid)
            if ticks is None or ticks - last < window * TICKS_PER_SECOND_LEAST:
                return done()
            last, mark = ticks, now
        time.sleep(0.1)
    return True


def stop_tree(proc: subprocess.Popen) -> None:
    """End a program this run started, with the programs it started (its own process group)."""
    try:
        os.killpg(proc.pid, signal.SIGKILL)
    except OSError:
        pass
    proc.wait()


def run_with_outer_limit(argv: list[str], cwd: Path, env: dict | None = None, limit: float = 1800.0,
                         running=None) -> subprocess.CompletedProcess:
    """Run a program to its end with one outer limit of `limit` seconds and no other limit. At the limit the program
    and the programs it started are ended, the return code is -9, and the output ends with a line that says so and
    names what was running: `running(output)` gives that name (a test's title), or None."""
    with tempfile.TemporaryFile("w+") as out:
        proc = subprocess.Popen(argv, cwd=cwd, env=env, stdout=out, stderr=subprocess.STDOUT, text=True,
                                start_new_session=True)
        timed_out = False
        try:
            proc.wait(timeout=limit)
        except subprocess.TimeoutExpired:
            timed_out = True
            stop_tree(proc)
        finally:
            if proc.poll() is None:
                stop_tree(proc)
        out.seek(0)
        text = out.read()
    if timed_out:
        name = running(text) if running is not None else None
        text += f"\n[ended at the outer limit of {limit:.0f} s; running: {name or 'unknown'}]"
        return subprocess.CompletedProcess(argv, -9, text, "")
    return subprocess.CompletedProcess(argv, proc.returncode, text, "")
