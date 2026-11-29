"""The repeat note covers supplier payments, more names, and a fresh look at approval."""
from __future__ import annotations

from datetime import timedelta

from sqlalchemy import select, update

from erpclaw_core import door, repeat_note
from erpclaw_core import models as m
from erpclaw_core.common import company_ctx, now


def _owner(engine):
    return door.person(engine)


def _post(engine, owner, action: str, fields: dict, conversation_id=None):
    card = door.act(engine, action, dict(fields), owner, conversation_id)
    assert card["kind"] == "card", card
    posted = door.approve(engine, card["card_id"], card["digest"], owner)
    assert posted["kind"] == "posted", posted
    return posted


def _backdate_posted(engine, card_id: str, minutes: int):
    when = now() - timedelta(minutes=minutes)
    with engine.begin() as conn:
        conn.execute(update(m.operation_outcome).where(
            m.operation_outcome.c.approval_id == card_id).values(committed_at=when))
    return when


def _repeat_notes(card: dict) -> list[str]:
    return [w for w in card.get("warnings", []) if "was posted" in w]


def test_second_pay_with_more_bills_gets_note_and_posts(engine):
    owner = _owner(engine)
    _post(engine, owner, "add_supplier", {"name": "Steel Co"})
    for _ in range(2):
        _post(engine, owner, "record_bill",
              {"supplier": "Steel Co", "lines": [{"account": "Electricity", "amount": "500.00"}],
               "date": "2026-10-20", "due_date": "2026-11-20", "submit": True})
    fields = {"supplier": "Steel Co", "amount": "500.00"}
    first = door.act(engine, "pay_supplier", dict(fields), owner)
    assert first["kind"] == "card", first
    posted = door.approve(engine, first["card_id"], first["digest"], owner)
    assert posted["kind"] == "posted", posted
    first_number = posted["data"]["number"]
    second = door.act(engine, "pay_supplier", dict(fields), owner)
    assert second["kind"] == "card", second
    notes = _repeat_notes(second)
    assert len(notes) == 1, second["warnings"]
    assert first_number in notes[0], notes[0]
    approved = door.approve(engine, second["card_id"], second["digest"], owner)
    assert approved["kind"] == "posted", approved
    assert approved["data"]["number"] != first_number


def test_repeated_reversal_gets_note(engine):
    from erpclaw_core.core_contracts import ReverseSupplierPaymentInput

    owner = _owner(engine)
    _post(engine, owner, "add_supplier", {"name": "Steel Co"})
    _post(engine, owner, "record_bill",
          {"supplier": "Steel Co", "lines": [{"account": "Electricity", "amount": "500.00"}],
           "date": "2026-10-20", "due_date": "2026-11-20", "submit": True})
    paid = _post(engine, owner, "pay_supplier", {"supplier": "Steel Co", "amount": "500.00"})
    number = paid["data"]["number"]
    rev_fields = {"payment": number, "date": "2026-10-26", "reason": "paid twice by mistake"}
    rev = door.act(engine, "reverse_supplier_payment", dict(rev_fields), owner)
    assert rev["kind"] == "card", rev
    assert door.approve(engine, rev["card_id"], rev["digest"], owner)["kind"] == "posted"
    # The same reversal again resolves as a repeat naming the posted reversal.
    with engine.connect() as conn:
        ctx = company_ctx(conn)
        inp = ReverseSupplierPaymentInput.model_validate(dict(rev_fields))
        note = repeat_note.repeat_warning(ctx, principal_id=owner["id"],
                                          contract_name="reverse_supplier_payment", inp=inp)
    assert note is not None and number in note, note


def test_invoice_numbers_count_same(engine):
    owner = _owner(engine)
    first = door.act(engine, "create_invoice",
                     {"customer": "Acme Corporation",
                      "items": [{"item": "Copper Wire", "quantity": "2"}]}, owner)
    posted = door.approve(engine, first["card_id"], first["digest"], owner)
    assert posted["kind"] == "posted", posted
    full = posted["data"]["number"]
    tail = str(int(full.rsplit("-", 1)[1]))
    prefix = full.rsplit("-", 1)[0].rsplit("-", 1)[0]
    with engine.connect() as conn:
        ctx = company_ctx(conn)
        today_iso = ctx.today.isoformat()
        short_lower = f"{prefix.lower()}-{tail}"
        short_upper = f"{prefix.upper()}-{tail}"
        norm_lower = repeat_note._normalize(ctx, {"invoice": short_lower}, today_iso)
        norm_upper = repeat_note._normalize(ctx, {"invoice": short_upper}, today_iso)
        assert norm_lower == norm_upper, (norm_lower, norm_upper)
        # The tail finds the posted invoice when it is unique in these books.
        from erpclaw_core.db import metadata

        table = metadata.tables["sales_invoice"]
        numbers = conn.execute(select(table.c.number).where(
            table.c.company_id == ctx.company_id)).scalars().all()
        unique = sum(1 for n in numbers if n.endswith(f"-{int(tail):05d}")) == 1
        if unique:
            assert repeat_note._normalize(ctx, {"invoice": tail}, today_iso) == \
                repeat_note._normalize(ctx, {"invoice": full}, today_iso)
        assert repeat_note._normalize(ctx, {"invoice": full.lower()}, today_iso) == \
            repeat_note._normalize(ctx, {"invoice": full}, today_iso)


