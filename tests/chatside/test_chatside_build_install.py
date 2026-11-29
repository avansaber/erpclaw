import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

REPO = Path(__file__).resolve().parents[2]
BUILD = REPO / "chatside" / "build.sh"


def _lines():
    return BUILD.read_text(encoding="utf-8").splitlines()


def _index_of(fragment):
    for i, line in enumerate(_lines()):
        if fragment in line:
            return i
    raise AssertionError("not found in chatside/build.sh: %r" % fragment)


def test_install_step_between_patches_and_build():
    apply_at = _index_of('git -C "$SRC" apply')
    install_at = _index_of("bun install --frozen-lockfile")
    build_at = _index_of("packages/cli/script/build.ts")
    assert apply_at < install_at < build_at


def test_install_runs_in_source_folder():
    for line in _lines():
        if "bun install --frozen-lockfile" in line:
            assert 'cd "$SRC"' in line or '--cwd "$SRC"' in line, line
            return
    raise AssertionError("not found in chatside/build.sh: 'bun install --frozen-lockfile'")


def test_build_check_still_ok():
    r = subprocess.run(["bash", str(BUILD), "--check"], capture_output=True, text=True)
    assert r.returncode == 0, r.stderr
