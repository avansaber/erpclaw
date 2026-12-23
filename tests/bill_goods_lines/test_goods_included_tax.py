"""A tax included in an order's price is never filled into the bill of its goods.

Goods go into stock at the order's price, so a tax claimed out of that price leaves the same amount as a price
difference. The demo books with a 10% purchase tax included in the price and a stock item. Every write goes through
the card path, and each posting is read back line by line.
"""
from __future__ import annotations

from decimal import Decimal
from itertools import permutations

import pytest
from sqlalchemy import select

from conftest import drop_everything, empty_books
from erpclaw_core import db, door, setup
from erpclaw_core import models as m
from erpclaw_core.common import company_ctx
from erpclaw_purchases import order_tables as ot
from erpclaw_purchases import tables as t
from erpclaw_purchases.match import read_settings
from erpclaw_stock import service as stock

SUPPLIER = "Copperline Metals"
ROD = "Brass Rod"


class Books:
    def __init__(self, engine):
        self.engine, self.owner = engine, door.person(engine)

    def card(self, action, **fields) -> dict:
        card = door.act(self.engine, action, fields, self.owner)
        assert card["kind"] == "card", card
        return card

    def approve(self, card) -> dict:
        posted = door.approve(self.engine, card["card_id"], card["digest"], self.owner)
        assert posted["kind"] == "posted", posted
        return posted

    def play(self, action, **fields) -> dict:
        return self.approve(self.card(action, **fields))

    def set_up(self):
        self.play("add_supplier", name=SUPPLIER)
        self.play("add_tax_rate", name="INCL10", kind="purchase", rate="10", price_included=True)
        self.play("add_item", name=ROD, price="11.00", unit="each", kind="stock", valuation_method="fifo")

    def order(self, quantity="10", *taxes) -> str:
        line = {"item": ROD, "quantity": quantity, "rate": "11.00"}
        if taxes:
            line["taxes"] = list(taxes)
        return self.play("create_purchase_order", supplier=SUPPLIER, delivery_date="2026-11-20",
                         lines=[line])["data"]["number"]

    def receive(self, number, quantity="10"):
        out = door.act(self.engine, "receive_purchase_order",
                       {"order": number, "lines": [{"line": 1, "received": quantity}]}, self.owner)
        if out["kind"] == "card":
            out = self.approve(out)
        assert out["kind"] == "posted", out

    def bill_card(self, number, quantity="10", **more) -> dict:
        return self.card("record_bill", supplier=SUPPLIER,
                         lines=[{"item": ROD, "quantity": quantity, "order": number, **more}])

    def bill(self, number, quantity="10", **more) -> dict:
        card = self.bill_card(number, quantity, **more)
        self.approve(card)
        return card

    def posted(self, voucher_type) -> list[tuple[str, str, str]]:
        """(account, side, amount) of the newest posting of the voucher type."""
        with self.engine.connect() as conn:
            posting = conn.execute(select(m.posting.c.id).where(m.posting.c.voucher_type == voucher_type)
                                   .order_by(m.posting.c.seq.desc()).limit(1)).scalar_one()
            rows = conn.execute(select(m.account.c.name, m.ledger_entry.c.debit, m.ledger_entry.c.credit).join(
                m.ledger_entry, m.ledger_entry.c.account_id == m.account.c.id).where(
                m.ledger_entry.c.posting_id == posting)).all()
        return sorted((name, "debit", str(debit)) if Decimal(str(debit)) else (name, "credit", str(credit))
                      for name, debit, credit in rows)

    def balance(self, account) -> Decimal:
        """Debits less credits on one account."""
        with self.engine.connect() as conn:
            rows = conn.execute(select(m.ledger_entry.c.debit, m.ledger_entry.c.credit).join(
                m.account, m.account.c.id == m.ledger_entry.c.account_id).where(m.account.c.name == account)).all()
        return sum((Decimal(str(d)) - Decimal(str(c)) for d, c in rows), Decimal(0))

    def on_hand(self) -> tuple[Decimal, Decimal]:
        with self.engine.connect() as conn:
            ctx = company_ctx(conn)
            item = conn.execute(select(m.item.c.id).where(m.item.c.name == ROD)).scalar_one()
            held = stock.stock_on_hand(ctx, item, None)["warehouses"]
        return (sum((Decimal(str(w["qty"])) for w in held), Decimal(0)),
                sum((Decimal(str(w["value"])) for w in held), Decimal(0)))


def _rows(card) -> dict[str, str]:
    return {row["label"]: row["value"] for row in card["rows"]}


