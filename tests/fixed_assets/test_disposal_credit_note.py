"""Income that a standing disposal counts as the proceeds of a sale is not taken back from its invoice."""
from datetime import date
from decimal import Decimal

import pytest
from sqlalchemy import select

from erpclaw_core import approvals, door, models as m
from erpclaw_core.common import Refusal, company_ctx
from erpclaw_core.contracts import CARD_VALUE_MAX
from erpclaw_core.plugins import REGISTRY
from erpclaw_core.setup import create_company
from erpclaw_sales import service, tables as sales
from test_asset_register import CATEGORY, books, enable, us_books
from test_disposal_holds import DAY, card, income_invoice, press

HELD = "held_by_disposal"
WAY_OUT = "Reverse the disposal of {asset} first"


def balances(engine, *numbers):
    """Each account's credits less its debits, over every posting."""
    out = {number: Decimal(0) for number in numbers}
    with engine.connect() as conn:
        rows = conn.execute(select(m.account.c.number, m.ledger_entry.c.functional_debit,
                                   m.ledger_entry.c.functional_credit).join(
            m.account, m.account.c.id == m.ledger_entry.c.account_id).where(m.account.c.number.in_(numbers))).all()
    for row in rows:
        out[row.number] += Decimal(row.functional_credit) - Decimal(row.functional_debit)
    return tuple(out[number] for number in numbers)


INCOME = ("4100", "4130", "1200")


def money(*amounts):
    return tuple(Decimal(a) for a in amounts)


def ledger_of(engine):
    """Every account's credits less its debits, by account number."""
    with engine.connect() as conn:
        rows = conn.execute(select(m.account.c.number, m.ledger_entry.c.functional_debit,
                                   m.ledger_entry.c.functional_credit).join(
            m.account, m.account.c.id == m.ledger_entry.c.account_id)).all()
    out = {}
    for row in rows:
        out[row.number] = out.get(row.number, Decimal(0)) + Decimal(row.functional_credit) - Decimal(row.functional_debit)
    return out


def moved(engine, before):
    """What changed since `before` = ledger_of(engine): every account that moved, and no other."""
    after = ledger_of(engine)
    changes = {number: after.get(number, Decimal(0)) - before.get(number, Decimal(0)) for number in {*before, *after}}
    return {number: change for number, change in changes.items() if change}


def by_account(**changes):
    """by_account(a4100="-1.00") is {"4100": Decimal("-1.00")}."""
    return {name[1:]: Decimal(amount) for name, amount in changes.items()}


def notes(engine):
    with engine.connect() as conn:
        return len(conn.execute(select(sales.credit_note.c.id)).all())


def discounts(engine):
    with engine.connect() as conn:
        return len(conn.execute(select(sales.discount.c.id)).all())


def income_lines(engine, invoice):
    """The ledger lines of the invoice's posting that credit income, in order."""
    with engine.connect() as conn:
        return conn.execute(select(m.ledger_entry.c.line_no, m.ledger_entry.c.functional_credit).select_from(
            sales.invoice.join(m.posting, (m.posting.c.voucher_id == sales.invoice.c.id)
                               & (m.posting.c.voucher_type == "sales_invoice")).join(
                m.ledger_entry, m.ledger_entry.c.posting_id == m.posting.c.id).join(
                m.account, m.account.c.id == m.ledger_entry.c.account_id)).where(
            sales.invoice.c.number == invoice, m.account.c.root_type == "income")
            .order_by(m.ledger_entry.c.line_no)).all()


def seven(book):
    """An invoice of seven at 500.00 on one line, and the ledger line that holds its income."""
    book.play("add_customer", name="Buyer")
    book.play("add_item", name="Old press part", price="500.00", kind="service", unit="each")
    number = book.play("create_invoice", customer="Buyer",
                       items=[{"item": "Old press part", "quantity": "7"}])["data"]["number"]
    line, = income_lines(book.engine, number)
    return number, line.line_no


def sell(book, asset, invoice, line):
    book.play("dispose_asset", asset=asset, disposal_date=DAY, kind="sell", proceeds_document=invoice,
              proceeds_line=line)


def undo(book, asset):
    book.play("reverse_asset_disposal", asset=asset, reversal_date=DAY)


SCRAP_IF_NONE = "which then counts only what is left. Scrap if nothing is left."


