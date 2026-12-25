"""The hand position against the sides that came by file, per side, and the once rule."""
from __future__ import annotations

from decimal import Decimal

import opening_caller_plugin as caller_plugin
import pytest
from conftest import drop_everything, empty_books
from sqlalchemy import select

from erpclaw_core import approvals, ledger, masters, models as m, opening_position
from erpclaw_core.common import Refusal, company_ctx, new_id
from erpclaw_core.payable_tables import supplier_payable
from erpclaw_core.plugins import REGISTRY
from erpclaw_core.receivable_tables import customer_opening_receivable
from erpclaw_core.setup import books_start, create_company

BANK_TEXT = "Opening balances came from a file in this move; correct a bank balance with a journal."


@pytest.fixture
def books(monkeypatch):
    engine = empty_books()
    create_company(engine, "Handtest Co", years=range(2026, 2029))
    caller_plugin.install(monkeypatch, engine)
    with engine.begin() as conn:
        ctx = company_ctx(conn)
        masters.create_party(ctx, "supplier", "Supplier A")
        masters.create_party(ctx, "customer", "Customer A")
    yield engine
    drop_everything(engine)
    engine.dispose()


def _commit(engine, contract, args):
    card = approvals.propose(engine, REGISTRY.contracts[contract], args)
    assert card.status == "card", card.text
    out = approvals.approve(engine, card.approval_id, card.digest)
    assert out.status == "committed", out.text
    return out


def _party(engine, name):
    with engine.connect() as conn:
        return conn.execute(select(m.party.c.id).where(m.party.c.name == name)).scalar_one()


def _balances(engine):
    _commit(engine, "record_test_balances", {"lines": [{"account": "1100", "debit": "5000.00"},
                                                       {"account": "3900", "credit": "5000.00"}]})


def _opening_bill(engine):
    _commit(engine, "make_test_opening_bill", {"supplier_id": _party(engine, "Supplier A"), "amount": "860.00",
                                               "original_date": "2025-12-15", "old_number": "B-771"})


def _opening_invoice_posting(engine):
    """The posting an opening invoice makes: the customer's receivable against the temporary opening account."""
    with engine.begin() as conn:
        ctx = company_ctx(conn)
        receivable = ledger.account_by_type(ctx, "receivable")["id"]
        clearing = ledger.account_by_type(ctx, "opening_clearing")["id"]
        ledger.post(ctx, books_start(ctx), "sales_invoice", new_id(), [
            ledger.Line(receivable, debit=Decimal("600.00"), party_id=_party(engine, "Customer A")),
            ledger.Line(clearing, credit=Decimal("600.00"))])


def _ways(engine):
    with engine.connect() as conn:
        return opening_position.opening_ways(company_ctx(conn))


def _refused_at_preview(engine, args) -> Refusal:
    with pytest.raises(Refusal) as caught:
        approvals.propose(engine, REGISTRY.contracts["record_opening_position"], args)
    return caught.value


SIDES = {
    "ledger": (_balances, {"bank_lines": [{"account": "1100", "amount": "100.00"}]}, BANK_TEXT),
}
LATE_SIDES = {
    "suppliers": (_opening_bill, {"supplier_lines": [{"supplier": "Supplier A", "amount": "300.00"}]}),
    "customers": (_opening_invoice_posting, {"customer_lines": [{"customer": "Customer A", "amount": "600.00"}]}),
}


@pytest.mark.parametrize("side", sorted(SIDES))
def test_a_hand_line_after_its_file_side_refuses_at_preview(books, side):
    make_file, args, text = SIDES[side]
    make_file(books)
    assert _ways(books)[side] == "file"
    refusal = _refused_at_preview(books, args)
    assert (refusal.code, refusal.message) == ("open_items_by_import", text)


@pytest.mark.parametrize("side", sorted(SIDES))
def test_a_hand_line_after_its_file_side_refuses_at_commit(books, side):
    make_file, args, text = SIDES[side]
    card = approvals.propose(books, REGISTRY.contracts["record_opening_position"], args)
    assert card.status == "card", card.text
    make_file(books)
    out = approvals.approve(books, card.approval_id, card.digest)
    assert out.data["code"] == "open_items_by_import", (out.status, out.text)
    assert text in out.text
    with books.connect() as conn:
        hand = conn.execute(select(m.approval.c.operation_key).where(
            m.approval.c.contract == "record_opening_position")).scalars().all()
        assert conn.execute(select(m.posting.c.id).where(m.posting.c.operation_key.in_(hand))).all() == []


@pytest.mark.parametrize("side", sorted(LATE_SIDES))
def test_an_old_item_typed_after_its_file_side_goes_in(books, side):
    """A forgotten old invoice or bill has no way in by file after the sign-off; the typed card takes it."""
    make_file, args = LATE_SIDES[side]
    make_file(books)
    assert _ways(books)[side] == "file"
    _commit(books, "record_opening_position", args)
    assert _ways(books)[side] == "file"
    table = {"suppliers": supplier_payable, "customers": customer_opening_receivable}[side]
    with books.connect() as conn:
        amounts = [Decimal(str(v)) for v in conn.execute(select(table.c.amount)).scalars().all()]
    assert Decimal("300.00" if side == "suppliers" else "600.00") in amounts


def test_supplier_lines_after_a_balances_file_pass(books):
    _balances(books)
    _commit(books, "record_opening_position", {"supplier_lines": [{"supplier": "Supplier A", "amount": "300.00"}]})
    assert _ways(books) == {"suppliers": "hand", "ledger": "file"}


def test_bank_lines_after_an_opening_bill_pass(books):
    _opening_bill(books)
    _commit(books, "record_opening_position", {"bank_lines": [{"account": "1100", "amount": "100.00"}]})
    assert _ways(books) == {"suppliers": "file", "ledger": "hand"}


def test_a_second_hand_position_refuses_once(books):
    _commit(books, "record_opening_position", {"bank_lines": [{"account": "1100", "amount": "100.00"}]})
    refusal = _refused_at_preview(books, {"bank_lines": [{"account": "1100", "amount": "50.00"}]})
    assert refusal.code == "opening_already_exists"
    assert refusal.message == "These books already have an opening position. Use a normal journal for bank or equity corrections."
    with books.connect() as conn:
        assert len(conn.execute(select(m.posting.c.id).where(m.posting.c.voucher_type == "opening")).all()) == 1
