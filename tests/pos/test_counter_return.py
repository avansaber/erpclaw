"""Counter returns from the receipt to the drawer count."""
import json
from datetime import date, timedelta
from decimal import Decimal

import pytest
from alembic.migration import MigrationContext
from alembic.operations import Operations
from sqlalchemy import func, select

from erpclaw_core import door, models
from erpclaw_core.common import Refusal, company_ctx
from erpclaw_core.documents.registry import resolve
from tests.pos.scenarios import Counter


@pytest.mark.parametrize("goods", [False, True], ids=["service", "goods"])
def test_same_day_return_refunds_once_in_cash(engine, goods):
    """5, 7 and 8. Two partial returns spend successive payments and keep separate receipts."""
    c = Counter(engine).start(with_goods=goods)
    item = "Mug" if goods else "Gift Wrap"
    sale = c.approve(c.sale(lines=[dict(item=item, quantity="3", rate="10")]))["data"]
    from erpclaw_pos.migrations.versions import pos_0002_returns as returns, pos_0003_return_session as paying
    if not goods:
        # Upgrade an existing tender, including its original payment.
        with engine.begin() as conn, Operations.context(MigrationContext.configure(conn)):
            paying.downgrade()
            returns.downgrade()
            returns.upgrade()
            paying.upgrade()
    fields = dict(sale=sale["number"], items=[dict(item=item, quantity="1")], tender="cash")
    first_card = c.act("return_counter_sale", **fields)
    assert "no payment or refund is recorded" not in json.dumps(first_card)
    first = c.approve(first_card)["data"]
    assert first["refund"] == first["payout"] == "10.80"
    assert first["payment"] == sale["tenders"][0]["payment"]
    with engine.connect() as conn:
        rows = conn.execute(select(models.ledger_entry.c.debit, models.ledger_entry.c.credit).select_from(
            models.ledger_entry.join(models.account, models.account.c.id == models.ledger_entry.c.account_id)
            .join(models.posting, models.posting.c.id == models.ledger_entry.c.posting_id)).where(
            models.account.c.number == "1010")).all()
    paid_in, paid_out = (sum(Decimal(row[side]) for row in rows) for side in (0, 1))
    assert paid_in - paid_out == Decimal(sale["total"]) - Decimal("10.80")
    if not goods:
        with engine.begin() as conn, Operations.context(MigrationContext.configure(conn)):
            with pytest.raises(RuntimeError, match="lose a counter return"):
                returns.downgrade()
    if goods:
        from erpclaw_stock import service
        with engine.connect() as conn:
            ctx = company_ctx(conn)
            mug = conn.scalar(select(models.item.c.id).where(models.item.c.name == "Mug"))
            balances = {w["name"]: service.on_hand(ctx, mug, w["id"]) for w in service.warehouses(ctx)}
            assert balances["Shop Front"][0] == 18 and balances["Main"][0] == 5
    assert c.act("return_counter_sale", **(fields | {"items": [dict(item=item, quantity="3")]}))["code"] == "over_credit"
    second = c.play("return_counter_sale", **fields)
    assert second["payment"] == first["payment"]  # the money goes back on the invoice: the payment stays
    assert c.read("get_counter_receipt", sale=first["receipt"])["pdf_url"].endswith(f"/{first['receipt']}.pdf")
    with engine.connect() as conn:
        count = conn.scalar(select(func.count()).select_from(models.posting))
        receipt = resolve(company_ctx(conn), first["receipt"])
        assert receipt.title == "Return" and first["payment"] in receipt.model_dump_json()
        assert "no payment or refund is recorded" not in receipt.model_dump_json()
        assert "no payment or refund is recorded" not in json.dumps(first["rows"])
        assert "10.80" in receipt.model_dump_json() and second["receipt"] != first["receipt"]
    assert c.approve(first_card)["data"] == first
    pending = c.act("return_counter_sale", **fields)
    assert pending["kind"] == "card"
    close = c.play("close_till_session", session=c.session, counted_cash="110.80")
    assert (close["cash_refunds"], close["expected"]) == ("21.60", "110.80")
    assert door.approve(engine, pending["card_id"], pending["digest"], c.owner)["kind"] != "posted"
    # The session of the sale is closed and no other is open: the return has no drawer to leave from.
    shut = c.act("return_counter_sale", **fields)
    assert (shut["code"], shut["text"]) == ("pos_no_session", "Open a till session first.")
    with engine.connect() as conn:
        assert conn.scalar(select(func.count()).select_from(models.posting)) == count