def refused(out, invoice, asset):
    assert (out["kind"], out.get("code")) == ("refusal", HELD), out
    text = out["text"]
    assert invoice in text and asset in text, text
    assert WAY_OUT.format(asset=asset) in text, text
    assert text.endswith(SCRAP_IF_NONE), text
    assert len(text) <= CARD_VALUE_MAX, len(text)  # a held shop row shows these words on its card
    return text


PARTS = {"in full": dict(everything=True), "in part": dict(items=[{"item": "Old press part", "quantity": "2"}])}


@pytest.mark.parametrize("part", PARTS)
def test_a_credit_note_does_not_take_counted_income_back(books, press, part):
    invoice, line = seven(books)
    sell(books, press, invoice, line)
    before = balances(books.engine, *INCOME)
    assert before == money("0", "0", "-3500.00")  # the disposal moved the income into its gain or loss
    text = refused(books.act("create_credit_note", invoice=invoice, **PARTS[part]), invoice, press)
    assert "then credit the invoice, then dispose" in text and "count the same invoice line" in text, text
    assert (balances(books.engine, *INCOME), notes(books.engine)) == (before, 0)


def test_a_credit_card_made_before_the_disposal_is_refused_at_approval(books, press):
    invoice, line = seven(books)
    waiting = card(books, "create_credit_note", invoice=invoice, everything=True)
    sell(books, press, invoice, line)
    out = books.approve(waiting)
    assert out.get("code") == HELD and press in out["text"] and invoice in out["text"], out
    assert (notes(books.engine), balances(books.engine, *INCOME)) == (0, money("0", "0", "-3500.00"))


def test_the_way_out_works_for_a_part_credit(books, press):
    """Reverse the disposal, credit the invoice, dispose again counting the same invoice line."""
    invoice, line = seven(books)
    sell(books, press, invoice, line)
    assert balances(books.engine, "4220") == money("-100.00")  # sold for 3500.00 against 3600.00
    fields = dict(invoice=invoice, items=[{"item": "Old press part", "quantity": "2"}])
    refused(books.act("create_credit_note", **fields), invoice, press)
    undo(books, press)
    books.play("create_credit_note", **fields)
    assert balances(books.engine, *INCOME) == money("3500.00", "-1000.00", "-2500.00")
    sell(books, press, invoice, line)
    # no income is left beside the sale: 1000.00 on sales less 1000.00 of returns
    assert balances(books.engine, *INCOME) == money("1000.00", "-1000.00", "-2500.00")
    assert balances(books.engine, "4220") == money("-1100.00")


def test_the_way_out_works_for_a_full_credit(books, press):
    invoice, line = seven(books)
    sell(books, press, invoice, line)
    undo(books, press)
    books.play("create_credit_note", invoice=invoice, everything=True)
    books.play("dispose_asset", asset=press, disposal_date=DAY, kind="scrap")
    assert balances(books.engine, *INCOME) == money("3500.00", "-3500.00", "0")
    assert balances(books.engine, "4220") == money("-3600.00")


@pytest.mark.parametrize("fields", [{"percent": 10}, {"amount": "25.00"}], ids=["percent", "amount"])
def test_a_later_discount_does_not_take_counted_income_back(books, press, fields):
    invoice, line = seven(books)
    waiting = card(books, "apply_invoice_discount", invoice=invoice, **fields)
    sell(books, press, invoice, line)
    out = books.approve(waiting)
    assert out.get("code") == HELD and press in out["text"], out
    text = refused(books.act("apply_invoice_discount", invoice=invoice, **fields), invoice, press)
    assert "then give the discount, then dispose" in text, text
    assert (discounts(books.engine), balances(books.engine, "4120", "1200")) == (0, money("0", "-3500.00"))
    undo(books, press)
    books.play("apply_invoice_discount", invoice=invoice, **fields)
    assert discounts(books.engine) == 1
    off = Decimal("350.00" if "percent" in fields else "25.00")
    sell(books, press, invoice, line)
    # the discount stands against the sales it came from, and the loss is 3600.00 less what the sale brought
    assert balances(books.engine, "4100", "4120", "1200", "4220") == (
        off, -off, Decimal("-3500.00") + off, Decimal("-100.00") - off)


