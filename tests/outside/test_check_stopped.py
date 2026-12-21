"""A terminate signal during the app check drops the private copy of the books and its role.

Each case runs the check's copy handling in its own process on the real server,
with the app's process stood in for, and ends it with the signal.
"""
from __future__ import annotations

import os
import signal
import subprocess
import sys
import threading
from pathlib import Path

import pytest
from sqlalchemy import text

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "admission"))

from approved import engine_url

from erpclaw_core import admission
from erpclaw_core.restore_upgrade import TrialCopy

pytestmark = pytest.mark.postgres_only(reason="outside apps")

_SCRIPT = """
import os, signal, sys, time
from erpclaw_core import admission
from erpclaw_core.restore_upgrade import TrialCopy

url, when = sys.stdin.read().split()
make, drop = TrialCopy._make_role, TrialCopy.drop

def stop():
    os.kill(os.getpid(), signal.SIGTERM)

def made(copy):
    login = make(copy)
    print(copy.name, copy.role, flush=True)
    if when == "making":
        stop()
    return login

def dropping(copy):
    if when == "dropping":
        stop()
    return drop(copy)

def talk(request, *, copy, timeout, say):
    if when == "running":
        stop()
        time.sleep(60)
    return admission._ChildRun(None, "stood in", False, "")

TrialCopy._make_role, TrialCopy.drop, admission._talk_to_child = made, dropping, talk
admission._run_check_child({}, server_url=url, digest="d" * 64, timeout=60, say=lambda line: None)
print("went on", flush=True)
"""


def _left(engine, name: str, role: str) -> list[str]:
    base = name.removesuffix("_b")
    with engine.connect() as conn:
        found = list(conn.execute(text("SELECT datname FROM pg_database WHERE datname IN (:a, :b)"),
                                  {"a": base, "b": base + "_b"}).scalars())
        return found + list(conn.execute(text("SELECT rolname FROM pg_roles WHERE rolname = :r"),
                                         {"r": role}).scalars())


@pytest.mark.parametrize("when", ["making", "running", "dropping"])
def test_a_terminate_signal_drops_the_copy_and_its_role(engine, when):
    done = subprocess.run([sys.executable, "-c", _SCRIPT], input=f"{engine_url(engine)} {when}",
                          capture_output=True, text=True, timeout=300)
    said = done.stdout.split()
    assert len(said) >= 2, f"no copy was made (exit {done.returncode})"
    name, role = said[0], said[1]
    left = _left(engine, name, role)
    try:
        assert left == []
        assert done.returncode == -signal.SIGTERM
        assert "went on" not in done.stdout
    finally:
        if left:
            from erpclaw_core.backup import clean_staging

            for found in left:
                if found != role:
                    clean_staging(found, engine_url(engine))


def _run_once(engine, monkeypatch, seen: list) -> None:
    def talk(request, *, copy, timeout, say):
        seen.append(signal.getsignal(signal.SIGTERM))
        return admission._ChildRun(None, "stood in", False, "")

    monkeypatch.setattr(admission, "_talk_to_child", talk)
    run = admission._run_check_child({}, server_url=engine_url(engine), digest="d" * 64, timeout=60,
                                     say=lambda line: None)
    assert run.words == "stood in" and run.note == ""


def test_the_signal_is_handled_only_during_the_check(engine, monkeypatch):
    def mine(signum, frame):
        pass

    previous = signal.signal(signal.SIGTERM, mine)
    try:
        seen: list = []
        _run_once(engine, monkeypatch, seen)
        assert seen[0] is not mine and signal.getsignal(signal.SIGTERM) is mine

        signal.signal(signal.SIGTERM, signal.SIG_IGN)  # a process that ignores the signal goes on ignoring it
        _run_once(engine, monkeypatch, seen)
        assert seen[1] == signal.SIG_IGN and signal.getsignal(signal.SIGTERM) == signal.SIG_IGN
    finally:
        signal.signal(signal.SIGTERM, previous)


def test_the_check_runs_outside_the_main_thread(engine, monkeypatch):
    before, seen, failed = signal.getsignal(signal.SIGTERM), [], []

    def run():
        try:
            _run_once(engine, monkeypatch, seen)
        except BaseException as error:  # noqa: BLE001 - handed to the test's own thread
            failed.append(error)

    thread = threading.Thread(target=run)
    thread.start()
    thread.join(timeout=300)
    assert failed == [] and seen == [before]


def test_a_process_that_stays_alive_gets_a_refusal(engine, monkeypatch):
    """A caller with its own handler is told, after the copy is gone."""
    asked, made = [], []

    def talk(request, *, copy, timeout, say):
        made.append((copy.name, copy.role))
        os.kill(os.getpid(), signal.SIGTERM)
        threading.Event().wait(30)

    monkeypatch.setattr(admission, "_talk_to_child", talk)
    previous = signal.signal(signal.SIGTERM, lambda signum, frame: asked.append(signum))
    try:
        with pytest.raises(admission.AdmissionRefused, match="stopped"):
            admission._run_check_child({}, server_url=engine_url(engine), digest="d" * 64, timeout=60,
                                       say=lambda line: None)
    finally:
        signal.signal(signal.SIGTERM, previous)
    assert asked == [signal.SIGTERM]
    assert _left(engine, *made[0]) == []
