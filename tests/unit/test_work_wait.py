"""The waits: the server start is waited for while it works; a test file's run has one outer limit."""
from __future__ import annotations

import subprocess
import sys
import time
from pathlib import Path

import pytest

from tests.support.work_wait import run_with_outer_limit, wait_while_working

needs_proc = pytest.mark.skipif(not Path("/proc/self/stat").is_file(),
                                reason="the processor time is read from /proc, which this system lacks")


def _alive(pid: int) -> bool:
    """Whether the process runs: one that was ended and not yet reaped (state Z) is gone."""
    try:
        state = Path(f"/proc/{pid}/stat").read_text().rsplit(")", 1)[1].split()[0]
    except OSError:
        return False
    return state != "Z"


def _start(code):
    return subprocess.Popen([sys.executable, "-c", code], stdout=subprocess.DEVNULL)


@needs_proc
def test_a_program_that_works_longer_than_a_window_is_waited_for():
    busy = "import time\nend = time.monotonic() + 7\nwhile time.monotonic() < end:\n    pass"
    proc = _start(busy)
    try:
        assert wait_while_working(proc, lambda: proc.poll() is not None, window=3.0)
    finally:
        proc.kill()
        proc.wait()


@needs_proc
def test_a_program_that_does_nothing_is_given_up_on_within_a_window():
    proc = _start("import time\ntime.sleep(600)")
    try:
        began = time.monotonic()
        assert not wait_while_working(proc, lambda: proc.poll() is not None, window=3.0)
        assert time.monotonic() - began < 15
    finally:
        proc.kill()
        proc.wait()


@needs_proc
def test_a_program_that_works_for_ever_is_given_up_on_at_the_ceiling():
    proc = _start("while True:\n    pass")
    try:
        began = time.monotonic()
        assert not wait_while_working(proc, lambda: proc.poll() is not None, window=3.0, ceiling=6.0)
        assert time.monotonic() - began < 20
    finally:
        proc.kill()
        proc.wait()


def test_a_run_ends_at_the_outer_limit_with_the_running_name_and_its_child_gone(tmp_path):
    pid_file = tmp_path / "child.pid"
    code = ("import subprocess, sys, time\n"
            f"child = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(600)'])\n"
            f"open({str(pid_file)!r}, 'w').write(str(child.pid))\n"
            "print('(pass) first', flush=True)\ntime.sleep(600)")
    began = time.monotonic()
    r = run_with_outer_limit([sys.executable, "-c", code], tmp_path, limit=4.0,
                             running=lambda output: "second after " + output.splitlines()[0])
    assert r.returncode == -9
    assert "ended at the outer limit of 4 s; running: second after (pass) first" in r.stdout
    assert time.monotonic() - began < 20
    child = int(pid_file.read_text())
    deadline = time.monotonic() + 10
    while _alive(child) and time.monotonic() < deadline:
        time.sleep(0.1)
    assert not _alive(child)


def test_a_quiet_run_is_not_ended_before_the_limit(tmp_path):
    code = "import time\ntime.sleep(8)\nprint('done')"
    r = run_with_outer_limit([sys.executable, "-c", code], tmp_path, limit=60.0)
    assert (r.returncode, r.stdout.strip()) == (0, "done")