def test_a_write_off_takes_no_income_back(books, press):
    invoice, line = seven(books)
    sell(books, press, invoice, line)
    books.play("write_off_invoice", invoice=invoice)
    assert balances(books.engine, "4100", "4130", "1200", "6830") == money("0", "0", "0", "-3500.00")


def two_lines(book, *, tagged, second_price):
    """A press at 3500.00 and freight on one invoice; with `tagged` the press line carries a tag of its own."""
    if tagged:
        book.play("add_dimension_kind", name="Department")
        book.play("add_dimension_value", kind="Department", name="North")
    book.play("add_customer", name="Buyer")
    book.play("add_item", name="Old press", price="3500.00", kind="service", unit="each")
    book.play("add_item", name="Freight", price=second_price, kind="service", unit="each")
    first = {"item": "Old press", "quantity": "1"}
    if tagged:
        first["dimensions"] = {"Department": "North"}
    number = book.play("create_invoice", customer="Buyer",
                       items=[first, {"item": "Freight", "quantity": "1"}])["data"]["number"]
    return number, income_lines(book.engine, number)


def credit_of(book, invoice, item):
    return book.act("create_credit_note", invoice=invoice, items=[{"item": item, "quantity": "1"}])


def test_lines_on_one_income_line_are_not_told_apart(books, press):
    invoice, lines = two_lines(books, tagged=False, second_price="100.00")
    line, = lines
    sell(books, press, invoice, line.line_no)
    for item in ("Freight", "Old press"):
        text = refused(credit_of(books, invoice, item), invoice, press)
        assert "lines 1 and 2 post to one income line together" in text, text
    assert (notes(books.engine), balances(books.engine, *INCOME)) == (0, money("0", "0", "-3600.00"))


def test_a_line_on_its_own_income_line_is_still_credited(books, press):
    invoice, lines = two_lines(books, tagged=True, second_price="100.00")
    counted, _ = lines
    sell(books, press, invoice, counted.line_no)
    refused(credit_of(books, invoice, "Old press"), invoice, press)
    refused(books.act("create_credit_note", invoice=invoice, everything=True), invoice, press)
    # a discount is on the invoice as a whole, so it takes part of the counted line back too
    refused(books.act("apply_invoice_discount", invoice=invoice, amount="10.00"), invoice, press)
    books.play("create_credit_note", invoice=invoice, items=[{"item": "Freight", "quantity": "1"}])
    assert balances(books.engine, *INCOME) == money("100.00", "-100.00", "-3500.00")


def test_the_other_line_counted_leaves_the_press_line_free(books, press):
    invoice, lines = two_lines(books, tagged=True, second_price="100.00")
    _, counted = lines
    sell(books, press, invoice, counted.line_no)
    refused(credit_of(books, invoice, "Freight"), invoice, press)
    books.play("create_credit_note", invoice=invoice, items=[{"item": "Old press", "quantity": "1"}])
    assert balances(books.engine, *INCOME) == money("3500.00", "-3500.00", "-100.00")


def test_income_lines_of_one_account_and_amount_are_told_apart(books, press):
    """The disposal names the line it counts, so an equal line beside it is still credited."""
    invoice, lines = two_lines(books, tagged=True, second_price="3500.00")
    counted, _ = lines
    sell(books, press, invoice, counted.line_no)
    refused(credit_of(books, invoice, "Old press"), invoice, press)
    books.play("create_credit_note", invoice=invoice, items=[{"item": "Freight", "quantity": "1"}])
    assert balances(books.engine, *INCOME) == money("3500.00", "-3500.00", "-3500.00")


def test_every_asset_that_counts_the_invoice_is_named(books, press):
    from test_disposal import register

    second, _ = register(books)
    invoice, lines = two_lines(books, tagged=True, second_price="100.00")
    sell(books, press, invoice, lines[0].line_no)
    sell(books, second, invoice, lines[1].line_no)
    out = books.act("create_credit_note", invoice=invoice, everything=True)
    assert out.get("code") == HELD and press in out["text"] and second in out["text"], out
    assert "count the same invoice lines, which then count only what is left." in out["text"], out
    undo(books, press)
    books.play("create_credit_note", invoice=invoice, items=[{"item": "Old press", "quantity": "1"}])
    refused(credit_of(books, invoice, "Freight"), invoice, second)


