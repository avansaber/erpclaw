import shutil
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

REPO = Path(__file__).resolve().parents[2]
BUILD = REPO / "chatside" / "build.sh"
DOC = REPO / "chatside" / "BUILD.md"


def test_build_all_check_ok_in_copy(tmp_path):
    dst = tmp_path / "chatside"
    shutil.copytree(REPO / "chatside", dst)
    r = subprocess.run(["bash", str(dst / "build.sh"), "--check"], capture_output=True, text=True)
    assert r.returncode == 0, r.stderr


def test_build_all_check_bad_pin_in_copy(tmp_path):
    dst = tmp_path / "chatside"
    shutil.copytree(REPO / "chatside", dst)
    (dst / "PIN").write_text("a" * 39 + "\n", encoding="utf-8")
    r = subprocess.run(["bash", str(dst / "build.sh"), "--check"], capture_output=True, text=True)
    assert r.returncode == 1


def test_build_all_output_prefix():
    text = BUILD.read_text(encoding="utf-8")
    assert "erpclaw-" in text
    assert "erpclaw-chat-" not in text


def test_build_all_branch_order():
    text = BUILD.read_text(encoding="utf-8")
    all_at = text.find('"all"')
    assert all_at != -1, "no all branch in chatside/build.sh"
    linux_at = text.find("linux-x64", all_at)
    darwin_at = text.find("darwin-arm64", all_at)
    windows_at = text.find("windows-x64", all_at)
    assert linux_at != -1 and darwin_at != -1 and windows_at != -1
    assert linux_at < darwin_at < windows_at


def test_build_all_doc():
    assert DOC.is_file(), "missing chatside/BUILD.md"
    text = DOC.read_text(encoding="utf-8")
    for cmd in (
        "chatside/build.sh linux-x64",
        "chatside/build.sh darwin-arm64",
        "chatside/build.sh windows-x64",
        "chatside/build.sh all",
    ):
        assert cmd in text, cmd
    assert "darwin-arm64" in text
    assert "windows-x64" in text
    assert ".exe" in text
    assert "ERPClaw command line interface" in text