def _filled(card) -> dict[str, str]:
    return {p["field"]: p["value"] for p in card.get("filled_in", [])}


RECEIVED = "Stock Received Not Billed"
INPUT = "Tax payable — INCL10"
VARIANCE = "Purchase Price Variance"


@pytest.fixture
def books(engine, monkeypatch):
    monkeypatch.setenv("ERPCLAW_TODAY", "2026-11-15")
    made = Books(engine)
    made.set_up()
    return made


def _payable(rows) -> str:
    return next(name for name, side, _ in rows if side == "credit")


def _not_filled(number, named="INCL10") -> str:
    return (f"The order's tax on {number} line 1 ({named}) is not filled in: the price includes tax, and the goods "
            "go into stock at that price. Should this bill claim it? Then name it for this line; it shows as a price "
            "difference.")


def _goods_first_or_bill_first(books, number, goods_first, **more) -> dict:
    """The goods received and billed, in either order; the bill's card."""
    if goods_first:
        books.receive(number)
        return books.bill(number, **more)
    card = books.bill(number, **more)
    books.receive(number)
    return card


def _claims(amount="10.00", named="INCL10") -> str:
    return f"The price includes {named}. The goods came in without it, so this bill claims {amount}."


@pytest.mark.parametrize("goods_first", [True, False], ids=["goods-first", "bill-first"])
def test_an_included_tax_is_filled_into_a_goods_bill_whose_goods_came_in_without_it(books, goods_first):
    books.play("set_match_tolerances", bill_needs_receipt=False)
    number = books.order("10", "INCL10")
    books.play("set_policy_limit", amount="500.00")  # the card is still asked for within the limit

    card = _goods_first_or_bill_first(books, number, goods_first)

    assert (card.get("warnings") or []) == ([_claims()] if goods_first else [])
    assert _filled(card)["lines.0.taxes"] == "INCL10"
    posted = books.posted("supplier_bill")
    assert posted == sorted([(RECEIVED, "debit", "100.00"), (INPUT, "debit", "10.00"),
                             (_payable(posted), "credit", "110.00")])
    assert books.balance(RECEIVED) == books.balance(VARIANCE) == 0
    assert books.balance(INPUT) == Decimal("10.00")
    assert books.on_hand() == (Decimal("10"), Decimal("100.00"))


@pytest.mark.parametrize("goods_first", [True, False], ids=["goods-first", "bill-first"])
def test_an_included_tax_the_owner_names_is_claimed_and_shows_as_a_price_difference(books, goods_first):
    books.play("set_match_tolerances", bill_needs_receipt=False)
    number = books.order("10", "INCL10")

    card = _goods_first_or_bill_first(books, number, goods_first, taxes=["INCL10"])

    assert not card.get("warnings") or _not_filled(number) not in card["warnings"]
    posted = books.posted("supplier_bill")
    assert posted == sorted([(RECEIVED, "debit", "100.00"), (INPUT, "debit", "10.00"),
                             (_payable(posted), "credit", "110.00")])
    assert books.balance(RECEIVED) == books.balance(VARIANCE) == 0
    assert books.on_hand() == (Decimal("10"), Decimal("100.00"))


def test_an_included_tax_given_a_rate_after_goods_that_came_in_at_0_percent_is_not_filled_into_their_bill(
        books, monkeypatch):
    books.play("add_tax_rate", name="RED", kind="purchase", rate="0", price_included=True)
    books.play("set_match_tolerances", bill_needs_receipt=False)
    number = books.order("10", "RED")
    books.receive(number)
    books.play("change_tax_rate", tax="RED", rate="10", start="2026-11-20")
    monkeypatch.setenv("ERPCLAW_TODAY", "2026-11-25")

    card = books.bill(number)

    assert card["warnings"] == [_not_filled(number, "RED")]
    assert "lines.0.taxes" not in _filled(card)
    posted = books.posted("supplier_bill")
    assert posted == sorted([(RECEIVED, "debit", "110.00"), (_payable(posted), "credit", "110.00")])
    assert books.balance(RECEIVED) == books.balance(VARIANCE) == books.balance("Tax payable — RED") == 0
    assert books.on_hand() == (Decimal("10"), Decimal("110.00"))


