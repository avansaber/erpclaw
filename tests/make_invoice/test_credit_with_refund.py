"""A maker returns paid goods and refunds the named payment in the same card."""
from datetime import date
from decimal import Decimal

import pytest
from sqlalchemy import func, select

from erpclaw_core import door, models
from erpclaw_core.common import Refusal
from erpclaw_sales import tables as t
import maker_plugin
from make_books import books, play
from test_credit_note_service import _credit, _ctx_call, _returns


def paid(books, split=False, pay="32.40"):
    books.customer("Counter Customer")
    books.warehouse("Shop Front", default=True)
    item = books.stock_item("Mug", "10.00", "Shop Front")
    books.receive("Mug", "Shop Front", "20", "4", date(2026, 1, 1))
    play(books.engine, books.owner, "add_tax_rate", dict(name="Sales Tax", kind="sale", rate="8"))
    books.plant(books.monkeypatch)
    lines = [dict(item_id=item, quantity="3", taxes=["Sales Tax"])]
    _, invoice = books.make([dict(customer_id=books.ids["Counter Customer"], lines=lines)])
    number, = invoice.data["numbers"]
    payments = []
    for amount in (["20.00", "12.40"] if split else [pay]):
        _, payment = play(books.engine, books.owner, "record_payment", dict(invoice=number, amount=amount, account="1100"))
        payments.append(payment["data"]["number"])
    credit = dict(invoice=number, items=[dict(item_id=item, quantity="1")], operation_key="returned-mug",
                  refund=dict(payment=payments[-1], account_id=books.account_id("1100"), method="cash", reference=number))
    return credit, payments


@pytest.mark.parametrize("split", [False, True])
def test_paid_invoice_credited_and_refunded_once(books, split):
    """1 and 4. Tax and original cost follow the goods, and the money goes back on the invoice: no payment is
    reversed or recorded again."""
    credit, payments = paid(books, split)
    def counts():
        with books.engine.connect() as conn:
            return (conn.scalar(select(func.count()).select_from(models.posting)),
                    conn.scalar(select(func.count()).select_from(t.credit_note)),
                    conn.scalar(select(func.count()).select_from(t.payment)))
    before_preview = counts()
    preview = _ctx_call(books, maker_plugin.NAME, "sales.preview_make_credit_note", credit)
    assert counts() == before_preview
    assert "no payment or refund is recorded" not in str(preview["card_rows"])
    assert any(row["label"] == "Refund" for row in preview["card_rows"])
    _, posted = _credit(books, credit)
    result, = posted.data["outs"]
    assert result["total"] == "10.80" and result["outstanding"] == "0.00"
    assert result["refund_number"].startswith("REF-") and "reversed" not in result and "new_payment" not in result
    assert _returns(books, result["credit_note_id"]) == [(Decimal(1), Decimal(4))]
    assert any(row["label"] == "Tax" and "0.80" in row["value"] for row in result["card_rows"])
    assert "no payment or refund is recorded" not in str(result)
    assert books.invoice(credit["invoice"])["status"] == "paid"
    def state():
        with books.engine.connect() as conn:
            return (conn.scalar(select(func.count()).select_from(models.posting)),
                    conn.execute(select(t.payment.c.number, t.payment.c.status, t.payment.c.unallocated)
                                 .order_by(t.payment.c.number)).all())
    before = state()
    _, replay = _credit(books, credit)
    assert {k: replay.data["outs"][0][k] for k in ("number", "refund_number")} == {
        k: result[k] for k in ("number", "refund_number")}
    assert state() == before
    assert all(balance == 0 and status == "submitted" for _, status, balance in before[1])
    assert [number for number, _, _ in before[1]] == payments
    if not split:
        again = {**credit, "operation_key": "second-return"}
        _, later = _credit(books, again)
        assert later.data["outs"][0]["refund_number"] != result["refund_number"]
        assert books.invoice(credit["invoice"])["status"] == "paid"
        after = state()
        _, replay = _credit(books, credit)
        assert replay.data["outs"] == [result]
        assert state() == after


def test_without_the_refund_part_as_today(books):
    """2. An ordinary credit on a paid invoice still refuses in both entry points."""
    credit, _ = paid(books)
    del credit["refund"]
    with pytest.raises(Refusal) as error:
        _credit(books, credit)
    response = door.act(books.engine, "create_credit_note",
                        dict(invoice=credit["invoice"], items=[dict(item="Mug", quantity="1")]), books.owner)
    assert error.value.code == response["code"] == "refund_not_available"
    assert error.value.message in response["text"]


def test_overpaid_named_payment_gives_back_on_the_invoice_and_keeps_its_credit(books):
    """A named payment with money ahead: the money of the credit note goes back on the invoice of the note, from
    what the payment paid there; the money ahead stays."""
    credit, payments = paid(books, pay="50.00")
    with books.engine.connect() as conn:
        payrow = conn.execute(select(t.payment.c.status, t.payment.c.unallocated).where(
            t.payment.c.number == payments[-1])).one()
    assert (payrow.status, payrow.unallocated) == ("submitted", Decimal("17.60"))
    _, posted = _credit(books, credit)
    result, = posted.data["outs"]
    assert (result["total"], result["outstanding"]) == ("10.80", "0.00")
    with books.engine.connect() as conn:
        after = conn.execute(select(t.payment.c.status, t.payment.c.unallocated).where(
            t.payment.c.number == payments[-1])).one()
        rows = conn.execute(select(t.refund_allocation.c.amount, t.refund_allocation.c.invoice_id)).all()
    assert tuple(after) == tuple(payrow)
    assert rows == [(Decimal("10.80"), books.invoice(credit["invoice"])["id"])]
    assert books.invoice(credit["invoice"])["status"] == "paid"


def test_refund_of_another_invoices_payment_refused(books):
    """3. Another invoice's payment stays intact."""
    credit, _ = paid(books)
    _, inv = books.make([dict(customer_id=books.ids["Counter Customer"],
                              lines=[dict(item_id=books.ids["Mug"], quantity="1")])])
    credit["invoice"], = inv.data["numbers"]
    with pytest.raises(Refusal) as error:
        _credit(books, credit)
    assert error.value.code == "refund_wrong_invoice"
    with books.engine.connect() as conn:
        assert conn.scalar(select(func.count()).select_from(t.credit_note)) == 0
        assert conn.scalar(select(t.payment.c.status)) == "submitted"
