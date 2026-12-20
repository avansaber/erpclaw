"""The shared card helpers in core: one state-token builder and one day display.

A card's state token and a day shown on a card are built in one place each. The tokens and the days read
exactly as the local copies made them, so a card made before the move and one made after bind the same state,
and a card whose state changed still ends with the fresh-card words.
"""
from __future__ import annotations

import hashlib
import json
from datetime import date
from pathlib import Path

from sqlalchemy import select

from erpclaw_core import approvals, door
from erpclaw_core import models as m
from erpclaw_core.common import company_ctx
from conftest import IS_SQLITE_RUN
import pytest

CORE = Path(__file__).resolve().parents[2] / "packages" / "erpclaw-core" / "src" / "erpclaw_core"
TOKEN_FILES = ("item_contracts.py", "company_contracts.py", "party_contracts.py", "core_contracts.py",
               "dimension_contracts.py", "units.py", "administration.py")
DAY_FILES = ("party_contracts.py", "supplier_payments.py")


def _sha(text: str) -> str:
    return hashlib.sha256(text.encode()).hexdigest()


def test_builder_makes_the_old_token():
    """Test 1: the builder hashes the parts joined with "|", each part through str, hex out."""
    from erpclaw_core.contracts import state_token

    token = state_token("a", 1, None, "b|c")
    assert token == _sha("a|1|None|b|c")
    assert token == state_token("a", 1, None, "b|c")
    # one JSON text, as the card-and-rows copies hash it, is one part with no separator added
    text = json.dumps({"card": [1, 2]}, sort_keys=True)
    assert state_token(text) == _sha(text)
    assert state_token() == _sha("")


def test_core_previews_keep_their_tokens(engine):
    """Test 2: the tag-kind card and the add-person card bind the same parts with the same hashing."""
    from erpclaw_core.administration import AddPerson, preview_add_person
    from erpclaw_core.contracts import state_token
    from erpclaw_core.dimension_contracts import AddDimensionKind, preview_add_dimension_kind

    with engine.connect() as conn:
        ctx = company_ctx(conn)
        kind = preview_add_dimension_kind(ctx, AddDimensionKind(name="Region", code="RG"))
        again = preview_add_dimension_kind(ctx, AddDimensionKind(name="Region", code="RG"))
        other = preview_add_dimension_kind(ctx, AddDimensionKind(name="Region", code="RN"))
        assert kind.state_token == again.state_token == _sha("Region|RG") == state_token("Region", "RG")
        assert other.state_token != kind.state_token
        no_code = preview_add_dimension_kind(ctx, AddDimensionKind(name="Region"))
        assert no_code.state_token == _sha("Region|None")

        if not IS_SQLITE_RUN:  # the add-person preview itself refuses on file books (one person)
            person = preview_add_person(ctx, AddPerson(name="Dana Reyes", role="viewer"))
            same = preview_add_person(ctx, AddPerson(name="Dana Reyes", role="viewer"))
            changed = preview_add_person(ctx, AddPerson(name="Dana Reyes", role="manager"))
            assert person.state_token == same.state_token == _sha("Dana Reyes|viewer")
            assert person.state_token == state_token("Dana Reyes", "viewer")
            assert changed.state_token == _sha("Dana Reyes|manager") != person.state_token


def test_display_day_reads_as_the_copies_did():
    """Test 3: a date or its ISO text, the day with no leading zero, the short month and the year."""
    from erpclaw_core.dates import display_day

    assert display_day(date(2026, 1, 5)) == "5 Jan 2026"
    assert display_day("2026-01-05") == "5 Jan 2026"
    assert display_day(date(2026, 12, 31)) == "31 Dec 2026"
    assert display_day("2026-12-31") == "31 Dec 2026"
    months = [display_day(date(2026, month, 1)).split()[1] for month in range(1, 13)]
    assert months == ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"]


def test_no_token_or_month_copies_left_in_core():
    """Test 4: no local token helper and no month table stays in the core files that held them."""
    for name in TOKEN_FILES:
        text = (CORE / name).read_text()
        assert "def _token" not in text, name
        assert "def _person_token" not in text, name
    for name in DAY_FILES:
        text = (CORE / name).read_text()
        assert "_MONTHS" not in text, name
    logo = [line for line in (CORE / "company_logo.py").read_text().splitlines() if line.startswith("from .")]
    assert not [line for line in logo if line.startswith("from .company_contracts import") and "_token" in line]
    assert [line for line in logo if line.startswith("from .contracts import") and "state_token" in line]


def test_a_stale_card_still_ends_with_the_fresh_words(engine):
    """Test 5 (guard): a core card whose read set changed ends superseded with the fresh-card words and saves
    nothing; the fresh card it is replaced by posts."""
    owner = door.person(engine)
    card = door.act(engine, "add_cash_account", {}, owner)
    assert card["kind"] == "card", card
    other = door.act(engine, "add_account", {"name": "Petty Cash", "parent": "1000"}, owner)
    assert other["kind"] == "card", other
    assert door.approve(engine, other["card_id"], other["digest"], owner)["kind"] == "posted"

    fresh = door.approve(engine, card["card_id"], card["digest"], owner)
    assert (fresh["kind"], fresh["replaces"], fresh["action"]) == ("card", True, "add_cash_account"), fresh
    assert fresh["card_id"] != card["card_id"]
    with engine.connect() as conn:
        stale = conn.execute(select(m.approval).where(m.approval.c.id == card["card_id"])).mappings().one()
        assert stale["status"] == "superseded"
        assert json.loads(stale["decision_json"])["text"] == approvals.FRESH
        assert conn.execute(select(m.account.c.id).where(m.account.c.name == "Cash on Hand")).first() is None

    done = door.approve(engine, fresh["card_id"], fresh["digest"], owner)
    assert done["kind"] == "posted", done
    assert done["text"] == "Added 1110 Cash on Hand."
    with engine.connect() as conn:
        row = conn.execute(select(m.account).where(m.account.c.number == "1110")).mappings().one()
        parent = conn.execute(select(m.account).where(m.account.c.id == row["parent_id"])).mappings().one()
    assert (row["name"], row["root_type"], row["account_type"], row["normal_side"], row["is_group"],
            row["frozen"], parent["number"]) == ("Cash on Hand", "asset", "bank", "debit", False, False, "1000")


def test_the_cash_card_refuses_a_name_already_under_assets(engine):
    """The cash card's insert goes through the account writer: a group already named Cash on Hand under 1000
    is not a cash account, so the card is offered, and the approval refuses the second name with the chart's
    words and saves nothing."""
    owner = door.person(engine)
    group = door.act(engine, "add_account", {"name": "Cash on Hand", "parent": "1000", "is_group": True}, owner)
    assert group["kind"] == "card", group
    assert door.approve(engine, group["card_id"], group["digest"], owner)["kind"] == "posted"
    with engine.connect() as conn:
        before = conn.execute(select(m.account.c.number)).scalars().all()

    card = door.act(engine, "add_cash_account", {}, owner)
    assert card["kind"] == "card", card
    out = door.approve(engine, card["card_id"], card["digest"], owner)
    assert (out["kind"], out["code"]) == ("refusal", "account_exists"), out
    assert out["text"] == "Nothing was saved: Cash on Hand already exists under 1000 Assets."
    with engine.connect() as conn:
        assert sorted(conn.execute(select(m.account.c.number)).scalars().all()) == sorted(before)