def test_a_bill_first_on_a_day_its_tax_has_a_rate_claims_it_though_the_order_had_0_percent(books, monkeypatch):
    books.play("add_tax_rate", name="RED", kind="purchase", rate="0", price_included=True)
    books.play("set_match_tolerances", bill_needs_receipt=False)
    number = books.order("10", "RED")
    books.play("change_tax_rate", tax="RED", rate="10", start="2026-11-20")
    monkeypatch.setenv("ERPCLAW_TODAY", "2026-11-25")

    card = books.bill(number)
    books.receive(number)

    assert not card.get("warnings")
    assert _filled(card)["lines.0.taxes"] == "RED"
    posted = books.posted("supplier_bill")
    assert posted == sorted([(RECEIVED, "debit", "100.00"), ("Tax payable — RED", "debit", "10.00"),
                             (_payable(posted), "credit", "110.00")])
    assert books.balance(RECEIVED) == books.balance(VARIANCE) == 0
    assert books.balance("Tax payable — RED") == Decimal("10.00")
    assert books.balance(_payable(posted)) == -Decimal("110.00")
    assert books.on_hand() == (Decimal("10"), Decimal("100.00"))


def test_goods_and_bill_on_a_day_the_tax_has_a_rate_leave_it_out_and_claim_it_though_the_order_had_0_percent(
        books, monkeypatch):
    books.play("add_tax_rate", name="RED", kind="purchase", rate="0", price_included=True)
    number = books.order("10", "RED")
    books.play("change_tax_rate", tax="RED", rate="10", start="2026-11-20")
    monkeypatch.setenv("ERPCLAW_TODAY", "2026-11-25")

    books.receive(number)
    card = books.bill(number)

    assert _not_filled(number, "RED") not in (card.get("warnings") or [])
    assert card["warnings"] == [_claims(named="RED")]
    assert _filled(card)["lines.0.taxes"] == "RED"
    assert books.balance(RECEIVED) == books.balance(VARIANCE) == 0
    assert books.balance("Tax payable — RED") == Decimal("10.00")
    assert books.on_hand() == (Decimal("10"), Decimal("100.00"))


def test_part_deliveries_returns_and_their_bills_leave_nothing_in_received_not_billed(books):
    number = books.order("10", "INCL10")
    books.receive(number, "4")
    books.receive(number, "6")
    books.play("return_to_supplier", receipt="PRN-2026-00001", lines=[{"line": 1, "quantity": "1"}])

    books.bill(number, "3")
    books.bill(number, "6")

    assert books.balance(RECEIVED) == books.balance(VARIANCE) == 0
    assert books.balance(INPUT) == Decimal("9.00")
    assert books.on_hand() == (Decimal("9"), Decimal("90.00"))


def test_an_included_tax_put_on_the_order_after_the_goods_is_not_filled_either(books):
    number = books.order("10")
    books.receive(number)
    books.play("change_purchase_order", order=number, lines=[{"line": 1, "taxes": ["INCL10"]}])

    card = books.bill(number)

    assert card["warnings"] == [_not_filled(number)]
    assert books.balance(RECEIVED) == books.balance(VARIANCE) == 0


@pytest.mark.parametrize("name, how, claimed", [
    ("VAT10", {"rate": "10"}, "11.00"), ("LEVY2", {"fixed": "2.00"}, "20.00"), ("ZERO0", {"rate": "0"}, "0"),
    ("ZEROIN", {"rate": "0", "price_included": True}, "0")], ids=["added", "fixed", "zero", "zero-included"])
def test_added_fixed_and_zero_taxes_are_still_filled_into_a_goods_bill(books, name, how, claimed):
    books.play("add_tax_rate", name=name, kind="purchase", **how)
    number = books.order("10", name)
    books.receive(number)

    card = books.bill(number)

    assert _filled(card)["lines.0.taxes"] == name
    assert not [words for words in card.get("warnings") or [] if "is not filled in" in words]
    posted = books.posted("supplier_bill")
    tax = [(f"Tax payable — {name}", "debit", claimed)] if claimed != "0" else []
    total = str(Decimal("110.00") + Decimal(claimed))
    assert posted == sorted([(RECEIVED, "debit", "110.00"), *tax, (_payable(posted), "credit", total)])
    assert books.balance(RECEIVED) == books.balance(VARIANCE) == 0


def test_an_added_tax_beside_an_included_one_is_filled_with_it(books):
    books.play("add_tax_rate", name="VAT5", kind="purchase", rate="5")
    number = books.order("10", "INCL10", "VAT5")
    books.receive(number)

    card = books.bill(number)

    assert card["warnings"] == [_claims(named="INCL10, VAT5")]
    assert _filled(card)["lines.0.taxes"] == "INCL10, VAT5"
    assert books.balance(RECEIVED) == books.balance(VARIANCE) == 0
    assert books.balance(INPUT) == Decimal("10.00")
    assert books.balance("Tax payable — VAT5") == Decimal("5.00")
    assert books.on_hand() == (Decimal("10"), Decimal("100.00"))