@pytest.mark.parametrize(("exact", "rounded", "delta", "debit", "credit"), [
    ("12.98", "13.00", "0.02", "6511", "1010"),
    ("12.96", "12.95", "0.01", "1010", "4210"),
])
def test_card_return_and_cash_rounding(engine, exact, rounded, delta, debit, credit):
    """6 and 9. The card is exact and close subtracts the rounded cash actually paid out."""
    c = Counter(engine).start()
    sale = c.approve(c.sale(lines=[dict(item="Gift Wrap", quantity="2", rate=exact, taxes=[])],
                            card_amount=exact))["data"]
    fields = dict(sale=sale["number"], tender="card", everything=True)
    over = c.act("return_counter_sale", **fields)
    assert over["code"] == "pos_refund_over_tender"
    assert over["text"] == f"The card paid {exact} on this sale; the return comes to {Decimal(exact) * 2:.2f}."
    card = c.approve(c.act("return_counter_sale", sale=sale["number"], tender="card",
                           items=[dict(item="Gift Wrap", quantity="1")]))
    assert card["data"]["payout"] == exact
    detail = c.read("get_counter_sale", sale=sale["number"])
    assert [(r["tender"], r["refund"], r["payout"]) for r in detail["returns"]] == [("card", exact, exact)]
    listed, = c.sales()
    assert listed["returns"] == detail["returns"]
    assert detail["returns"][0]["receipt"] in c.act("list_counter_sales", session=c.session)["text"]
    assert detail["returns"][0]["receipt"] in c.act("get_counter_sale", sale=sale["number"])["text"]
    assert any(r["account"] == "1015" and r["side"] == "credit" for p in card["ledger"] for r in p["lines"])
    cash = c.approve(c.act("return_counter_sale", **(fields | {"tender": "cash"})))
    assert (cash["data"]["refund"], cash["data"]["payout"]) == (exact, rounded)
    posting, = [p for p in cash["ledger"] if p["voucher_type"] == "pos_rounding"]
    assert [(r["account"], r["side"], r["amount"]) for r in posting["lines"]] == [
        (debit, "debit", delta), (credit, "credit", delta)]
    closing = c.act("close_till_session", session=c.session, counted_cash="100")
    rows = {row["label"]: row["value"] for row in closing["rows"]}
    assert (rows["Card total"], rows["Card refunds"], rows["Net card total"]) == (
        f"{exact} USD", f"{exact} USD", "0.00 USD")
    close = c.approve(closing)["data"]
    assert (close["cash_refunds"], close["expected"], close["difference"]) == (rounded, "100.00", "0.00")
    listed, = c.read("list_till_sessions")["sessions"]
    reported, = c.read("get_report", report="pos_session_report")["sessions"]
    for row in (close, listed, reported):
        assert (row["card_total"], row["card_refunds"], row["net_card_total"]) == (exact, exact, "0.00")
    assert f"Card refunds {exact} USD" in c.act("list_till_sessions")["text"]


def test_second_refusal_names_what_was_paid_and_what_is_left(engine):
    c = Counter(engine).start()
    sale = c.approve(c.sale(lines=[dict(item="Gift Wrap", quantity="3", rate="10", taxes=[])],
                            card_amount="20.00", cash_tendered="10.00"))["data"]
    one = dict(sale=sale["number"], tender="cash", items=[dict(item="Gift Wrap", quantity="0.5")])
    c.play("return_counter_sale", **one)
    over = c.act("return_counter_sale", **(one | {"items": [dict(item="Gift Wrap", quantity="1")]}))
    assert over["text"] == "The cash paid 10.00 on this sale, with 5.00 left to refund; the return comes to 10.00."


