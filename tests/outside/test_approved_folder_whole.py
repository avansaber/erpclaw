"""An approved app folder is written beside its place and put there in one step.

A version's folder is therefore whole or absent, after a full disk, an
interrupt or a killed run.
"""
from __future__ import annotations

import signal
import subprocess
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "admission"))

from approved import engine_url, loading, plant_approval, plant_folder
from wheels import DISTRIBUTION, NAME, VERSION, build_wheel

from erpclaw_core import admission


def _wheel(tmp_path):
    return admission.inspect_wheel(build_wheel(tmp_path / "whole.whl"))


def _unpack(wheel, root):
    return admission.unpack_approved(wheel, b"", b"", approved_apps=root)


def _final(root: Path) -> Path:
    return root / DISTRIBUTION / VERSION


@pytest.mark.parametrize("error, raised", [(OSError("disk full"), admission.AdmissionRefused),
                                           (KeyboardInterrupt(), KeyboardInterrupt)])
def test_a_write_that_fails_leaves_nothing(tmp_path, monkeypatch, error, raised):
    wheel, root = _wheel(tmp_path), tmp_path / "approved"
    root.mkdir()
    write, done = Path.write_bytes, []

    def stops(path, data):
        if len(done) == 2:
            raise error
        done.append(path)
        return write(path, data)

    with monkeypatch.context() as mp:
        mp.setattr(Path, "write_bytes", stops)
        with pytest.raises(raised):
            _unpack(wheel, root)
    assert len(done) == 2
    assert not _final(root).exists()
    assert list((root / DISTRIBUTION).iterdir()) == []
    assert admission.files_digest(_unpack(wheel, root)) == wheel.files_digest


_KILLED = """
import os, signal, sys
from pathlib import Path
from erpclaw_core import admission

wheel = admission.inspect_wheel(Path(sys.argv[1]))
write, done = Path.write_bytes, []

def killed(path, data):
    if len(done) == 2:
        os.kill(os.getpid(), signal.SIGKILL)
    done.append(path)
    return write(path, data)

Path.write_bytes = killed
admission.unpack_approved(wheel, b"", b"", approved_apps=Path(sys.argv[2]))
"""


def test_a_killed_run_does_not_block_the_next_try(tmp_path):
    wheel, root = _wheel(tmp_path), tmp_path / "approved"
    root.mkdir()
    done = subprocess.run([sys.executable, "-c", _KILLED, str(tmp_path / "whole.whl"), str(root)],
                          capture_output=True, timeout=120)
    assert done.returncode == -signal.SIGKILL, done.stderr
    assert not _final(root).exists()
    assert len(list((root / DISTRIBUTION).iterdir())) == 1  # what the killed run left
    folder = _unpack(wheel, root)
    assert folder == _final(root) and admission.files_digest(folder) == wheel.files_digest


def test_a_folder_another_run_put_there_first_is_compared(tmp_path, monkeypatch):
    wheel, root = _wheel(tmp_path), tmp_path / "approved"
    root.mkdir()
    rename = Path.rename

    def beaten(path, target):
        for relative, content in wheel.files.items():
            (Path(target) / relative).parent.mkdir(parents=True, exist_ok=True)
            (Path(target) / relative).write_bytes(content)
        return rename(path, target)

    monkeypatch.setattr(Path, "rename", beaten)
    assert _unpack(wheel, root) == _final(root)
    assert [p.name for p in (root / DISTRIBUTION).iterdir()] == [VERSION]


@pytest.mark.postgres_only(reason="outside apps")
def test_a_leftover_is_never_read_as_an_app(engine, tmp_path, monkeypatch):
    root, folder, fields, _private, _statement, _signature = plant_folder(tmp_path, monkeypatch)
    plant_approval(engine, fields)
    leftover = folder.with_name(".partial-0123456789abcdef")
    folder.rename(leftover)
    with loading(monkeypatch, root, engine_url(engine)) as registry:
        assert NAME not in registry.plugins and NAME not in sys.modules
    leftover.rename(folder)
    leftover.mkdir()
    (leftover / "half.py").write_bytes(b"raise SystemExit('a leftover was imported')\n")
    with loading(monkeypatch, root, engine_url(engine)) as registry:
        assert registry.plugins[NAME].artifact_digest == fields["files_digest"]
