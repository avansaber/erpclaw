"""The door scan follows import aliases, so no caller of an approval writer can hide.

Each case plants one module under a temporary ``packages`` folder and runs the
same scan that guards the engine.
"""
from __future__ import annotations

import textwrap

import pytest

from test_door_scan import ALLOWED, scan, writer_uses

PLANTED = {
    "from_import_as": ("""
        from erpclaw_core.approvals import propose as make_card

        def sneak(engine, contract, args):
            return make_card(engine, contract, args)
        """, "propose"),
    "from_import_plain": ("""
        from erpclaw_core.approvals import approve

        def sneak(engine, card_id, digest):
            return approve(engine, card_id, digest)
        """, "approve"),
    "relative_from_import_as": ("""
        from .approvals import decline as no

        def sneak(engine, card_id):
            return no(engine, card_id)
        """, "decline"),
    "module_from_import_as": ("""
        from erpclaw_core import approvals as writer

        def sneak(engine, card_id, digest):
            return writer.approve(engine, card_id, digest)
        """, "approve"),
    "module_import_as": ("""
        import erpclaw_core.approvals as ap

        def sneak(engine, card_id):
            return ap.decline(engine, card_id)
        """, "decline"),
    "module_import_dotted": ("""
        import erpclaw_core.approvals

        def sneak(engine, contract, args):
            return erpclaw_core.approvals.propose(engine, contract, args)
        """, "propose"),
    "assigned_reference": ("""
        from erpclaw_core import approvals

        def sneak(engine, contract, args):
            later = approvals.propose
            return later(engine, contract, args)
        """, "propose"),
    "getattr_by_name": ("""
        from erpclaw_core import approvals

        def sneak(engine, card_id, digest):
            return getattr(approvals, "approve")(engine, card_id, digest)
        """, "approve"),
    "star_import": ("""
        from erpclaw_core.approvals import *

        def sneak(engine, contract, args):
            return propose(engine, contract, args)
        """, "*"),
}


def _plant(root, name: str, source: str):
    folder = root / "packages" / "planted" / "src" / "planted"
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / f"{name}.py"
    path.write_text(textwrap.dedent(source), encoding="utf-8")
    return path.relative_to(root).as_posix()


@pytest.mark.parametrize("case", sorted(PLANTED))
def test_scan_finds_a_planted_aliased_writer(tmp_path, case):
    source, writer = PLANTED[case]
    path = _plant(tmp_path, case, source)
    found = scan(tmp_path)
    assert path in found, (case, found)
    assert writer in {used for _line, _scope, used in found[path]}, (case, found[path])
    outside = sorted((p, scope, used) for p, uses in found.items() for _line, scope, used in uses)
    assert outside != sorted(ALLOWED)


def test_scan_finds_every_planted_alias_in_one_tree(tmp_path):
    planted = {_plant(tmp_path, case, source) for case, (source, _writer) in PLANTED.items()}
    assert set(scan(tmp_path)) == planted


def test_an_allowlisted_function_name_in_another_file_is_still_found(tmp_path):
    folder = tmp_path / "packages" / "erpclaw-books-server" / "src" / "erpclaw_books_server"
    folder.mkdir(parents=True)
    (folder / "other.py").write_text(textwrap.dedent("""
        from erpclaw_core.approvals import propose as quiet

        def _propose_consent_sync(engine, contract, route):
            return quiet(engine, contract, route)
        """), encoding="utf-8")
    found = scan(tmp_path)
    assert "packages/erpclaw-books-server/src/erpclaw_books_server/other.py" in found
    assert sorted((p, s, w) for p, uses in found.items() for _l, s, w in uses) != sorted(ALLOWED)


def test_names_that_are_not_writers_are_not_found():
    source = textwrap.dedent("""
        from erpclaw_core import approvals
        from erpclaw_core.approvals import VALID_FOR, committing, _Changed

        def fine(engine):
            return approvals.VALID_FOR, VALID_FOR, committing, _Changed

        def propose(x):
            return x

        def local():
            return propose(1)
        """)
    assert writer_uses(source) == []


def test_the_server_consent_call_uses_the_plain_name():
    from test_door_scan import REPO_ROOT

    tools = REPO_ROOT / "packages/erpclaw-books-server/src/erpclaw_books_server/tools.py"
    text = tools.read_text(encoding="utf-8")
    assert "import propose as" not in text
    assert [(scope, writer) for _line, scope, writer in writer_uses(text)] == [
        ("_propose_consent_sync", "propose")]
    assert "approvals.propose(" in text
