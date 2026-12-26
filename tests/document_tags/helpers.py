"""Door and ledger helpers for the document tag tests."""
from __future__ import annotations

import json

from sqlalchemy import select

from conftest import drop_everything, empty_books
from erpclaw_core import db, door, ledger, setup
from erpclaw_core import models as m
from erpclaw_core.common import company_ctx

TODAY = "2026-11-15"


def make_books(monkeypatch, kinds: bool = True):
    """Fresh made-up books with a customer, a supplier, two items and the tag
    kinds the tests use (none without `kinds`); yields (engine, owner) and drops everything after."""
    monkeypatch.setenv("ERPCLAW_TODAY", TODAY)
    eng = empty_books()
    try:
        setup.create_own_books(eng)
        db.mark_demo(eng, db.EVAL_MARK)
        owner = door.person(eng)
        card = door.act(eng, "set_up_company", {
            "name": "Tag Doc Co", "currency": "USD",
            "fiscal_year_start_month": 1, "date_order": "MDY",
            "time_zone": "UTC", "books_start": "2025-01-01"}, owner)
        assert card["kind"] == "card", card
        assert door.approve(eng, card["card_id"], card["digest"], owner)["kind"] == "posted"
        for action, fields in (
                ("add_customer", {"name": "Northwind Traders"}),
                ("add_supplier", {"name": "City Power"}),
                ("add_item", {"name": "Copper Wire", "price": "20.00"}),
                ("add_item", {"name": "Steel Rod", "price": "10.00"}),
                ("add_dimension_kind", {"name": "Department"}),
                ("add_dimension_value", {"kind": "Department", "name": "North"}),
                ("add_dimension_value", {"kind": "Department", "name": "South"}),
                ("add_dimension_kind", {"name": "Project"}),
                ("add_dimension_value", {"kind": "Project", "name": "Harbor"})):
            if not kinds and action.startswith("add_dimension"):
                continue
            card = door.act(eng, action, fields, owner)
            assert card["kind"] == "card", (action, card)
            assert door.approve(eng, card["card_id"], card["digest"], owner)["kind"] == "posted"
        yield eng, owner
    finally:
        drop_everything(eng)
        eng.dispose()


def approve(eng, owner, action, fields):
    """One approved card through the door; the tests fail otherwise."""
    card = door.act(eng, action, fields, owner)
    assert card["kind"] == "card", (action, card)
    posted = door.approve(eng, card["card_id"], card["digest"], owner)
    assert posted["kind"] == "posted", (action, posted)
    return card, posted


def rows(card):
    return {row["label"]: row for row in card["rows"]}


def values(card, label):
    return [row["value"] for row in card["rows"] if row["label"] == label]


def books_texts(card):
    return [entry["text"] for entry in card["books"]]


def entries(eng, voucher_type, voucher_id):
    """A voucher's ledger lines in line order: account number, sides and tags
    (kind name to value name, or None when the line is untagged)."""
    with eng.connect() as conn:
        ctx = company_ctx(conn)
        posting = ledger.posting_for_voucher(ctx, voucher_type, voucher_id)
        found = conn.execute(select(m.ledger_entry, m.account.c.number).join(
            m.account, m.account.c.id == m.ledger_entry.c.account_id).where(
            m.ledger_entry.c.posting_id == posting["id"]).order_by(
            m.ledger_entry.c.line_no)).mappings().all()
        sids = {row["dimension_set_id"] for row in found if row["dimension_set_id"] is not None}
        contents = dict(conn.execute(select(m.dimension_set.c.id, m.dimension_set.c.content).where(
            m.dimension_set.c.id.in_(sorted(sids)))).all()) if sids else {}
        want = {vid for content in contents.values() for vid in json.loads(content).values()}
        names = dict(conn.execute(select(m.dimension_value.c.id, m.dimension_value.c.name).where(
            m.dimension_value.c.id.in_(sorted(want)))).all()) if want else {}
        out = []
        for row in found:
            tags = None
            if row["dimension_set_id"] is not None:
                tags = {kind: names[vid] for kind, vid in
                        json.loads(contents[row["dimension_set_id"]]).items()}
            out.append({"account": row["number"], "debit": str(row["debit"]), "credit": str(row["credit"]),
                        "party": row["party_id"], "tags": tags})
        return out


def stored_sets(eng, table, parent_column, parent_id):
    """Each stored line's tag set id in line order (None when untagged)."""
    with eng.connect() as conn:
        return [row[0] for row in conn.execute(select(table.c.dimension_set_id).where(
            table.c[parent_column] == parent_id).order_by(
            table.c.line_no.asc().nulls_last(), table.c.id)).all()]


def tagged_lines(eng, owner, **fields):
    out = door.act(eng, "list_tagged_lines", fields, owner)
    assert out["kind"] == "read", out
    return out["data"]