@pytest.mark.parametrize("switched", ["never on", "switched off"])
def test_books_with_the_app_off_credit_as_before(books, switched):
    """An app that posted a disposal cannot be switched off, so these books hold none."""
    books.play("add_account", number="4230", name="Asset sales", parent="4000")
    invoice, _ = income_invoice(books)
    if switched == "switched off":
        enable(books)
        books.play("add_asset_category", **CATEGORY)
        books.play("switch_off_plugin", plugin="fixed_assets")
    books.play("apply_invoice_discount", invoice=invoice, amount="100.00")
    books.play("create_credit_note", invoice=invoice, items=[{"item": "Old press", "quantity": "0.5"}])
    assert (discounts(books.engine), notes(books.engine)) == (1, 1)


def test_a_host_without_the_app_credits_as_before(books, press, monkeypatch):
    """Without the app's service nothing is held, and the income account goes below zero by the credit."""
    invoice, line = seven(books)
    sell(books, press, invoice, line)
    monkeypatch.delitem(REGISTRY.services, "fixed_assets.disposals_of_posting")
    books.play("apply_invoice_discount", invoice=invoice, amount="100.00")
    books.play("create_credit_note", invoice=invoice, items=[{"item": "Old press part", "quantity": "2"}])
    assert balances(books.engine, "4100", "4130", "4120") == money("0", "-1000.00", "-100.00")


# ---------- goods coming back, the till and the shop ----------

def press_for_sale(engine):
    """A registered press on the demo books, its cost of 1200.00 on 1430, and the account 4230 for the gain."""
    from tests.fixed_assets.scenarios import asset_number, save

    number = asset_number(engine)
    with engine.connect() as conn:
        ctx = company_ctx(conn)
        known = conn.scalar(select(m.account.c.id).where(m.account.c.company_id == ctx.company_id,
                                                         m.account.c.number == "4230"))
    if known is None:
        save(engine, "add_account", number="4230", name="Gain on disposal", parent="4000")
    return number


def sell_for(engine, number, invoice):
    """Sell the asset today for the one income line of the invoice. Returns the disposal and that line's amount."""
    from tests.fixed_assets.scenarios import save

    with engine.connect() as conn:
        today = company_ctx(conn).today.isoformat()
    line, = income_lines(engine, invoice)
    data = save(engine, "dispose_asset", asset=number, disposal_date=today, kind="sell", proceeds_document=invoice,
                proceeds_line=line.line_no, gain_loss_account="4230")
    return data, Decimal(line.functional_credit), today


def disposed_for(engine, invoice):
    """A registered press on the demo books, sold for the one income line of the invoice."""
    number = press_for_sale(engine)
    _, _, today = sell_for(engine, number, invoice)
    return number, today


def on_hand(engine, item="Mug"):
    from erpclaw_stock import service

    with engine.connect() as conn:
        ctx = company_ctx(conn)
        item_id = conn.scalar(select(m.item.c.id).where(m.item.c.name == item))
        return sum((service.on_hand(ctx, item_id, w["id"])[0] for w in service.warehouses(ctx)), Decimal(0))


def test_goods_do_not_come_back_on_a_credit_of_counted_income(engine):
    """The owner's own credit note that takes goods back into stock."""
    from tests.pos.scenarios import Counter

    c = Counter(engine).start(with_goods=True)
    invoice = c.play("create_invoice", customer="Counter Customer",
                     items=[dict(item="Mug", quantity="3", warehouse="Shop Front")])["number"]
    fields = dict(invoice=invoice, items=[dict(item="Mug", quantity="1")])
    asset, today = disposed_for(engine, invoice)
    before = (balances(engine, *INCOME), on_hand(engine), notes(engine))
    refused(c.act("create_credit_note", **fields), invoice, asset)
    assert (balances(engine, *INCOME), on_hand(engine), notes(engine)) == before
    c.play("reverse_asset_disposal", asset=asset, reversal_date=today)
    c.play("create_credit_note", **fields)
    assert (on_hand(engine), notes(engine)) == (before[1] + 1, before[2] + 1)