@pytest.mark.parametrize("stored_before", [False, True], ids=["new", "stored before"])
def test_the_return_receipt_keeps_the_cost_to_the_business(engine, stored_before):
    """The customer reads what came back and what was paid out, never the cost, warehouse or account."""
    from erpclaw_pos import tables as pt

    c = Counter(engine).start(with_goods=True)
    sale = c.approve(c.sale(lines=[dict(item="Mug", quantity="3")]))["data"]
    card = c.approve(c.act("return_counter_sale", sale=sale["number"], tender="cash",
                           items=[dict(item="Mug", quantity="1")]))
    returned = card["data"]
    if stored_before:  # a return saved with the approver's rows alone
        with engine.begin() as conn:
            details = json.loads(conn.scalar(select(pt.sale_return.c.details)))
            details.pop("lines", None)
            assert any(row["label"] == "Back into stock" for row in details["rows"])
            conn.execute(pt.sale_return.update().values(details=json.dumps(details)))
    with engine.connect() as conn:
        receipt = resolve(company_ctx(conn), returned["receipt"])
    body = receipt.model_dump_json()
    for secret in ("Back into stock", "4.00", "Shop Front", "1010", "outstanding", "against"):
        assert secret not in body, secret
    for value in ("Mug", "10.00", "0.80", "10.80", "Total", "Cash" if stored_before else "cash", "Payout", "Rounding"):
        assert value.lower() in body.lower(), value
    if not stored_before:
        line, = receipt.lines
        assert (line.item, str(line.quantity), str(line.rate), str(line.amount)) == ("Mug", "1", "10.00", "10.00")


def test_discounted_sale_return_receipt_names_the_discount(engine):
    """A discounted sale's return receipt carries a discount row: the line amount is under its rate."""
    c = Counter(engine).start()
    sale = c.approve(c.sale(lines=[dict(item="Gift Wrap", quantity="3", rate="10", taxes=[])],
                            discount_percent="10"))["data"]
    returned = c.approve(c.act("return_counter_sale", sale=sale["number"], tender="cash", everything=True))["data"]
    assert (returned["refund"], returned["payout"]) == ("27.00", "27.00")
    with engine.connect() as conn:
        receipt = resolve(company_ctx(conn), returned["receipt"])
    line, = receipt.lines
    assert (line.item, line.quantity, line.rate, line.amount) == ("Gift Wrap", "3", "10.00", "27.00")
    rows = {row["label"]: row["value"] for row in receipt.table.rows}
    assert rows["Discount"] == "3.00 USD, already off the lines"


def receipt_rows(engine, number):
    with engine.connect() as conn:
        receipt = resolve(company_ctx(conn), number)
    return {row["label"]: row["value"] for row in receipt.table.rows}


def test_undiscounted_rounded_lines_return_receipt_has_no_discount_row(engine):
    """A line amount rounded to the currency is not a discount, on one line or summed over several."""
    c = Counter(engine).start()
    for count, quantity, rate, refund in ((1, "1.5", "0.99", "1.49"), (2, "1.5", "0.99", "2.98"),
                                          (3, "1.2", "0.02", "0.06")):
        line = dict(item="Gift Wrap", quantity=quantity, rate=rate, taxes=[])
        sale = c.approve(c.sale(lines=[line] * count))["data"]
        returned = c.play("return_counter_sale", sale=sale["number"], tender="cash", everything=True)
        assert returned["refund"] == refund
        rows = receipt_rows(engine, returned["receipt"])
        assert "Discount" not in rows, (count, quantity, rate, rows)


def test_undiscounted_part_return_receipt_has_no_discount_row(engine):
    """A part return's amount is a rounded share of the line, above or below quantity times rate."""
    c = Counter(engine).start()
    for rate, refunds in (("3.3333", ("3.33", "3.34")), ("6.6667", ("6.67", "6.66"))):
        sale = c.approve(c.sale(lines=[dict(item="Gift Wrap", quantity="3", rate=rate, taxes=[])]))["data"]
        for refund in refunds:
            returned = c.play("return_counter_sale", sale=sale["number"], tender="cash",
                              items=[dict(item="Gift Wrap", quantity="1")])
            assert returned["refund"] == refund
            rows = receipt_rows(engine, returned["receipt"])
            assert "Discount" not in rows, (rate, refund, rows)


