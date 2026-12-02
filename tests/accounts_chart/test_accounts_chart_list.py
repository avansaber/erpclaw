"""list_accounts: the whole chart and one subtree, page by page."""
from __future__ import annotations

from sqlalchemy import select, update

from erpclaw_core import door
from erpclaw_core import models as m


def _owner(engine):
    return door.person(engine)


def _numbers(text: str) -> list[str]:
    """Account numbers in the order the text lists them."""
    out = []
    for line in text.splitlines()[1:]:
        stripped = line.strip()
        if not stripped or stripped.startswith("There are no"):
            continue
        out.append(stripped.split()[0])
    return out


def test_list_accounts_fresh_chart_counts_orders_and_indents(engine):
    owner = _owner(engine)
    read = door.act(engine, "list_accounts", {}, owner)
    assert read["kind"] == "read"
    assert read["data"] == {"count": 33, "page": 1}
    assert read["amounts"] == []
    assert read["source"] is None
    lines = read["text"].splitlines()
    assert lines[0] == "Accounts, page 1."
    assert len(lines) == 26  # the head line plus 25 rows
    numbers = _numbers(read["text"])
    assert numbers == sorted(numbers)
    # Groups sit at depth 0 with their children indented below them.
    assert "1000 Assets" in lines
    assert "  1100 Bank" in lines
    assert "  1200 Accounts Receivable" in lines
    assert lines.index("1000 Assets") < lines.index("  1100 Bank")
    assert "6000 Expenses" in lines
    assert lines[-1] == "6000 Expenses"  # page 1 ends at the group; its first child opens page 2
    # Page 2 holds the last eight rows in the same order.
    second = door.act(engine, "list_accounts", {"page": 2}, owner)
    assert second["data"] == {"count": 33, "page": 2}
    second_lines = second["text"].splitlines()
    assert second_lines[0] == "Accounts, page 2."
    assert len(second_lines) == 9
    assert second_lines[1] == "  6100 Rent"
    assert _numbers(read["text"]) + _numbers(second["text"]) == sorted(
        _numbers(read["text"]) + _numbers(second["text"]))


def test_list_accounts_marks_frozen_accounts(engine):
    owner = _owner(engine)
    with engine.begin() as conn:
        conn.execute(update(m.account).where(m.account.c.number == "6100").values(frozen=True))
    read = door.act(engine, "list_accounts", {"group": "6000"}, owner)
    assert read["kind"] == "read"
    assert "  6100 Rent (frozen)" in read["text"].splitlines()


def test_list_accounts_group_returns_only_that_subtree(engine):
    owner = _owner(engine)
    read = door.act(engine, "list_accounts", {"group": "6000"}, owner)
    assert read["kind"] == "read"
    assert read["data"] == {"count": 9, "page": 1}
    lines = read["text"].splitlines()
    assert lines[0] == "Accounts, page 1."
    assert "6000 Expenses" in lines
    assert "  6100 Rent" in lines
    assert "1000 Assets" not in read["text"]
    assert "1100 Bank" not in read["text"]
    numbers = set(_numbers(read["text"]))
    assert numbers == {"6000", "6100", "6200", "6210", "6300", "6810", "6820", "6830", "6900"}


def test_list_accounts_unknown_group_refuses(engine):
    owner = _owner(engine)
    refused = door.act(engine, "list_accounts", {"group": "Nope"}, owner)
    assert refused["kind"] == "refusal"
    assert refused["code"] == "account_unknown"