def test_a_service_line_takes_every_tax_of_its_order_line(books):
    books.play("add_tax_rate", name="VAT5", kind="purchase", rate="5")
    books.play("add_item", name="Survey Hour", price="11.00")
    number = books.play("create_purchase_order", supplier=SUPPLIER, delivery_date="2026-11-20", lines=[
        {"item": "Survey Hour", "quantity": "10", "rate": "11.00", "account": "6200",
         "taxes": ["INCL10", "VAT5"]}])["data"]["number"]

    card = books.card("record_bill", supplier=SUPPLIER,
                      lines=[{"item": "Survey Hour", "quantity": "10", "order": number}])
    books.approve(card)

    assert _filled(card)["lines.0.taxes"] == "INCL10, VAT5"
    posted = books.posted("supplier_bill")
    assert [(name, amount) for name, side, amount in posted if side == "credit"] == [(_payable(posted), "115.00")]
    assert (books.balance(INPUT), books.balance("Tax payable — VAT5")) == (Decimal("10.00"), Decimal("5.00"))
    assert books.balance(RECEIVED) == books.balance(VARIANCE) == 0


@pytest.fixture
def us_books(monkeypatch):
    monkeypatch.setenv("ERPCLAW_TODAY", "2026-11-15")
    eng = empty_books()
    setup.create_own_books(eng)
    db.mark_demo(eng, db.EVAL_MARK)
    made = Books(eng)
    try:
        made.play("set_up_company", name="US Co", currency="USD", country="US")
        made.set_up()
        yield made
    finally:
        drop_everything(eng)
        eng.dispose()


def test_us_books_keep_the_tax_in_the_cost_and_say_the_orders_tax_is_not_used(us_books):
    number = us_books.order("10", "INCL10")
    us_books.receive(number)
    assert us_books.on_hand() == (Decimal("10"), Decimal("110.00"))
    us_books.play("set_policy_limit", amount="500.00")

    card = us_books.bill(number)

    assert card["warnings"] == [
        f"The tax on {number} line 1 (INCL10) is in the order's price already, so there is nothing to add: bill "
        "at the order's rate."]
    posted = us_books.posted("supplier_bill")
    assert posted == sorted([(RECEIVED, "debit", "110.00"), (_payable(posted), "credit", "110.00")])


def test_us_books_bill_an_order_with_an_added_tax_at_the_untaxed_price_and_say_why(us_books):
    us_books.play("add_tax_rate", name="VAT10", kind="purchase", rate="10")
    number = us_books.play("create_purchase_order", supplier=SUPPLIER, delivery_date="2026-11-20",
                           lines=[{"item": ROD, "quantity": "10", "rate": "10.00",
                                   "taxes": ["VAT10"]}])["data"]["number"]
    us_books.receive(number)

    card = us_books.bill(number)

    assert card["warnings"] == [_us_added(number)]
    posted = us_books.posted("supplier_bill")
    assert posted == sorted([(RECEIVED, "debit", "100.00"), (_payable(posted), "credit", "100.00")])


def _us_added(number) -> str:
    return (f"The tax on {number} line 1 (VAT10) is not used: on a US bill sales tax is part of the cost. If the "
            "supplier charged it, add a second line to this bill: an expense account with the tax as its amount.")


def _us_order(books) -> str:
    books.play("add_tax_rate", name="VAT10", kind="purchase", rate="10")
    return books.play("create_purchase_order", supplier=SUPPLIER, delivery_date="2026-11-20",
                      lines=[{"item": ROD, "quantity": "10", "rate": "10.00", "taxes": ["VAT10"]}])["data"]["number"]


def test_us_books_bill_an_added_tax_at_the_price_with_it_after_widening_the_tolerance(us_books):
    number = _us_order(us_books)
    us_books.receive(number)
    assert us_books.on_hand() == (Decimal("10"), Decimal("100.00"))

    us_books.play("set_match_tolerances", price_percent="10")
    us_books.bill(number, rate="11.00")

    posted = us_books.posted("supplier_bill")
    assert posted == sorted([(RECEIVED, "debit", "100.00"), (VARIANCE, "debit", "10.00"),
                             (_payable(posted), "credit", "110.00")])
    assert us_books.balance(RECEIVED) == 0