def test_a_counter_return_does_not_take_counted_income_back(engine):
    """The same return at the till, which credits and refunds in one card."""
    from tests.pos.scenarios import Counter

    c = Counter(engine).start(with_goods=True)
    sale = c.approve(c.sale(lines=[dict(item="Mug", quantity="3")]))["data"]
    fields = dict(sale=sale["number"], tender="cash", items=[dict(item="Mug", quantity="1")])
    waiting = c.act("return_counter_sale", **fields)
    assert waiting["kind"] == "card", waiting
    asset, today = disposed_for(engine, sale["invoice"])
    before = (balances(engine, "4100", "4130", "1010"), on_hand(engine), notes(engine))
    out = door.approve(engine, waiting["card_id"], waiting["digest"], c.owner)
    assert out.get("code") == HELD and asset in out["text"], out
    refused(c.act("return_counter_sale", **fields), sale["invoice"], asset)
    assert (balances(engine, "4100", "4130", "1010"), on_hand(engine), notes(engine)) == before
    c.play("reverse_asset_disposal", asset=asset, reversal_date=today)
    c.play("return_counter_sale", **fields)
    assert (on_hand(engine), notes(engine)) == (before[1] + 1, before[2] + 1)


def test_a_shop_refund_of_counted_income_is_held(engine, monkeypatch, tmp_path):
    from erpclaw_core.plugins import is_enabled
    from erpclaw_shop_link import tables as shop_tables
    from tests.shop_link import scenarios as shop
    from tests.shop_link.test_shop_orders import counts, rows

    with engine.connect() as conn:
        enabled = is_enabled(conn, "shop_link")
    if enabled:
        shop.approve(engine, shop.act(engine, "switch_off_plugin", plugin="shop_link"))
    monkeypatch.setenv("ERPCLAW_TODAY", shop.DAY)
    monkeypatch.setenv("ERPCLAW_OUTSIDE_REPLAY_DIR", str(tmp_path))
    shop.switch(engine)
    shop.configure(engine)
    order, = shop.recorded()
    order.update(total="20.52", shipping_total="0.00", shipping_lines=[], coupon_lines=[], discount_total="0.00",
                 refunds=[{"id": 81}])
    order["line_items"][0]["total"] = "19.00"
    shop.fetch(engine, tmp_path, [order])
    shop.fetch_refund(engine, tmp_path, 81)
    shop.approve(engine, shop.act(engine, "post_shop_orders"))
    with engine.connect() as conn:
        invoice = conn.scalar(select(shop_tables.order.c.invoice))
    waiting = shop.act(engine, "post_shop_refunds", shop_id="81")
    assert waiting["kind"] == "card", waiting
    asset = press_for_sale(engine)
    unsold = ledger_of(engine)
    _, _, today = sell_for(engine, asset, invoice)
    # sold for the line's 19.00 against a cost of 1200.00 with nothing depreciated: a loss of 1181.00
    sold = by_account(a4100="-19.00", a1430="1200.00", a4230="-1181.00")
    assert moved(engine, unsold) == sold
    before = (counts(engine), balances(engine, "4100", "4130", "1250"))
    out = door.approve(engine, waiting["card_id"], waiting["digest"], door.person(engine))
    assert out["kind"] != "posted", out
    assert (counts(engine), balances(engine, "4100", "4130", "1250")) == before
    held = shop.act(engine, "post_shop_refunds", shop_id="81")
    text = str(held)
    assert invoice in text and WAY_OUT.format(asset=asset) in text, held
    assert held["kind"] == "card", held
    shop.approve(engine, held)
    assert next(r for r in rows(engine) if r["shop_id"] == "81")["reason"] == HELD
    assert (counts(engine), balances(engine, "4100", "4130", "1250")) == before
    assert moved(engine, unsold) == sold
    shop.approve(engine, shop.act(engine, "reverse_asset_disposal", asset=asset, reversal_date=today))
    assert moved(engine, unsold) == {}
    shop.approve(engine, shop.act(engine, "post_shop_refunds", shop_id="81"))
    # one mug of 9.50 and its tax of 0.76 (2210) go back out of the clearing account (1250), and the mug comes back
    # into stock (1300) at its cost of 4.00, off the cost of goods sold (5100)
    refund = by_account(a4100="-9.50", a2210="-0.76", a1250="10.26", a1300="-4.00", a5100="4.00")
    assert moved(engine, unsold) == refund
    sell_for(engine, asset, invoice)
    # the same line counts the 9.50 left of it: a loss of 1190.50, and no income of the order stays
    assert moved(engine, unsold) == refund | by_account(a4100="-19.00", a1430="1200.00", a4230="-1190.50")