def test_bill_numbers_count_same(engine):
    owner = _owner(engine)
    _post(engine, owner, "add_supplier", {"name": "Steel Co"})
    _post(engine, owner, "record_bill",
          {"supplier": "Steel Co", "lines": [{"account": "Electricity", "amount": "100.00"}],
           "date": "2026-10-20", "due_date": "2026-11-20", "submit": True})
    with engine.connect() as conn:
        ctx = company_ctx(conn)
        today_iso = ctx.today.isoformat()
        from erpclaw_core.db import metadata

        table = metadata.tables["purchase_bill"]
        full = conn.execute(select(table.c.number).where(
            table.c.company_id == ctx.company_id).order_by(table.c.number)).scalars().first()
        assert full, "a posted bill is needed for the tail rule"
        tail = str(int(full.rsplit("-", 1)[1]))
        prefix = full.rsplit("-", 1)[0].rsplit("-", 1)[0]
        assert repeat_note._normalize(ctx, {"bill": f"{prefix.lower()}-{tail}"}, today_iso) == \
            repeat_note._normalize(ctx, {"bill": f"{prefix.upper()}-{tail}"}, today_iso)
        assert repeat_note._normalize(ctx, {"bill": tail}, today_iso) == \
            repeat_note._normalize(ctx, {"bill": full}, today_iso)


def test_warehouse_names_count_same(engine):
    from erpclaw_stock import service as stock

    with engine.begin() as conn:
        ctx = company_ctx(conn)
        stock.create_warehouse(ctx, "Main Warehouse", default=True)
    with engine.connect() as conn:
        ctx = company_ctx(conn)
        today_iso = ctx.today.isoformat()
        assert repeat_note._normalize(ctx, {"warehouse": "main warehouse"}, today_iso) == \
            repeat_note._normalize(ctx, {"warehouse": "Main Warehouse"}, today_iso)
        assert repeat_note._normalize(
            ctx, {"lines": [{"warehouse": "MAIN WAREHOUSE"}]}, today_iso) == \
            repeat_note._normalize(ctx, {"lines": [{"warehouse": "Main Warehouse"}]}, today_iso)


def test_tax_names_count_same(engine):
    owner = _owner(engine)
    _post(engine, owner, "add_tax_rate", {"name": "VAT", "kind": "sale", "rate": "20"})
    with engine.connect() as conn:
        ctx = company_ctx(conn)
        today_iso = ctx.today.isoformat()
        assert repeat_note._normalize(ctx, {"tax": "vat"}, today_iso) == \
            repeat_note._normalize(ctx, {"tax": "VAT"}, today_iso)
        assert repeat_note._normalize(ctx, {"taxes": ["vat"]}, today_iso) == \
            repeat_note._normalize(ctx, {"taxes": ["VAT"]}, today_iso)
        assert repeat_note._normalize(
            ctx, {"items": [{"item": "x", "taxes": [" Vat "]}]}, today_iso) == \
            repeat_note._normalize(ctx, {"items": [{"item": "x", "taxes": ["VAT"]}]}, today_iso)


def test_two_cards_two_conversations_second_is_remade_with_note(engine):
    owner = _owner(engine)
    fields = {"customer": "Acme Corporation",
              "items": [{"item": "Copper Wire", "quantity": "2"}]}
    first = door.act(engine, "create_invoice", dict(fields), owner, "conv-1")
    second = door.act(engine, "create_invoice", dict(fields), owner, "conv-2")
    assert first["kind"] == "card" and second["kind"] == "card"
    assert _repeat_notes(first) == [] and _repeat_notes(second) == []
    assert door.approve(engine, first["card_id"], first["digest"], owner)["kind"] == "posted"
    remade = door.approve(engine, second["card_id"], second["digest"], owner)
    assert remade["kind"] == "card", remade
    assert len(_repeat_notes(remade)) == 1, remade["warnings"]
    with engine.connect() as conn:
        row = dict(conn.execute(select(m.approval).where(
            m.approval.c.id == second["card_id"])).mappings().one())
    assert row["status"] == "superseded"


def test_card_with_note_approved_2min_later_posts_at_once(engine):
    owner = _owner(engine)
    fields = {"customer": "Acme Corporation",
              "items": [{"item": "Copper Wire", "quantity": "2"}]}
    first = door.act(engine, "create_invoice", dict(fields), owner)
    assert door.approve(engine, first["card_id"], first["digest"], owner)["kind"] == "posted"
    second = door.act(engine, "create_invoice", dict(fields), owner)
    assert second["kind"] == "card", second
    shown = _repeat_notes(second)
    assert len(shown) == 1, second["warnings"]
    _backdate_posted(engine, first["card_id"], 2)
    approved = door.approve(engine, second["card_id"], second["digest"], owner)
    assert approved["kind"] == "posted", approved