def test_us_books_bill_an_added_tax_as_a_second_line_of_the_bill(us_books):
    number = _us_order(us_books)
    us_books.receive(number)

    us_books.play("record_bill", supplier=SUPPLIER, lines=[
        {"item": ROD, "quantity": "10", "order": number}, {"account": "Office Supplies", "amount": "10.00"}])

    posted = us_books.posted("supplier_bill")
    assert posted == sorted([(RECEIVED, "debit", "100.00"), ("Office Supplies", "debit", "10.00"),
                             (_payable(posted), "credit", "110.00")])
    assert us_books.balance(RECEIVED) == us_books.balance(VARIANCE) == 0
    with us_books.engine.connect() as conn:
        assert read_settings(company_ctx(conn))["price_pct"] == 0


def test_us_books_put_an_added_tax_into_the_order_price_before_the_goods_arrive(us_books):
    number = _us_order(us_books)
    us_books.play("change_purchase_order", order=number, lines=[{"line": 1, "rate": "11.00", "taxes": []}])
    us_books.receive(number)
    assert us_books.on_hand() == (Decimal("10"), Decimal("110.00"))

    us_books.bill(number)

    posted = us_books.posted("supplier_bill")
    assert posted == sorted([(RECEIVED, "debit", "110.00"), (_payable(posted), "credit", "110.00")])


def _us_in_price(number, named="INCL10") -> str:
    return (f"The tax on {number} line 1 ({named}) is in the order's price already, so there is nothing to add: "
            "bill at the order's rate.")


def _make_older(books, number) -> None:
    """Make an order as the books made it before its lines kept their tax ids."""
    with books.engine.begin() as conn:
        conn.execute(ot.purchase_order_line.update().where(ot.purchase_order_line.c.order_id.in_(
            select(ot.purchase_order.c.id).where(ot.purchase_order.c.number == number))).values(taxes=None))


def _us_received(books, *taxes) -> str:
    number = books.order("10", *taxes)
    books.receive(number)
    return number


def test_us_books_say_an_included_tax_is_in_the_price_after_it_is_switched_off(us_books):
    number = _us_received(us_books, "INCL10")
    us_books.play("change_tax_rate", tax="INCL10", active=False)
    us_books.play("set_policy_limit", amount="500.00")

    card = us_books.bill(number)

    assert card["warnings"] == [_us_in_price(number)]
    posted = us_books.posted("supplier_bill")
    assert posted == sorted([(RECEIVED, "debit", "110.00"), (_payable(posted), "credit", "110.00")])


def test_us_books_say_only_the_added_tax_goes_on_a_second_line(us_books):
    us_books.play("add_tax_rate", name="VAT10", kind="purchase", rate="10")
    number = _us_received(us_books, "INCL10", "VAT10")

    card = us_books.bill_card(number)

    assert card["warnings"] == [
        f"The tax on {number} line 1 (INCL10, VAT10) is not used on a US bill. Part of it is in the order's price "
        "already. If the supplier charged the rest, add only that as a second line: an expense account with it as "
        "its amount."]


def test_us_books_say_they_cannot_tell_whether_a_switched_off_pair_adds_tax(us_books):
    us_books.play("add_tax_rate", name="VAT10", kind="purchase", rate="10")
    number = _us_received(us_books, "INCL10", "VAT10")
    _make_older(us_books, number)
    us_books.play("change_tax_rate", tax="INCL10", active=False)

    card = us_books.bill_card(number)

    assert card["warnings"] == [
        f"The tax on {number} line 1 is not used on a US bill. The books cannot tell if any of it "
        "was added on top of the order's price. Only a tax added on top goes on a second line, on an expense "
        "account."]


@pytest.mark.parametrize("taxes, off, said", [
    (["VAT10"], False, "If charged, put it in the order line's price, with no tax, before goods arrive."),
    (["INCL10", "VAT10"], False, "Part is in the price. Put the rest, if charged, in the order price before goods "
                                 "arrive."),
    (["INCL10", "VAT10"], True, "The books cannot tell if any was added. If so, put it in the order price before "
                                "goods arrive.")], ids=["added", "both", "cannot-tell"])
