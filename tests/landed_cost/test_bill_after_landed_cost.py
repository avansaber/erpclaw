"""Correcting a freight bill that a landed cost used: reverse, cancel, record the corrected bill, spread again.

While a landed cost that is not reversed names a bill, the bill cannot be cancelled, covered or
corrected, and the refusal names that landed cost and the way out (reverse it first). Once the landed
cost is reversed and the bill cancelled, `record_bill` takes `corrects`, the number of the cancelled
bill: the new bill keeps the link, runs the whole plan of any bill (match, tax, the supplier's credit),
and leaves the corrected bill out of the duplicate-reference warning. A cancelled bill is corrected once,
by a bill of its own supplier. A supplier credit reaches the freight account only through a cover, and a
cover waits for the reversal, so no credit takes back freight that stock still holds.

The books: Widget 10 at 12.00 on GR-2026-00001 (still owed 120.00), 4 sold at 20.00, BILL-2026-00001
of 60.00 to 6010 with reference FRT-881, and LC-2026-00001 spreading 60.00 over GR-2026-00001:
36.00 to stock (6 of 10 still on hand), 24.00 to cost of goods.
"""
from __future__ import annotations

from decimal import Decimal

import pytest
from sqlalchemy import select, text

from erpclaw_core import approvals, door
from erpclaw_core import models as m
from erpclaw_core.common import Refusal, company_ctx
from erpclaw_core.payable_tables import supplier_payable
from erpclaw_purchases import tables as pt

from conftest import IS_SQLITE_RUN
from landed_cost_books import (SUPPLIER, check_ok, company, head_of, landed_posting, make_supplier, play,
                               propose, receive_gr, record_bill, sell, setup_books)
from landed_cost_reversal_books import balance

METHODS = ["moving_average", "fifo"]
WIDGET = ("Widget", "Main Warehouse")
FREIGHT = [{"account": "6010", "amount": "60.00"}]
LANDED = {"receipts": ["GR-2026-00001"], "charge": "60.00", "bill": "BILL-2026-00001"}
BACK = {"landed_cost": "LC-2026-00001"}
CORRECTED = {"supplier": SUPPLIER, "lines": [{"account": "6010", "amount": "50.00"}], "reference": "FRT-881",
             "corrects": "BILL-2026-00001"}
SERVICE = "Freight Service"
OTHER = "Birch Haulage"
CANCEL_TEXT = ("BILL-2026-00001 is used by landed cost LC-2026-00001, so it cannot be cancelled. "
               "Reverse LC-2026-00001 first, then cancel the bill.")
COVER_TEXT = ("BILL-2026-00001 is used by landed cost LC-2026-00001, so its lines cannot be covered with an "
              "order. Reverse LC-2026-00001 first, then cover the bill.")
DUPLICATE = "already has a bill with reference FRT-881"


def _spread(engine, cid, method: str = "fifo") -> None:
    """The books above, through the real approval path."""
    setup_books(engine, cid, method=method)
    receive_gr(engine, cid, [{"item": "Widget", "quantity": "10", "rate": "12.00"}])
    sell(engine, cid, "Widget", "4", "20.00")
    record_bill(engine, cid, FREIGHT, reference="FRT-881")
    assert play(engine, cid, LANDED)[1].data["number"] == "LC-2026-00001"
    assert head_of(engine, cid, *WIDGET) == ("6", "108.00")


def _freight_and_order(engine, cid, quantity: str = "1", rate: str = "60.00") -> None:
    """The books above with a service order of the same freight, PO-2026-00001."""
    _spread(engine, cid)
    play(engine, cid, {"name": SERVICE, "price": rate, "unit": "each", "kind": "service"}, "add_item")
    out = play(engine, cid, {"supplier": SUPPLIER, "delivery_date": "2026-10-30",
                             "lines": [{"item": SERVICE, "quantity": quantity, "rate": rate,
                                        "account": "Freight In"}]}, "create_purchase_order")[1]
    assert out.data["number"] == "PO-2026-00001", out.data


def _reverse_and_cancel(engine, cid) -> None:
    play(engine, cid, BACK, "reverse_landed_cost")
    play(engine, cid, {"bill": "BILL-2026-00001"}, "cancel_bill")


def _refusal(engine, cid, args: dict, contract: str) -> Refusal:
    with pytest.raises(Refusal) as caught:
        propose(engine, cid, args, contract)
    return caught.value


