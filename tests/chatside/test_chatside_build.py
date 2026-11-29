import shutil
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

REPO = Path(__file__).resolve().parents[2]


def test_build_check_ok():
    build = REPO / "chatside" / "build.sh"
    r = subprocess.run(["bash", str(build), "--check"], capture_output=True, text=True)
    assert r.returncode == 0, r.stderr


def test_build_check_bad_pin(tmp_path):
    dst = tmp_path / "chatside"
    shutil.copytree(REPO / "chatside", dst)
    (dst / "PIN").write_text("a" * 39 + "\n", encoding="utf-8")
    r = subprocess.run(["bash", str(dst / "build.sh"), "--check"], capture_output=True, text=True)
    assert r.returncode == 1


def test_build_check_bad_patch_name(tmp_path):
    dst = tmp_path / "chatside"
    shutil.copytree(REPO / "chatside", dst)
    (dst / "patches" / "oops.txt").write_text("x\n", encoding="utf-8")
    r = subprocess.run(["bash", str(dst / "build.sh"), "--check"], capture_output=True, text=True)
    assert r.returncode == 1