def test_us_books_that_bill_only_from_orders_are_not_sent_to_a_second_line(us_books, taxes, off, said):
    us_books.play("add_tax_rate", name="VAT10", kind="purchase", rate="10")
    number = _us_received(us_books, *taxes)
    if off:
        _make_older(us_books, number)
        us_books.play("change_tax_rate", tax="INCL10", active=False)
    us_books.play("set_match_tolerances", bill_needs_order=True)

    card = us_books.bill_card(number)

    named = "" if off else f" ({', '.join(taxes)})"
    assert card["warnings"] == [
        f"The tax on {number} line 1{named} is not used on a US bill. These books bill only from "
        f"orders, so no second line. {said}"]
    refused = door.act(us_books.engine, "record_bill", {"supplier": SUPPLIER, "lines": [
        {"item": ROD, "quantity": "10", "order": number}, {"account": "Office Supplies", "amount": "10.00"}]},
        us_books.owner)
    assert refused["kind"] != "card" and "these books bill only from purchase orders" in refused["text"], refused


def _stored_notes(books) -> list:
    with books.engine.connect() as conn:
        return conn.execute(select(t.purchase_bill_line.c.note)).scalars().all()


@pytest.mark.parametrize("taxes", [["INCL10"], []], ids=["order-tax", "no-order-tax"])
def test_a_goods_line_keeps_its_note(books, taxes):
    number = books.order("4", *taxes)
    books.receive(number, "4")

    card = books.bill(number, "4", note="for the Miller roof job")

    assert _rows(card)[ROD].endswith(", for the Miller roof job")
    assert _stored_notes(books) == ["for the Miller roof job"]


def test_a_warning_about_the_orders_tax_does_not_become_the_note(us_books):
    number = us_books.order("4", "INCL10")
    us_books.receive(number, "4")
    us_books.play("set_policy_limit", amount="500.00")

    card = us_books.bill(number, "4", note="for the Miller roof job")

    assert card["warnings"] and _rows(card)[ROD].endswith(", for the Miller roof job")
    assert _stored_notes(books=us_books) == ["for the Miller roof job"]


@pytest.mark.parametrize("action", ["record_bill", "change_purchase_order"])
def test_a_kept_tax_with_the_tax_app_off_is_refused_with_the_way_on(books, action):
    books.play("add_tax_rate", name="VAT10", kind="purchase", rate="10")
    number = books.order("10", "VAT10")
    books.receive(number, "5")
    books.play("switch_off_plugin", plugin="tax")
    fields = {"supplier": SUPPLIER, "lines": [{"item": ROD, "quantity": "5", "order": number}]} \
        if action == "record_bill" else {"order": number, "lines": [{"line": 1, "quantity": "12"}]}

    out = door.act(books.engine, action, fields, books.owner)

    assert out["kind"] != "card", out
    assert (f"{number} line 1 has the tax VAT10, and the Tax app is switched off. Switch the Tax app on, or say "
            "the line has no tax.") in out["text"]
    fields["lines"][0]["taxes"] = []
    books.play(action, **fields)


@pytest.mark.parametrize("way_on", ["app-on-again", "no-tax"])
def test_goods_that_came_in_without_the_tax_are_not_billed_without_it_while_the_tax_app_is_off(books, way_on):
    number = books.order("10", "INCL10")
    books.receive(number)
    books.play("switch_off_plugin", plugin="tax")

    out = door.act(books.engine, "record_bill", {"supplier": SUPPLIER, "lines": [
        {"item": ROD, "quantity": "10", "order": number}]}, books.owner)

    assert out["kind"] != "card", out
    assert (f"{number} line 1 has the tax INCL10, and the Tax app is switched off. Switch the Tax app on, or say "
            "the line has no tax.") in out["text"]
    assert out["code"] == "order_tax_app_off", out
    if way_on == "app-on-again":
        books.play("switch_on_plugin", plugin="tax")
        card = books.bill(number)
        assert _filled(card)["lines.0.taxes"] == "INCL10"
        assert (books.balance(RECEIVED), books.balance(VARIANCE)) == (0, 0)
        assert books.balance(INPUT) == Decimal("10.00")
    else:
        card = books.bill(number, taxes=[])
        assert card["warnings"] == [
            "The goods came in without the tax in their price (10.00). This bill does not claim it, so 10.00 goes "
            "to Purchase Price Variance as a cost."]
        assert (books.balance(RECEIVED), books.balance(VARIANCE)) == (0, Decimal("10.00"))
        assert books.balance(INPUT) == 0
    assert books.on_hand() == (Decimal("10"), Decimal("100.00"))


def test_goods_received_while_the_tax_app_is_off_keep_the_full_price_and_their_bill_asks_as_before(books):
    number = books.order("10", "INCL10")
    books.play("switch_off_plugin", plugin="tax")
    books.receive(number)

    card = books.bill(number)

    assert card["warnings"] == [_not_filled(number)]
    assert books.balance(RECEIVED) == books.balance(VARIANCE) == books.balance(INPUT) == 0
    assert books.on_hand() == (Decimal("10"), Decimal("110.00"))