def _line(card, label: str) -> list[str]:
    return [value for name, value in card.card["lines"] if name == label]


def _bill_row(engine, cid, number: str) -> dict:
    with engine.connect() as conn:
        return dict(conn.execute(select(pt.purchase_bill).where(
            pt.purchase_bill.c.company_id == cid, pt.purchase_bill.c.number == number)).mappings().one())


def _owed_in_ledger(engine, cid, supplier: str = SUPPLIER) -> str:
    """What the payable account holds for the supplier: credits less debits of its lines naming the supplier."""
    with engine.connect() as conn:
        party = conn.execute(select(m.party.c.id).where(
            m.party.c.company_id == cid, m.party.c.name == supplier)).scalar_one()
        account = conn.execute(select(m.account.c.id).where(
            m.account.c.company_id == cid, m.account.c.number == "2100")).scalar_one()
        rows = conn.execute(select(m.ledger_entry.c.debit, m.ledger_entry.c.credit).where(
            m.ledger_entry.c.company_id == cid, m.ledger_entry.c.account_id == account,
            m.ledger_entry.c.party_id == party)).all()
    return format(sum((Decimal(c or 0) - Decimal(d or 0) for d, c in rows), Decimal("0.00")), "f")


def _correct(engine, cid, **fields):
    args = dict(CORRECTED)
    args.update(fields)
    return play(engine, cid, args, "record_bill")


def test_cancel_names_the_reversal(engine):
    cid = company(engine)
    _spread(engine, cid)
    refused = _refusal(engine, cid, {"bill": "BILL-2026-00001"}, "cancel_bill")
    assert refused.code == "bill_in_landed_cost", (refused.code, refused.message)
    assert refused.message == CANCEL_TEXT, refused.message
    assert refused.data.get("next_action") == "reverse_landed_cost", refused.data
    out = door.act(engine, "cancel_bill", {"bill": "BILL-2026-00001"}, door.person(engine))
    assert (out["kind"], out["code"], out["text"], out["next_action"]) == (
        "refusal", "bill_in_landed_cost", CANCEL_TEXT, "reverse_landed_cost"), out
    check_ok(engine, cid)


def test_cancel_names_every_landed_cost_of_the_bill(engine):
    cid = company(engine)
    setup_books(engine, cid)
    receive_gr(engine, cid, [{"item": "Widget", "quantity": "10", "rate": "12.00"}])
    receive_gr(engine, cid, [{"item": "Gizmo", "quantity": "5", "rate": "40.00"}])
    record_bill(engine, cid, FREIGHT, reference="FRT-881")
    play(engine, cid, {"receipts": ["GR-2026-00001"], "charge": "40.00", "bill": "BILL-2026-00001"})
    play(engine, cid, {"receipts": ["GR-2026-00002"], "charge": "20.00", "bill": "BILL-2026-00001"})
    refused = _refusal(engine, cid, {"bill": "BILL-2026-00001"}, "cancel_bill")
    assert refused.code == "bill_in_landed_cost"
    assert refused.message == (
        "BILL-2026-00001 is used by landed costs LC-2026-00001, LC-2026-00002, so it cannot be cancelled. "
        "Reverse them first, then cancel the bill."), refused.message
    assert refused.data.get("next_action") == "reverse_landed_cost", refused.data


def test_cover_names_the_reversal(engine):
    cid = company(engine)
    _freight_and_order(engine, cid)
    cover = {"bill": "BILL-2026-00001", "order": "PO-2026-00001",
             "lines": [{"bill_line": 1, "item": SERVICE, "quantity": "1", "rate": "60.00"}]}
    refused = _refusal(engine, cid, cover, "cover_bill_with_order")
    assert refused.code == "bill_in_landed_cost", (refused.code, refused.message)
    assert refused.message == COVER_TEXT, refused.message
    assert refused.data.get("next_action") == "reverse_landed_cost", refused.data
    check_ok(engine, cid)


