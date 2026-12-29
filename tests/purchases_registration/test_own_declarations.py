"""The purchases plugin's own declarations through the loaded engine: the area in the tool index, the series
that number, the owed source that posts, and the file types that attach."""
from __future__ import annotations

from datetime import date
from types import SimpleNamespace

import pytest
from sqlalchemy import select

from erpclaw_books_server import areas
from erpclaw_core import door, models as m, payables
from erpclaw_core import attachments as core_attachments
from erpclaw_core import uploads as core_uploads
from erpclaw_core.common import Refusal, company_ctx, new_id
from erpclaw_core.declarations import AreaDecl, OwedSource
from erpclaw_core.numbering import next_number
from erpclaw_core.payables import check_payable_source
from erpclaw_core.plugins import REGISTRY, load_plugins

from file_samples import PDF

WORDS = "Purchase orders, receipts, returns and what suppliers still owe."


def _manifest():
    load_plugins()
    return REGISTRY.plugins["purchases"].manifest


def test_the_area_sits_between_purchases_and_stock_at_place_65():
    manifest = _manifest()
    (found,) = [a for a in manifest.areas if a.key == "purchase_orders"]
    assert found == AreaDecl(key="purchase_orders", words=WORDS, place=65)
    assert areas.purpose_of("purchase_orders") == WORDS
    (row,) = [row for row in areas.AREAS if row[0] == "purchase_orders"]
    assert row[1] == WORDS
    order = areas.known_areas()
    assert order.index("purchases") < order.index("purchase_orders") < order.index("stock")


def test_the_series_voucher_types_owed_source_and_file_types():
    manifest = _manifest()
    assert manifest.series == ["BILL", "PO", "PRN", "RTN", "PCN"]
    assert manifest.voucher_types == ["supplier_bill", "purchase_receipt", "purchase_return",
                                      "supplier_credit", "purchase_line_settlement"]
    assert manifest.owed_sources == [OwedSource("supplier_bill", "payable", item=True),
                                     OwedSource("supplier_bill:reversal", "payable"),
                                     OwedSource("supplier_credit", "payable", item=False)]
    assert manifest.attachment_types == ["purchase_order", "purchase_receipt", "supplier_bill",
                                         "supplier_credit"]


def test_next_number_takes_the_four_series(base_books):
    load_plugins()
    with base_books.begin() as conn:
        ctx = company_ctx(conn)
        for series in ("PO", "PRN", "RTN", "PCN"):
            assert next_number(ctx, series, date(2026, 6, 30)) == f"{series}-2026-00001"


def test_supplier_credit_is_a_payable_source_and_its_posting_passes(engine):
    load_plugins()
    assert "supplier_credit" in payables.payable_sources()
    assert "supplier_credit" not in payables.item_sources()
    person = door.person(engine)
    card = door.act(engine, "add_supplier", {"name": "Elm Bearing Foundry"}, person)
    assert card["kind"] == "card", card
    posted = door.approve(engine, card["card_id"], card["digest"], person)
    assert posted["kind"] == "posted", posted
    with engine.connect() as conn:
        ctx = company_ctx(conn)
        account = conn.execute(select(m.account.c.id).where(
            m.account.c.company_id == ctx.company_id, m.account.c.account_type == "payable").limit(1)
        ).scalar_one()
        party = conn.execute(select(m.party.c.id).where(
            m.party.c.company_id == ctx.company_id, m.party.c.name == "Elm Bearing Foundry")).scalar_one()
        lines = [SimpleNamespace(account_id=account, party_id=party)]
        check_payable_source(ctx, "supplier_credit", lines)
        with pytest.raises(Refusal) as refused:
            check_payable_source(ctx, "journal", lines)
    assert refused.value.code == "payable_source_not_allowed"


def test_the_four_file_types_attach(engine):
    load_plugins()
    kinds = ("purchase_order", "purchase_receipt", "supplier_bill", "supplier_credit")
    held = []
    for i, kind in enumerate(kinds):
        with engine.begin() as conn:
            held.append((kind, core_uploads.hold(company_ctx(conn), "owner", f"doc-{i}.pdf",
                                                PDF + bytes((i,)))))
    with engine.begin() as conn:
        ctx = company_ctx(conn)
        for kind, upload in held:
            fresh = core_attachments.attach(ctx, person="owner", voucher_type=kind, voucher_id=new_id(),
                                            upload_ids=[upload["id"]])
            assert len(fresh) == 1 and fresh[0]["media_type"] == "application/pdf"