@pytest.mark.parametrize("country", ["included", "us", "us-orders-only"])
def test_the_warning_fits_a_card_with_five_of_the_longest_tax_names(request, country):
    books = request.getfixturevalue("books" if country == "included" else "us_books")
    names = [f"{n} " + "long name " * 5 + "of a tax" for n in range(1, 6)]
    for name in names:
        books.play("add_tax_rate", name=name, kind="purchase", rate="1", price_included=True)
    number = books.order("10", *names)
    books.receive(number)
    if country == "us-orders-only":
        books.play("set_match_tolerances", bill_needs_order=True)

    card = books.bill(number)

    named = f"{names[0]} and 4 more" if country == "included" else f"({names[0]} and 4 more)"
    assert len(card["warnings"]) == 1 and named in card["warnings"][0], card["warnings"]
    assert books.balance(RECEIVED) == books.balance(VARIANCE) == 0


# What a US bill says about the taxes of an order line, by the tax rows and not by the amounts. A tax is
# (name, in the price, rate on the order's day, rate on the bill's day, switched off before the bill).
IN, ADD = True, False
ADDED_ONLY = "If charged, put it in the order line's price, with no tax, before goods arrive."
PART_ONLY = "Part is in the price. Put the rest, if charged, in the order price before goods arrive."
UNKNOWN_ONLY = "The books cannot tell if any was added. If so, put it in the order price before goods arrive."


def _words(kind, number, named, orders_only) -> str:
    where = f"{number} line 1 ({named})" if named else f"{number} line 1"
    if kind == "in-price":
        return (f"The tax on {where} is in the order's price already, so there is nothing to add: bill at the "
                "order's rate.")
    if orders_only:
        said = {"second-line": ADDED_ONLY, "part": PART_ONLY, "cannot-tell": UNKNOWN_ONLY}[kind]
        return (f"The tax on {where} is not used on a US bill. These books bill only from orders, so no second "
                f"line. {said}")
    if kind == "second-line":
        return (f"The tax on {where} is not used: on a US bill sales tax is part of the cost. If the supplier "
                "charged it, add a second line to this bill: an expense account with the tax as its amount.")
    said = {"part": "Part of it is in the order's price already. If the supplier charged the rest, add only that "
                    "as a second line: an expense account with it as its amount.",
            "cannot-tell": "The books cannot tell if any of it was added on top of the order's price. Only a tax "
                           "added on top goes on a second line, on an expense account."}[kind]
    return f"The tax on {where} is not used on a US bill. {said}"


def _tax_cases():
    inp, add = ("INP", IN), ("ADD", ADD)

    def one(spec, then="10", now=None, off=False):
        return (spec[0], spec[1], then, now or then, off)

    return [
        ("in price 10%", [one(inp)], False, "in-price"),
        ("in price 10%", [one(inp)], True, "in-price"),
        ("in price 0% then 10%", [one(inp, "0", "10")], False, "in-price"),
        ("in price 0% then 10%", [one(inp, "0", "10")], True, "cannot-tell"),
        ("in price 0%", [one(inp, "0")], False, "in-price"),
        ("in price 0%", [one(inp, "0")], True, "cannot-tell"),
        ("added 10%", [one(add)], False, "second-line"),
        ("added 10%", [one(add)], True, "second-line"),
        ("added 0% then 10%", [one(add, "0", "10")], False, "second-line"),
        ("added 0% then 10%", [one(add, "0", "10")], True, "cannot-tell"),
        ("both 10%", [one(inp), one(add)], False, "part"),
        ("both 10%", [one(inp), one(add)], True, "part"),
        ("in price 0% then 10% and added 10%", [one(inp, "0", "10"), one(add)], False, "part"),
        ("in price 0% then 10% and added 10%", [one(inp, "0", "10"), one(add)], True, "cannot-tell"),
        ("in price 10% and added 0% then 10%", [one(inp), one(add, "0", "10")], False, "part"),
        ("in price 10% and added 0% then 10%", [one(inp), one(add, "0", "10")], True, "cannot-tell"),
        ("in price 10%, switched off", [one(inp, off=True)], False, "in-price"),
        ("in price 10%, switched off", [one(inp, off=True)], True, "cannot-tell"),
        ("in price 10% switched off, and added 10%", [one(inp, off=True), one(add)], False, "part"),
        ("in price 10% switched off, and added 10%", [one(inp, off=True), one(add)], True, "cannot-tell"),
        ("added 10%, switched off", [one(add, off=True)], False, "second-line"),
        ("added 10%, switched off", [one(add, off=True)], True, "cannot-tell"),
        ("both switched off", [one(inp, off=True), one(add, off=True)], False, "part"),
        ("both switched off", [one(inp, off=True), one(add, off=True)], True, "cannot-tell"),
    ]