@pytest.mark.parametrize("method", METHODS)
def test_corrected_bill_after_the_reversal(engine, method):
    cid = company(engine)
    _spread(engine, cid, method)
    _reverse_and_cancel(engine, cid)
    assert head_of(engine, cid, *WIDGET) == ("6", "72.00")
    card = propose(engine, cid, CORRECTED, "record_bill")
    assert card.status == "card", card.text
    assert _line(card, "Corrects") == ["BILL-2026-00001 (cancelled)"], card.card["lines"]
    assert not [w for w in card.card["warnings"] if DUPLICATE in w], card.card["warnings"]
    out = approvals.approve(engine, card.approval_id, card.digest)
    assert out.status == "committed", (out.status, out.text, out.data)
    assert out.data["number"] == "BILL-2026-00002", out.data
    assert out.text.endswith(" It corrects BILL-2026-00001."), out.text
    stored = _bill_row(engine, cid, "BILL-2026-00002")
    assert stored["corrects_bill_id"] == _bill_row(engine, cid, "BILL-2026-00001")["id"]
    assert stored["status"] == "submitted"
    landed = play(engine, cid, {"receipts": ["GR-2026-00001"], "charge": "50.00", "bill": "BILL-2026-00002"})[1]
    assert landed.data["number"] == "LC-2026-00002", landed.data
    # 50.00 spreads over the 10 received: 6 still on hand take 30.00 into stock, 20.00 goes to cost of goods.
    assert landed_posting(engine, cid, "LC-2026-00002") == [("1300", "debit", "30.00"), ("5100", "debit", "20.00"),
                                                            ("6010", "credit", "50.00")]
    assert head_of(engine, cid, *WIDGET) == ("6", "102.00")
    # 6010: 60.00 billed, 60.00 spread, 60.00 back, 60.00 cancelled, 50.00 billed, 50.00 spread.
    assert balance(engine, cid, "6010") == "0.00"
    # 2100 for the supplier: the receipt's 120.00 and BILL-2026-00002's 50.00; BILL-2026-00001 is closed.
    assert _owed_in_ledger(engine, cid) == "170.00"
    first = _bill_row(engine, cid, "BILL-2026-00001")
    with engine.connect() as conn:
        item = dict(conn.execute(select(supplier_payable).where(
            supplier_payable.c.company_id == cid, supplier_payable.c.source_type == "supplier_bill",
            supplier_payable.c.source_id == first["id"])).mappings().one())
    assert (item["status"], format(item["outstanding"], "f")) == ("reversed", "0.00")
    with engine.connect() as conn:
        audit_rows = conn.execute(select(m.audit_log.c.detail).where(
            m.audit_log.c.company_id == cid, m.audit_log.c.action == "record_bill",
            m.audit_log.c.document_id == stored["id"])).scalars().all()
    assert ['"corrects": "BILL-2026-00001"' in (row or "") for row in audit_rows] == [True], audit_rows
    check_ok(engine, cid)


def test_the_read_back_says_the_same(engine):
    cid = company(engine)
    _spread(engine, cid)
    _reverse_and_cancel(engine, cid)
    _, out = _correct(engine, cid)
    from erpclaw_purchases import bills

    key = _bill_row(engine, cid, "BILL-2026-00002")["operation_key"]
    with engine.connect() as conn:
        again = bills.find_bill_by_key(company_ctx(conn, company_id=cid), key)
    assert again.text == out.text, (again.text, out.text)


def test_corrects_refuses_a_bill_that_stands(engine):
    cid = company(engine)
    _spread(engine, cid)
    refused = _refusal(engine, cid, CORRECTED, "record_bill")
    assert refused.code == "bill_in_landed_cost", (refused.code, refused.message)
    assert refused.message == CANCEL_TEXT, refused.message
    assert refused.data.get("next_action") == "reverse_landed_cost", refused.data
    assert refused.data.get("field") == "corrects", refused.data
    play(engine, cid, BACK, "reverse_landed_cost")
    refused = _refusal(engine, cid, CORRECTED, "record_bill")
    assert refused.code == "bill_not_cancelled", (refused.code, refused.message)
    assert refused.message == ("BILL-2026-00001 is not cancelled; cancel it first, "
                               "then record the bill that corrects it."), refused.message
    assert refused.data.get("field") == "corrects", refused.data


def test_corrects_refuses_a_draft(engine):
    cid = company(engine)
    _spread(engine, cid)
    record_bill(engine, cid, FREIGHT, submit=False)
    refused = _refusal(engine, cid, dict(CORRECTED, corrects="BILL-2026-00002"), "record_bill")
    assert refused.code == "bill_not_cancelled", (refused.code, refused.message)
    assert refused.message.startswith("BILL-2026-00002 is not cancelled;"), refused.message


