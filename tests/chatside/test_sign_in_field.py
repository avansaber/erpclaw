"""Each field of the books sign-in card in the chat page has a border.

The sign-in card (patch 14, changed by patch 38) made its two fields with no style, and the page's own reset takes the
border of a field away, so a field could not be seen on the white card. Patch 48 gives each label a small grid and
each field a full width, room inside, a grey border with round corners, and a white ground with dark text.

The bun case runs the patch's own test beside the card's file in the patched source. It needs the pinned source
(``OPENCODE_SRC_DIR`` or ``~/v3/opencode-src``) and Bun; without them it skips.
"""
from __future__ import annotations

import shutil
import subprocess
import sys
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO))
sys.path.insert(0, str(REPO / "tests" / "chatside"))

from _opencode_tree import PIN, bun_environment, make_tree, passed_test_names, remove_tree  # noqa: E402

PATCHES = REPO / "chatside" / "patches"
PATCH = PATCHES / "48-erpclaw-sign-in-field.patch"
README = PATCHES / "README.md"
CARD = "packages/app/src/session/requests/books-sign-in.ts"
CARD_TEST = "packages/app/src/session/requests/erpclaw-sign-in-field.test.ts"
CASE = "each field of the sign-in card has a border, a full width and room under its label"


def _added(name: str) -> str:
    out: list[str] = []
    inside = False
    for line in PATCH.read_text(encoding="utf-8").splitlines():
        if line.startswith("diff --git "):
            inside = line.endswith(f" b/{name}")
        elif inside and line.startswith("+") and not line.startswith("+++"):
            out.append(line[1:])
    return "\n".join(out)


def test_the_patch_styles_the_two_fields_only_and_the_readme_names_it():
    files = [line.split(" b/", 1)[1] for line in PATCH.read_text(encoding="utf-8").splitlines()
             if line.startswith("diff --git ")]
    assert files == [CARD, CARD_TEST], files
    card = _added(CARD)
    assert 'border: "1px solid #8a8a8a"' in card
    assert 'borderRadius: "8px"' in card
    assert "for (const field of [name, code]) Object.assign(field.style, BOOKS_SIGN_IN_FIELD_STYLE)" in card
    # Only lines are added: the card's texts and its sign-in call stay as they are.
    assert not [line for line in PATCH.read_text(encoding="utf-8").splitlines()
                if line.startswith("-") and not line.startswith("---")]
    line = next(one for one in README.read_text(encoding="utf-8").splitlines()
                if one.startswith(f"- {PATCH.name}:"))
    for words in ("a border", "sign-in card"):
        assert words in line, words


def _bun() -> str:
    found = Path.home() / ".bun" / "bin" / "bun"
    if found.is_file():
        return str(found)
    which = shutil.which("bun")
    if which:
        return which
    pytest.skip("bun is missing")


def test_bun_each_field_of_the_sign_in_card_has_a_border(tmp_path, request):
    bun = _bun()
    tree = make_tree(tmp_path / "src", PIN, sorted(PATCHES.glob("*.patch"), key=lambda p: p.name))
    request.addfinalizer(lambda: remove_tree(tree))
    env = bun_environment({"PATH": str(Path(bun).parent) + ":/usr/bin:/bin"})
    done = subprocess.run([bun, "install", "--frozen-lockfile"], cwd=tree, env=env,
                          capture_output=True, text=True, timeout=600)
    if done.returncode != 0:
        pytest.skip(f"the source's packages could not be installed: {done.stderr[-500:]}")
    report = tmp_path / "field.xml"
    done = subprocess.run([bun, "test", str(Path(CARD_TEST).relative_to("packages/app")), "--reporter=junit",
                           f"--reporter-outfile={report}"],
                          cwd=tree / "packages" / "app", env=env, capture_output=True, text=True, timeout=600)
    out = (done.stdout or "") + "\n" + (done.stderr or "")
    assert done.returncode == 0, out[-3000:]
    assert passed_test_names(report) == [CASE], out[-3000:]