@pytest.mark.parametrize("label, taxes, older, kind", [
    pytest.param(label, taxes, older, kind, id=f"{label}-{'older' if older else 'normal'}")
    for label, taxes, older, kind in _tax_cases()])
def test_us_books_ask_the_tax_rows_whether_each_tax_is_in_the_price_or_on_top(us_books, monkeypatch, label,
                                                                                taxes, older, kind):
    monkeypatch.setenv("ERPCLAW_TODAY", "2026-11-15")
    for name, included, then, now, off in taxes:
        us_books.play("add_tax_rate", name=name, kind="purchase", rate=then, price_included=included)
    number = _us_received(us_books, *[tax[0] for tax in taxes])
    if older:
        _make_older(us_books, number)
    for name, included, then, now, off in taxes:
        if now != then:
            us_books.play("change_tax_rate", tax=name, rate=now, start="2026-11-20")
        if off:
            us_books.play("change_tax_rate", tax=name, active=False)
    monkeypatch.setenv("ERPCLAW_TODAY", "2026-11-25")
    # An older order's names come from its card, and only while all its taxes can still be used.
    unnamed = older and any(tax[4] for tax in taxes)
    spellings = [""] if unnamed else [", ".join(p) for p in permutations([tax[0] for tax in taxes])]

    normal = us_books.bill_card(number)
    us_books.play("set_match_tolerances", bill_needs_order=True)
    only_orders = us_books.bill_card(number)

    assert normal["warnings"] in [[_words(kind, number, named, False)] for named in spellings]
    assert only_orders["warnings"] in [[_words(kind, number, named, True)] for named in spellings]


@pytest.mark.parametrize("orders_only", [False, True], ids=["normal", "orders-only"])
def test_us_books_say_a_tax_in_the_price_with_a_rate_set_after_the_order_is_in_the_price(us_books, monkeypatch,
                                                                                         orders_only):
    us_books.play("add_tax_rate", name="RED", kind="purchase", rate="0", price_included=True)
    number = _us_received(us_books, "RED")
    us_books.play("change_tax_rate", tax="RED", rate="10", start="2026-11-20")
    monkeypatch.setenv("ERPCLAW_TODAY", "2026-11-25")
    if orders_only:
        us_books.play("set_match_tolerances", bill_needs_order=True)
    us_books.play("set_policy_limit", amount="500.00")

    card = us_books.bill(number)

    assert card["warnings"] == [_us_in_price(number, "RED")]
    posted = us_books.posted("supplier_bill")
    assert posted == sorted([(RECEIVED, "debit", "110.00"), (_payable(posted), "credit", "110.00")])


@pytest.mark.parametrize("older", [False, True], ids=["normal", "older"])
def test_us_warnings_with_the_longest_tax_names_stay_in_the_card(us_books, monkeypatch, older):
    names = [f"{n} " + "long name " * 5 + "of a tax" for n in range(1, 6)]
    for n, name in enumerate(names):
        rate = "0" if older and n == 1 else "1"  # an older order cannot tell a tax with no rate
        us_books.play("add_tax_rate", name=name, kind="purchase", rate=rate, price_included=n == 0)
    number = _us_received(us_books, *names)
    if older:
        _make_older(us_books, number)
    named = f"({names[0]} and 4 more)"

    normal = us_books.bill_card(number)["warnings"]
    us_books.play("set_match_tolerances", bill_needs_order=True)
    only_orders = us_books.bill_card(number)["warnings"]

    for warnings in (normal, only_orders):
        assert len(warnings) == 1 and named in warnings[0] and len(warnings[0]) <= 300, warnings
    assert ("cannot tell" in normal[0]) == older and ("cannot tell" in only_orders[0]) == older


@pytest.mark.parametrize("older", [False, True], ids=["normal", "older"])
@pytest.mark.parametrize("orders_only", [False, True], ids=["normal-books", "orders-only-books"])
def test_us_books_say_nothing_about_tax_for_an_order_that_had_none(us_books, older, orders_only):
    number = _us_received(us_books)
    if older:
        _make_older(us_books, number)
    if orders_only:
        us_books.play("set_match_tolerances", bill_needs_order=True)

    card = us_books.bill_card(number)

    assert card["warnings"] == []