def test_corrects_once(engine):
    cid = company(engine)
    _spread(engine, cid)
    _reverse_and_cancel(engine, cid)
    _correct(engine, cid)
    refused = _refusal(engine, cid, CORRECTED, "record_bill")
    assert refused.code == "bill_already_corrected", (refused.code, refused.message)
    assert refused.message == "BILL-2026-00001 was corrected by BILL-2026-00002 already.", refused.message
    assert refused.data.get("field") == "corrects", refused.data


def test_a_draft_corrects_once_too(engine):
    cid = company(engine)
    _spread(engine, cid)
    _reverse_and_cancel(engine, cid)
    card, out = _correct(engine, cid, submit=False)
    assert _line(card, "Corrects") == ["BILL-2026-00001 (cancelled)"], card.card["lines"]
    assert out.text.endswith(" It corrects BILL-2026-00001."), out.text
    assert _bill_row(engine, cid, "BILL-2026-00002")["status"] == "draft"
    refused = _refusal(engine, cid, CORRECTED, "record_bill")
    assert refused.code == "bill_already_corrected", (refused.code, refused.message)
    assert refused.message == "BILL-2026-00001 was corrected by the draft BILL-2026-00002 already.", \
        refused.message
    play(engine, cid, {"bill": "BILL-2026-00002"}, "submit_bill")
    assert _bill_row(engine, cid, "BILL-2026-00002")["status"] == "submitted"


def test_a_short_corrects_number_fitting_two_gives_choices(engine):
    cid = company(engine)
    _spread(engine, cid)
    _reverse_and_cancel(engine, cid)
    record_bill(engine, cid, [{"account": "6010", "amount": "15.00"}], day="2025-11-10")
    assert _bill_row(engine, cid, "BILL-2025-00001")["status"] == "submitted"
    out = door.act(engine, "record_bill", dict(CORRECTED, corrects="1"), door.person(engine))
    assert (out["kind"], out["code"], out["field"]) == ("refusal", "bill_unknown", "corrects"), out
    fields = [choice["fields"] for choice in out["choices"]]
    assert sorted(fields, key=lambda f: f["corrects"]) == [
        {"corrects": "BILL-2025-00001"}, {"corrects": "BILL-2026-00001"}], out["choices"]


def test_submit_rechecks_corrects(engine):
    cid = company(engine)
    _spread(engine, cid)
    _reverse_and_cancel(engine, cid)
    _correct(engine, cid, submit=False)
    first = _bill_row(engine, cid, "BILL-2026-00001")
    # No tool moves a cancelled bill back; the row is set back here to show the submit checks again.
    with engine.begin() as conn:
        if not IS_SQLITE_RUN:  # file books carry no trigger to disable
            conn.execute(text("ALTER TABLE purchase_bill DISABLE TRIGGER USER"))
        conn.execute(pt.purchase_bill.update().where(pt.purchase_bill.c.id == first["id"]).values(
            status="submitted"))
        if not IS_SQLITE_RUN:
            conn.execute(text("ALTER TABLE purchase_bill ENABLE TRIGGER USER"))
    refused = _refusal(engine, cid, {"bill": "BILL-2026-00002"}, "submit_bill")
    assert refused.code == "bill_not_cancelled", (refused.code, refused.message)
    assert refused.message.startswith("BILL-2026-00001 is not cancelled;"), refused.message
    assert _bill_row(engine, cid, "BILL-2026-00002")["status"] == "draft"


def test_corrects_only_the_same_supplier(engine):
    cid = company(engine)
    _spread(engine, cid)
    _reverse_and_cancel(engine, cid)
    make_supplier(engine, cid, OTHER)
    refused = _refusal(engine, cid, dict(CORRECTED, supplier=OTHER), "record_bill")
    assert refused.code == "bill_other_supplier", (refused.code, refused.message)
    assert "BILL-2026-00001" in refused.message and SUPPLIER in refused.message, refused.message
    assert refused.data.get("field") == "corrects", refused.data


def test_another_bill_with_the_reference_still_warns(engine):
    cid = company(engine)
    _spread(engine, cid)
    card = propose(engine, cid, {"supplier": SUPPLIER, "lines": [{"account": "6010", "amount": "50.00"}],
                                 "reference": "FRT-881"}, "record_bill")
    assert card.status == "card", card.text
    assert f"{SUPPLIER} already has a bill with reference FRT-881 (BILL-2026-00001). Saving this will create " \
           "another bill with the same reference." in card.card["warnings"], card.card["warnings"]
    assert _line(card, "Corrects") == []
    _reverse_and_cancel(engine, cid)
    _correct(engine, cid)
    card = propose(engine, cid, {"supplier": SUPPLIER, "lines": [{"account": "6010", "amount": "50.00"}],
                                 "reference": "FRT-881"}, "record_bill")
    assert [w for w in card.card["warnings"] if DUPLICATE in w], card.card["warnings"]