def test_part_return_of_a_discounted_sale_says_so_without_a_figure(engine):
    """No stored figure is the discount of a part, so each part's receipt names the discount in words."""
    from erpclaw_pos import tables as pt

    c = Counter(engine).start()
    sale = c.approve(c.sale(lines=[dict(item="Gift Wrap", quantity="3", rate="10", taxes=[])],
                            discount_amount="3"))["data"]
    one = c.play("return_counter_sale", sale=sale["number"], tender="cash",
                 items=[dict(item="Gift Wrap", quantity="1")])
    rest = c.play("return_counter_sale", sale=sale["number"], tender="cash", everything=True)
    assert (one["refund"], rest["refund"]) == ("9.00", "18.00")
    for returned in (one, rest):
        assert receipt_rows(engine, returned["receipt"])["Discount"] == "the sale's discount, already off the lines"
    with engine.begin() as conn:  # a return saved without its lines
        where = pt.sale_return.c.number == one["receipt"]
        details = json.loads(conn.scalar(select(pt.sale_return.c.details).where(where)))
        del details["lines"]
        conn.execute(pt.sale_return.update().where(where).values(details=json.dumps(details)))
    # No line is shown here, so the words point at the total.
    assert receipt_rows(engine, one["receipt"])["Discount"] == "the sale's discount, already off the total"


@pytest.mark.parametrize(("back", "tax"), [
    (dict(everything=True), "Sales Tax on 30.00 = 2.40"),
    (dict(items=[dict(item="Gift Wrap", quantity="1")]), "Sales Tax on 10.00 = 0.80"),
], ids=["full", "part"])
def test_taxed_return_receipt_carries_the_tax_row(engine, back, tax):
    """The customer reads the tax that came back with the goods."""
    from erpclaw_pos import tables as pt
    from erpclaw_pos.receipt import return_model

    c = Counter(engine).start()
    sale = c.approve(c.sale(lines=[dict(item="Gift Wrap", quantity="3", rate="10")]))["data"]
    number = c.play("return_counter_sale", sale=sale["number"], tender="cash", **back)["receipt"]
    with engine.connect() as conn:
        returned = conn.execute(select(pt.sale_return).where(pt.sale_return.c.number == number)).mappings().one()
        model = return_model(company_ctx(conn), number, returned)
    assert [row for row in model["table"]["rows"] if row["label"] == "Tax"] == [{"label": "Tax", "value": tax}]


def test_untaxed_return_receipt_carries_no_tax_row(engine):
    """Nothing was taxed, so the receipt drops the Tax row with the approver's notice."""
    c = Counter(engine).start()
    sale = c.approve(c.sale(lines=[dict(item="Gift Wrap", quantity="1", rate="10", taxes=[])]))["data"]
    returned = c.approve(c.act("return_counter_sale", sale=sale["number"], tender="cash", everything=True))["data"]
    assert returned["refund"] == "10.00"
    with engine.connect() as conn:
        receipt = resolve(company_ctx(conn), returned["receipt"])
    body = receipt.model_dump_json()
    assert all(row["label"] != "Tax" for row in receipt.table.rows), body
    assert "No tax" not in body and "no tax is owed" not in body


def test_full_cash_return_leaves_no_standing_payment(engine):
    """Returning a sale in full gives the money back on the invoice and credits it: the payment stays, and
    nothing is left to return."""
    from erpclaw_pos import tables as pt
    from erpclaw_sales import tables as st

    c = Counter(engine).start()
    sale = c.approve(c.sale(lines=[dict(item="Gift Wrap", quantity="1", rate="10")]))["data"]
    card = c.act("return_counter_sale", sale=sale["number"], everything=True, tender="cash")
    assert "no payment or refund is recorded" not in json.dumps(card)
    first = c.approve(card)["data"]
    assert (first["refund"], first["payout"]) == ("10.80", "10.80")
    assert first["refund_number"].startswith("REF-") and first["payment"] == sale["tenders"][0]["payment"]
    assert "new_payment" not in first and "reversed" not in first
    assert c.approve(card)["data"] == first
    with engine.connect() as conn:
        assert conn.scalar(select(pt.tender.c.standing_payment)) == first["payment"]
        inv = conn.execute(select(st.invoice.c.number, st.invoice.c.status, st.invoice.c.outstanding).where(
            st.invoice.c.id == sale["invoice_id"])).one()
        assert (inv.status, str(inv.outstanding)) == ("credited", "0.00")
        receipt = resolve(company_ctx(conn), first["receipt"])
        assert receipt.title == "Return"
        assert first["refund_number"] in receipt.model_dump_json()
        assert "no payment or refund is recorded" not in receipt.model_dump_json()
        count = conn.scalar(select(func.count()).select_from(models.posting))
    again = c.act("return_counter_sale", sale=sale["number"], everything=True, tender="cash")
    assert (again["code"], again["text"]) == (
        "nothing_to_credit", f"Everything on {inv.number} has already been credited.")
    with engine.connect() as conn:
        assert conn.scalar(select(func.count()).select_from(models.posting)) == count