def test_uninvoiced_goods_come_back_beside_a_counted_invoice(engine):
    """A sales return takes back delivered goods that no invoice billed, so it takes no income."""
    from tests.pos.scenarios import Counter

    c = Counter(engine).start(with_goods=True)
    sale = c.approve(c.sale(lines=[dict(item="Mug", quantity="3")]))["data"]
    asset, _ = disposed_for(engine, sale["invoice"])
    order = c.play("create_sales_order", customer="Counter Customer", items=[dict(item="Mug", quantity="2")])
    delivery = c.play("deliver_order", order=order["number"])
    before = balances(engine, "4100", "4130")
    c.play("record_sales_return", delivery=delivery["number"], everything=True)
    assert balances(engine, "4100", "4130") == before


# ---------- another company in the same books ----------

def play_in(engine, company_id, tool, **fields):
    """A card and its approval in one company of books that hold two, where the door asks which one."""
    card = approvals.propose(engine, REGISTRY.contracts[tool], fields, company_id=company_id)
    out = approvals.approve(engine, card.approval_id, card.digest)
    assert out.status == "committed", out.text
    return out.data


def other_company_with_a_counted_invoice(engine):
    """A second company with an asset, an invoice and a standing disposal that counts it."""
    other = create_company(engine, "Other Co")

    def play(tool, **fields):
        return play_in(engine, other, tool, **fields)

    play("add_account", number="1390", name="Accumulated depreciation", parent="1000")
    play("add_account", number="4220", name="Gain on disposal", parent="4000")
    play("add_asset_category", name="Machinery", cost_account="1430", accumulated_account="1390",
         depreciation_account="6500", method="straight_line", life_months=36, gain_loss_account="4220",
         new_accounts=[dict(role="fixed_asset", number="1430", name="Machinery cost", parent="1000"),
                       dict(role="depreciation", number="6500", name="Depreciation expense", parent="6000")])
    source = play("record_journal", date="2026-01-15", lines=[{"account": "1430", "debit": "3600.00"},
                                                             {"account": "1100", "credit": "3600.00"}])
    asset = play("add_asset", category="Machinery", name="Press", source_document=source["number"],
                 in_use_date="2026-01-01")["number"]
    play("add_customer", name="Buyer")
    play("add_item", name="Old press part", price="500.00", kind="service", unit="each")
    invoice = play("create_invoice", customer="Buyer",
                   items=[{"item": "Old press part", "quantity": "7"}])["number"]
    with engine.connect() as conn:
        line = conn.scalar(select(m.ledger_entry.c.line_no).join(
            m.posting, m.posting.c.id == m.ledger_entry.c.posting_id).join(
            m.account, m.account.c.id == m.ledger_entry.c.account_id).where(
            m.posting.c.company_id == other, m.posting.c.voucher_type == "sales_invoice",
            m.account.c.root_type == "income"))
    play("dispose_asset", asset=asset, disposal_date=DAY, kind="sell", proceeds_document=invoice,
         proceeds_line=line)
    return other, asset, invoice


@pytest.mark.postgres_only("more than one company in one books file")
def test_another_companys_disposal_does_not_count(books, press):
    invoice, line = seven(books)
    sell(books, press, invoice, line)
    with books.engine.connect() as conn:
        ours = company_ctx(conn).company_id
    other, their_asset, their_invoice = other_company_with_a_counted_invoice(books.engine)
    assert (their_asset, their_invoice) == (press, invoice)  # both companies use the same numbers
    with books.engine.connect() as conn:
        posting_id = conn.scalar(select(m.posting.c.id).where(m.posting.c.company_id == ours,
                                                              m.posting.c.voucher_type == "sales_invoice"))
        counted = service._counted(company_ctx(conn, company_id=ours), posting_id)["lines"]
    assert counted == [{"asset": press, "line": line}]

    fields = dict(invoice=invoice, everything=True)
    credit = REGISTRY.contracts["create_credit_note"]
    with pytest.raises(Refusal) as held:
        approvals.propose(books.engine, credit, fields, company_id=ours)
    assert held.value.code == HELD
    play_in(books.engine, ours, "reverse_asset_disposal", asset=press, reversal_date=DAY)
    play_in(books.engine, ours, "create_credit_note", **fields)  # theirs still stands
    assert notes(books.engine) == 1
    with pytest.raises(Refusal) as held:
        approvals.propose(books.engine, credit, fields, company_id=other)
    assert held.value.code == HELD