def test_the_card_equals_a_plain_bill(engine):
    cid = company(engine)
    setup_books(engine, cid)
    receive_gr(engine, cid, [{"item": "Widget", "quantity": "10", "rate": "12.00"}])
    sell(engine, cid, "Widget", "4", "20.00")
    plain_args = {key: value for key, value in CORRECTED.items() if key != "corrects"}
    plain = propose(engine, cid, plain_args, "record_bill")  # no BILL-2026-00001 yet
    assert plain.status == "card", plain.text
    record_bill(engine, cid, FREIGHT, reference="FRT-881")
    play(engine, cid, LANDED)
    _reverse_and_cancel(engine, cid)
    corrected = propose(engine, cid, CORRECTED, "record_bill")
    assert corrected.status == "card", corrected.text
    shown = dict(corrected.card)
    at = [line[0] for line in shown["lines"]].index("Corrects")
    shown["lines"] = [line for line in shown["lines"] if line[0] != "Corrects"]
    # A figure on a line below "Corrects" sits one line further down on the corrected card.
    shown["amounts"] = [dict(a, index=a["index"] - 1) if a["where"] == "lines" and a["index"] > at else a
                        for a in shown["amounts"]]
    assert shown == plain.card, (shown, plain.card)
    assert len(corrected.card["lines"]) == len(plain.card["lines"]) + 1


def test_cover_and_credit_after_the_reversal_leave_stock_alone(engine):
    cid = company(engine)
    _freight_and_order(engine, cid, quantity="2", rate="30.00")
    play(engine, cid, BACK, "reverse_landed_cost")
    assert head_of(engine, cid, *WIDGET) == ("6", "72.00")
    assert balance(engine, cid, "6010") == "60.00"
    cover = {"bill": "BILL-2026-00001", "order": "PO-2026-00001",
             "lines": [{"bill_line": 1, "item": SERVICE, "quantity": "2", "rate": "30.00"}]}
    play(engine, cid, cover, "cover_bill_with_order")
    _, credit = play(engine, cid, {"bill": "BILL-2026-00001", "lines": [{"bill_line": 1, "quantity": "2"}]},
                     "record_supplier_credit")
    assert credit.status == "committed", credit.text
    # The credit of 2 at 30.00 takes 60.00 back from 6010, which holds the whole bill again after the
    # reversal (60.00 billed, 36.00 to stock, 36.00 back); stock keeps 6 at 72.00, as before the credit.
    assert balance(engine, cid, "6010") == "0.00"
    assert head_of(engine, cid, *WIDGET) == ("6", "72.00")
    # 2100 for the supplier: the receipt's 120.00, the bill's 60.00, less the credit's 60.00.
    assert _owed_in_ledger(engine, cid) == "120.00"
    check_ok(engine, cid)


def test_the_corrected_bill_is_guarded_too(engine):
    cid = company(engine)
    _spread(engine, cid)
    _reverse_and_cancel(engine, cid)
    _correct(engine, cid)
    play(engine, cid, {"receipts": ["GR-2026-00001"], "charge": "50.00", "bill": "BILL-2026-00002"})
    refused = _refusal(engine, cid, {"bill": "BILL-2026-00002"}, "cancel_bill")
    assert refused.code == "bill_in_landed_cost", (refused.code, refused.message)
    assert refused.message == ("BILL-2026-00002 is used by landed cost LC-2026-00002, so it cannot be cancelled. "
                               "Reverse LC-2026-00002 first, then cancel the bill."), refused.message
    cover = {"bill": "BILL-2026-00002", "order": "PO-2026-00001",
             "lines": [{"bill_line": 1, "item": SERVICE, "quantity": "1", "rate": "50.00"}]}
    refused = _refusal(engine, cid, cover, "cover_bill_with_order")
    assert refused.code == "bill_in_landed_cost", (refused.code, refused.message)
    assert "LC-2026-00002" in refused.message, refused.message
    check_ok(engine, cid)