def test_return_of_yesterdays_sale_goes_back_in_the_open_session(engine):
    """A sale from an earlier books date is returned at the till: the money leaves the open session."""
    from erpclaw_pos import tables as pt

    c = Counter(engine).start()
    sale = c.approve(c.sale(lines=[dict(item="Gift Wrap", quantity="1", rate="10")]))["data"]
    yesterday = date.fromisoformat(sale["date"]) - timedelta(days=1)
    with engine.begin() as conn:
        conn.execute(pt.sale.update().where(pt.sale.c.number == sale["number"]).values(date=yesterday))
    returned = c.play("return_counter_sale", sale=sale["number"], everything=True, tender="cash")
    assert (returned["refund"], returned["payout"]) == ("10.80", "10.80")
    close = c.play("close_till_session", session=c.session, counted_cash="100.00")
    assert (close["cash_sales"], close["cash_refunds"], close["expected"]) == ("10.80", "10.80", "100.00")


def test_receipt_unknown_numbers_keep_the_sale_refusal(engine):
    """The receipt tool keeps its sale refusal; the documents hub keeps its own."""
    c = Counter(engine).start()
    for number in ("PS-2026-99999", "PS-2026-99999-R1"):
        out = c.act("get_counter_receipt", sale=number)
        assert out["code"] == "pos_sale_unknown"
        assert out["text"] == f"There is no counter sale {number}."
        with engine.connect() as conn:
            with pytest.raises(Refusal) as error:
                resolve(company_ctx(conn), number)
        assert error.value.code == "document_unknown"


def test_return_rounding_resolves_to_its_number(engine):
    """A return's rounding posting resolves to the return number, and a sale's to the sale number."""
    from erpclaw_core.plugins import call_service
    from erpclaw_pos import tables as pt

    c = Counter(engine).start()
    sale = c.approve(c.sale(lines=[dict(item="Gift Wrap", quantity="1", rate="12.98", taxes=[])]))["data"]
    returned = c.approve(c.act("return_counter_sale", sale=sale["number"], everything=True, tender="cash"))
    assert returned["data"]["payout"] == "13.00"
    with engine.connect() as conn:
        sale_id = conn.scalar(select(pt.sale.c.id).where(pt.sale.c.number == sale["number"]))
        return_row = conn.execute(select(pt.sale_return.c.id).where(
            pt.sale_return.c.number == returned["data"]["receipt"])).one()
    pairs = [{"voucher_type": "pos_rounding", "voucher_id": sale_id},
             {"voucher_type": "pos_rounding", "voucher_id": return_row.id}]
    with engine.connect() as conn:
        ctx = company_ctx(conn)
        out = call_service(ctx, "reports", "pos.voucher_numbers", {"pairs": pairs})
        assert {row["voucher_id"]: row["number"] for row in out["numbers"]} == {
            sale_id: sale["number"], return_row.id: returned["data"]["receipt"]}
        by_return = call_service(ctx, "reports", "pos.voucher_numbers",
                                 {"number": returned["data"]["receipt"]})
        by_sale = call_service(ctx, "reports", "pos.voucher_numbers", {"number": sale["number"]})
    assert by_return["posting"] == {"voucher_type": "pos_rounding", "voucher_id": return_row.id}
    assert by_sale["posting"] == {"voucher_type": "pos_rounding", "voucher_id": sale_id}
