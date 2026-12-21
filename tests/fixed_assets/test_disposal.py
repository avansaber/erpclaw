"""Selling and scrapping registered assets, the register and the forecast."""
from datetime import date, timedelta
from decimal import Decimal

import pytest
from sqlalchemy import inspect, select

from erpclaw_core import ledger, models as m
from erpclaw_core.common import Refusal, company_ctx, new_id
from erpclaw_core.plugins import REGISTRY
from erpclaw_fixed_assets.contracts.disposal import Dispose, commit_dispose, dispose_read_set
from erpclaw_fixed_assets.tables import asset, disposal, schedule_line
from test_asset_register import CATEGORY, LINE, books, enable, refusal, us_books

CATEGORY = dict(CATEGORY, gain_loss_account="4220")
SELL_BANK = dict(kind="sell", proceeds_account="1100", proceeds_amount="3500.00")


def register(book, amount="3600.00", **terms):
    category = terms.pop("category", "Machinery")
    bill = book.play("record_bill", supplier="Elm", date=terms.pop("bill_date", "2026-01-15"),
                     lines=[dict(LINE, amount=amount)])["data"]["number"]
    number = book.play("add_asset", category=category, name="Press", source_document=bill,
                       in_use_date="2026-01-01", **terms)["data"]["number"]
    return number, bill


@pytest.fixture
def press(books):
    enable(books)
    books.play("add_asset_category", **CATEGORY)
    number, bill = register(books)
    books.play("make_depreciation_schedule", asset=number)
    books.play("post_depreciation", through="2026-02-28")
    return number, bill


def entries(book, voucher_type):
    with book.engine.connect() as conn:
        return conn.execute(select(m.account.c.number, m.ledger_entry.c.debit, m.ledger_entry.c.credit,
                                   m.posting.c.seq, m.posting.c.id)
            .join(m.ledger_entry, m.account.c.id == m.ledger_entry.c.account_id)
            .join(m.posting, m.posting.c.id == m.ledger_entry.c.posting_id)
            .where(m.posting.c.voucher_type == voucher_type)
            .order_by(m.posting.c.seq, m.ledger_entry.c.line_no)).all()


def money_entries(book, voucher_type="asset_disposal"):
    return {(r.number, r.debit, r.credit) for r in entries(book, voucher_type) if r.debit or r.credit}


def frozen_lines(book, number):
    from erpclaw_fixed_assets.tables import asset, schedule_line as line

    with book.engine.connect() as conn:
        return conn.execute(select(line.c.date, line.c.status, line.c.frozen).join(asset, line.c.asset_id == asset.c.id)
                            .where(asset.c.number == number, line.c.frozen.is_(True))).all()


def register_report(book, end="2026-03-31"):
    period = dict(kind="from_to", start="2026-01-01", end=end)
    return book.read("get_report", report="asset_register", period=period)


def account_total(report, number):
    row = next(r for r in report["accounts"] if r["number"] == number)
    return Decimal(row["cost"]), Decimal(row["ledger_cost"]), Decimal(row["accumulated"]), Decimal(row["ledger_accumulated"])


def test_sale_above_book_value_books_the_gain(books, press):
    """1. March depreciation posts first; the gain of 200.00 lands on the gain account."""
    number, _ = press
    card = books.card("dispose_asset", asset=number, disposal_date="2026-03-31", **SELL_BANK)
    saved = books.approve(card)
    assert saved["kind"] == "posted", saved
    assert saved["data"]["gain_loss"] == "200.00" and saved["data"]["accumulated"] == "300.00", saved
    assert books.approve(card)["data"] == saved["data"]
    assert money_entries(books) == {("1100", 3500, 0), ("1490", 300, 0), ("1430", 0, 3600), ("4220", 0, 200)}
    assert len(entries(books, "asset_depreciation")) == 6
    assert len(entries(books, "asset_disposal")) == 4
    rows = register_report(books)["assets"]
    row = next(r for r in rows if r["asset"] == number)
    assert row["status"] == "disposed" and row["cost"] == "3600.00"
    period = dict(kind="from_to", start="2026-03-01", end="2026-03-31")
    txns = books.read("list_transactions", account="1430", period=period)["rows"]
    assert {r["voucher"] for r in txns} == {number + " Mar 2026"}, txns
    lines = books.read("get_report", report="general_ledger", account="1430", period=period)["lines"]
    assert {r["voucher"] for r in lines} == {number + " Mar 2026"}, lines
    on_cash = books.read("get_report", report="profit_and_loss", period=period, basis="cash")
    assert any(r["number"] == "4220" and Decimal(r["amount"]) == 200 for r in on_cash["rows"]), on_cash
    assert all(frozen for *_, frozen in [(r.date, r.status, r.frozen) for r in frozen_lines(books, number)])


def test_scrap_fully_depreciated_has_no_gain_or_loss(books, press):
    """2. A worn-out asset clears cost against accumulated depreciation only."""
    number, _ = register(books, life_months=2)
    books.play("make_depreciation_schedule", asset=number)
    books.play("post_depreciation", asset=number, through="2026-02-28")
    books.play("dispose_asset", asset=number, disposal_date="2026-02-28", kind="scrap")
    assert money_entries(books) == {("1490", 3600, 0), ("1430", 0, 3600)}


def test_scrap_with_no_proceeds_books_the_loss(books, press):
    """3. Scrapping the press in February loses its remaining book value."""
    number, _ = press
    saved = books.play("dispose_asset", asset=number, disposal_date="2026-02-28", kind="scrap")
    assert saved["data"]["gain_loss"] == "-3400.00", saved
    assert money_entries(books) == {("1490", 200, 0), ("4220", 3400, 0), ("1430", 0, 3600)}


def credit_line(book, voucher_type, account_number=None):
    with book.engine.connect() as conn:
        query = (select(m.ledger_entry.c.line_no, m.ledger_entry.c.functional_credit, m.account.c.number)
                 .join(m.posting, m.posting.c.id == m.ledger_entry.c.posting_id)
                 .join(m.account, m.account.c.id == m.ledger_entry.c.account_id)
                 .where(m.posting.c.voucher_type == voucher_type)
                 .order_by(m.ledger_entry.c.line_no))
        if account_number:
            query = query.where(m.account.c.number == account_number)
        for row in conn.execute(query).all():
            if row.functional_credit > 0:
                return row
    raise AssertionError(f"no credit line for {voucher_type}")


def test_proceeds_from_an_invoice_line_count_once(books, press):
    """4. A posted income credit offsets the disposal once; a banked journal credit does too."""
    first, _ = press
    books.play("add_account", number="4230", name="Asset sales", parent="4000")
    with books.engine.begin() as conn:
        conn.execute(m.account.update().where(m.account.c.number == "4100").values(account_type=None))
        conn.execute(m.account.update().where(m.account.c.number == "4230").values(account_type="income"))
    books.play("add_customer", name="Buyer")
    books.play("add_item", name="Old press", price="3500.00", kind="service", unit="each")
    invoice = books.play("create_invoice", customer="Buyer",
                         items=[{"item": "Old press", "quantity": "1"}])["data"]["number"]
    line = credit_line(books, "sales_invoice")
    assert line.functional_credit == Decimal("3500.00"), line
    books.play("dispose_asset", asset=first, disposal_date="2026-03-31", kind="sell",
               proceeds_document=invoice, proceeds_line=line.line_no)
    got = money_entries(books)
    assert (line.number, 3500, 0) in got and ("1100", 3500, 0) not in got, got
    assert ("1490", 300, 0) in got and ("1430", 0, 3600) in got and ("4220", 0, 200) in got

    second, _ = register(books)
    books.play("make_depreciation_schedule", asset=second)
    books.play("post_depreciation", asset=second, through="2026-02-28")
    text = refusal(books, "dispose_asset", "asset_line_taken", asset=second, disposal_date="2026-03-31",
                   kind="sell", proceeds_document=invoice, proceeds_line=line.line_no)
    assert first in text

    journal = books.play("record_journal", lines=[{"account": "1100", "debit": "3500.00"},
                                                  {"account": "4230", "credit": "3500.00"}])["data"]["number"]
    bank_line = credit_line(books, "journal", "4230")
    books.play("dispose_asset", asset=second, disposal_date="2026-03-31", kind="sell",
               proceeds_document=journal, proceeds_line=bank_line.line_no)
    got = money_entries(books)
    assert ("4230", 3500, 0) in got and ("4220", 0, 200) in got, got


def test_a_backdated_disposal_is_refused_naming_the_lines(books, press):
    """5. Depreciation posted after the disposal date stops the card and nothing posts."""
    number, _ = press
    books.play("post_depreciation", asset=number, through="2026-03-31")
    text = refusal(books, "dispose_asset", "asset_disposal_backdated", asset=number,
                   disposal_date="2026-02-28", kind="scrap")
    assert number in text and "Mar 2026" in text, text
    assert entries(books, "asset_disposal") == []
    assert books.read("get_asset", asset=number)["status"] == "registered"


def test_no_line_posts_after_disposal(books, press):
    """6. One disposed asset refuses; an all-assets run skips it and names it."""
    number, _ = press
    books.play("dispose_asset", asset=number, disposal_date="2026-02-28", kind="scrap")
    text = refusal(books, "post_depreciation", "asset_disposed", asset=number, through="2026-03-31")
    assert number in text and "2026-02-28" in text, text
    second, _ = register(books)
    books.play("make_depreciation_schedule", asset=second)
    out = books.play("post_depreciation", through="2026-02-28")
    assert out["data"]["skipped"] == [number], out
    assert number in str(out)
    assert books.read("get_asset", asset=second)["book_value"] == "3400.00"


def test_the_reversal_restores_the_asset(books, press):
    """7. Both mirror postings stand, the claim frees, and March posts again under a new id."""
    number, _ = press
    books.play("add_account", number="4230", name="Asset sales", parent="4000")
    journal = books.play("record_journal", lines=[{"account": "1100", "debit": "3500.00"},
                                                  {"account": "4230", "credit": "3500.00"}])["data"]["number"]
    bank_line = credit_line(books, "journal", "4230")
    books.play("dispose_asset", asset=number, disposal_date="2026-03-31", kind="sell",
               proceeds_document=journal, proceeds_line=bank_line.line_no)
    march = next(r for r in books.read("get_asset", asset=number)["schedule"]
                 if r["date"] == "2026-03-31" and r["status"] == "posted")
    card = books.card("reverse_asset_disposal", asset=number, reversal_date="2026-03-31")
    saved = books.approve(card)
    assert saved["kind"] == "posted", saved
    assert books.approve(card)["data"] == saved["data"]
    assert books.read("get_asset", asset=number)["status"] == "registered"
    assert frozen_lines(books, number) == []
    with books.engine.connect() as conn:
        reversals = conn.execute(select(m.posting.c.voucher_type, m.posting.c.reverses_posting_id)
                                 .where(m.posting.c.reverses_posting_id.isnot(None))).all()
    assert sorted(r.voucher_type for r in reversals) == ["asset_depreciation:reversal", "asset_disposal:reversal"]
    second, _ = register(books)
    books.play("make_depreciation_schedule", asset=second)
    books.play("post_depreciation", asset=second, through="2026-02-28")
    books.play("dispose_asset", asset=second, disposal_date="2026-03-31", kind="sell",
               proceeds_document=journal, proceeds_line=bank_line.line_no)
    books.play("post_depreciation", asset=number, through="2026-03-31")
    rows = [r for r in books.read("get_asset", asset=number)["schedule"] if r["date"] == "2026-03-31"]
    posted = [r for r in rows if r["status"] == "posted"]
    assert len(posted) == 1 and posted[0]["id"] != march["id"], rows


def test_register_totals_equal_the_ledger(books, press):
    """8. Account totals tie before, after disposal and after reversal; the forecast follows."""
    number, _ = press
    period = dict(kind="from_to", start="2026-01-01", end="2026-03-31")

    def forecast():
        return books.read("get_report", report="asset_forecast", period=period)

    before = register_report(books)
    assert account_total(before, "1430") == (Decimal("3600.00"), Decimal("3600.00"), Decimal("0.00"), Decimal("0.00"))
    assert account_total(before, "1490")[2:] == (Decimal("200.00"), Decimal("200.00"))
    assert "investing" in before["note"]
    assert any(r["month"] == "2026-03" and Decimal(r["amount"]) == 100 for r in forecast()["rows"])
    books.play("dispose_asset", asset=number, disposal_date="2026-03-31", **SELL_BANK)
    after = register_report(books)
    assert account_total(after, "1430")[:2] == (Decimal("0.00"), Decimal("0.00")), after["accounts"]
    assert account_total(after, "1490")[2:] == (Decimal("0.00"), Decimal("0.00"))
    assert forecast()["rows"] == [], forecast()
    books.play("reverse_asset_disposal", asset=number, reversal_date="2026-03-31")
    restored = register_report(books)
    assert account_total(restored, "1430")[:2] == (Decimal("3600.00"), Decimal("3600.00"))
    assert account_total(restored, "1490")[2:] == (Decimal("200.00"), Decimal("200.00"))
    assert any(r["month"] == "2026-03" and Decimal(r["amount"]) == 100 for r in forecast()["rows"])


def test_a_mid_month_part_line(books, press):
    """9. Fifteen days of March depreciation post before the disposal."""
    number, _ = press
    books.play("dispose_asset", asset=number, disposal_date="2026-03-15", kind="sell",
               proceeds_account="1100", proceeds_amount="3400.00")
    rows = [r for r in books.read("get_asset", asset=number)["schedule"] if r["date"] == "2026-03-15"]
    assert len(rows) == 1 and rows[0]["status"] == "posted" and rows[0]["amount"] == "48.39", rows
    assert ("1490", Decimal("248.39"), 0) in money_entries(books)
    assert ("4220", 0, Decimal("48.39")) in money_entries(books)
    assert max(r.seq for r in entries(books, "asset_depreciation")) < min(r.seq for r in entries(books, "asset_disposal"))


def test_cash_flow_after_a_sale(books, press):
    """10. Investing shows the cleared cost and cash ties to the bank."""
    number, _ = press
    books.play("dispose_asset", asset=number, disposal_date="2026-03-31", **SELL_BANK)
    period = dict(kind="from_to", start="2026-02-01", end="2026-03-31")
    cash = books.read("get_report", report="cash_flow", period=period)
    assert Decimal(cash["investing"]) == Decimal("3600.00"), cash
    assert Decimal(cash["net_change"]) == Decimal(cash["closing_cash"]) - Decimal(cash["opening_cash"])
    assert Decimal(cash["closing_cash"]) == Decimal("3500.00"), cash
    report = register_report(books)
    assert "investing" in report["note"] and "cost cleared" in report["note"], report["note"]


def disposal_script():
    from erpclaw_core.migrate import branch_scripts
    from erpclaw_core.plugins import REGISTRY, load_plugins

    load_plugins()
    return next(s for s in branch_scripts(REGISTRY.plugins["fixed_assets"].migrations)
                if s.revision == "fa_0003_disposal")


def run_downgrade(book):
    from alembic.migration import MigrationContext
    from alembic.operations import Operations

    with book.engine.begin() as conn:
        with Operations.context(MigrationContext.configure(conn)):
            disposal_script().module.downgrade()


def test_the_disposal_migration_revises_the_schedule():
    script = disposal_script()
    assert script.down_revision == "fa_0002_schedule"
    assert script.module.creates == ("fa_disposal", "fa_disposal_line")


def test_the_disposal_downgrade_refuses_with_a_disposal_standing(books, press):
    books.play("dispose_asset", asset=press[0], disposal_date="2026-02-28", kind="scrap")
    with pytest.raises(RuntimeError):
        run_downgrade(books)
    with books.engine.connect() as conn:
        ctx = company_ctx(conn)
        assert ledger.verify_chain(conn, ctx.company_id) is None
    assert "fa_disposal" in inspect(books.engine).get_table_names()


@pytest.mark.postgres_only("migration history")
def test_the_disposal_downgrades_when_empty(books, press):
    run_downgrade(books)
    names = inspect(books.engine).get_table_names()
    assert "fa_disposal" not in names and "fa_disposal_line" not in names


def schedule_of(book, number):
    return book.read("get_asset", asset=number)["schedule"]


def test_a_multi_month_disposal_reversal_restores_every_month(books, press):
    """Reversing a June disposal undoes every month the card posted, March to June."""
    number, _ = press
    before = books.read("get_asset", asset=number)
    assert before["book_value"] == "3400.00", before
    posted_ids = {r["date"]: r["id"] for r in before["schedule"] if r["status"] == "posted"}
    saved = books.play("dispose_asset", asset=number, disposal_date="2026-06-30", **SELL_BANK)
    assert saved["data"]["accumulated"] == "600.00" and saved["data"]["gain_loss"] == "500.00", saved
    card_posted = {r["date"]: r["id"] for r in schedule_of(books, number)
                   if r["status"] == "posted" and r["date"] > "2026-02-28"}
    assert sorted(card_posted) == ["2026-03-31", "2026-04-30", "2026-05-31", "2026-06-30"], card_posted
    books.play("reverse_asset_disposal", asset=number, reversal_date="2026-06-30")
    restored = books.read("get_asset", asset=number)
    assert restored["status"] == "registered" and restored["book_value"] == "3400.00", restored
    rows = schedule_of(books, number)
    for day in card_posted:
        month = [r for r in rows if r["date"] == day]
        standing = [r for r in month if r["status"] in ("planned", "posted")]
        assert len(standing) == 1 and standing[0]["status"] == "planned", (day, month)
        assert standing[0]["id"] != card_posted[day] and not standing[0]["frozen"], (day, month)
        assert [r["status"] for r in month].count("reversed") == 1, (day, month)
    assert [r["id"] for r in rows if r["status"] == "posted"] == [posted_ids["2026-01-31"],
                                                                  posted_ids["2026-02-28"]], rows
    report = register_report(books, "2026-06-30")
    row = next(r for r in report["assets"] if r["asset"] == number)
    assert row["accumulated"] == "200.00" and row["book_value"] == "3400.00", row
    assert account_total(report, "1430")[:2] == (Decimal("3600.00"), Decimal("3600.00"))
    assert account_total(report, "1490")[2:] == (Decimal("200.00"), Decimal("200.00"))
    books.play("post_depreciation", asset=number, through="2026-06-30")
    assert books.read("get_asset", asset=number)["book_value"] == "3000.00"
    rows = schedule_of(books, number)
    for day in card_posted:
        assert len([r for r in rows if r["date"] == day and r["status"] == "posted"]) == 1, day


def test_a_mid_month_disposal_reversal_restores_the_month_end_line(books, press):
    """Reversing a part-month disposal frees the original month-end line, with no copy."""
    number, _ = press
    march = next(r for r in schedule_of(books, number) if r["date"] == "2026-03-31")
    assert march["status"] == "planned" and march["frozen"] is False, march
    books.play("dispose_asset", asset=number, disposal_date="2026-03-15", kind="sell",
               proceeds_account="1100", proceeds_amount="3400.00")
    books.play("reverse_asset_disposal", asset=number, reversal_date="2026-03-15")
    rows = schedule_of(books, number)
    part = [r for r in rows if r["date"] == "2026-03-15"]
    assert len(part) == 1 and part[0]["status"] == "reversed", part
    month_end = [r for r in rows if r["date"] == "2026-03-31"]
    assert len(month_end) == 1 and month_end[0]["id"] == march["id"], month_end
    assert month_end[0]["status"] == "planned" and month_end[0]["frozen"] is False, month_end
    assert frozen_lines(books, number) == []
    books.play("post_depreciation", asset=number, through="2026-03-31")
    rows = schedule_of(books, number)
    posted = [r for r in rows if r["date"] == "2026-03-31" and r["status"] == "posted"]
    assert len(posted) == 1 and posted[0]["id"] == march["id"], rows
    assert books.read("get_asset", asset=number)["book_value"] == "3300.00"


def test_the_register_at_an_earlier_as_of_ties_to_the_ledger(books, press):
    """A February register still ties after March depreciation and a March disposal posted."""
    number, _ = press
    books.play("dispose_asset", asset=number, disposal_date="2026-03-31", **SELL_BANK)
    february = register_report(books, "2026-02-28")
    row = next(r for r in february["assets"] if r["asset"] == number)
    assert row["cost"] == "3600.00" and row["accumulated"] == "200.00", row
    assert row["book_value"] == "3400.00", row
    assert account_total(february, "1430")[:2] == (Decimal("3600.00"), Decimal("3600.00"))
    assert account_total(february, "1490")[2:] == (Decimal("200.00"), Decimal("200.00"))
    january = register_report(books, "2026-01-31")
    row = next(r for r in january["assets"] if r["asset"] == number)
    assert row["accumulated"] == "100.00" and row["book_value"] == "3500.00", row
    assert account_total(january, "1490")[2:] == (Decimal("100.00"), Decimal("100.00"))


def test_sale_proceeds_forms_are_refused_when_wrong(books, press):
    """Scrap takes no proceeds; a sale takes one whole form and a positive amount."""
    number, _ = press
    base = dict(asset=number, disposal_date="2026-03-31")
    refusal(books, "dispose_asset", "invalid_field", **base, kind="scrap",
            proceeds_account="1100", proceeds_amount="10.00")
    refusal(books, "dispose_asset", "invalid_field", **base, kind="sell")
    refusal(books, "dispose_asset", "invalid_field", **base, kind="sell",
            proceeds_account="1100", proceeds_amount="10.00",
            proceeds_document="JE-2026-00001", proceeds_line=2)
    refusal(books, "dispose_asset", "invalid_field", **base, kind="sell", proceeds_account="1100")
    refusal(books, "dispose_asset", "invalid_field", **base, kind="sell", proceeds_amount="10.00")
    refusal(books, "dispose_asset", "invalid_field", **base, kind="sell",
            proceeds_account="1100", proceeds_amount="0.00")
    refusal(books, "dispose_asset", "invalid_field", **base, kind="sell",
            proceeds_document="JE-2026-00001")
    assert books.read("get_asset", asset=number)["status"] == "registered"
    assert entries(books, "asset_disposal") == []


def test_a_posted_proceeds_credit_must_be_a_sale_credit(books, press):
    """Only a posted sales or banked-receipt income credit counts as proceeds, once."""
    number, bill = press
    base = dict(asset=number, disposal_date="2026-03-31", kind="sell")
    refusal(books, "dispose_asset", "voucher_unknown", **base,
            proceeds_document="ZZ-00000", proceeds_line=1)
    payable = credit_line(books, "supplier_bill")
    refusal(books, "dispose_asset", "fa_proceeds_source", **base,
            proceeds_document=bill, proceeds_line=payable.line_no)
    books.play("add_account", number="4230", name="Asset sales", parent="4000")
    banked = books.play("record_journal", lines=[{"account": "1100", "debit": "3500.00"},
                                                 {"account": "4230", "credit": "3500.00"}])["data"]["number"]
    line = credit_line(books, "journal", "4230")
    refusal(books, "dispose_asset", "fa_wrong_line", **base,
            proceeds_document=banked, proceeds_line=99)
    refusal(books, "dispose_asset", "fa_wrong_line", **base,
            proceeds_document=banked, proceeds_line=1)
    spent = books.play("record_journal", lines=[{"account": "4230", "debit": "3500.00"},
                                                {"account": "1100", "credit": "3500.00"}])["data"]["number"]
    bank_credit = credit_line(books, "journal", "1100")
    refusal(books, "dispose_asset", "fa_proceeds_source", **base,
            proceeds_document=spent, proceeds_line=bank_credit.line_no)
    books.play("reverse_journal", journal=banked)
    refusal(books, "dispose_asset", "fa_source_reversed", **base,
            proceeds_document=banked, proceeds_line=line.line_no)
    assert books.read("get_asset", asset=number)["status"] == "registered"
    assert entries(books, "asset_disposal") == []


def test_an_all_assets_run_with_nothing_due_names_the_disposed(books, press):
    """With only a disposed asset in the books, nothing-due still names what was skipped."""
    number, _ = press
    books.play("dispose_asset", asset=number, disposal_date="2026-02-28", kind="scrap")
    text = refusal(books, "post_depreciation", "fa_nothing_due", through="2026-06-30")
    assert number in text and "disposed" in text, text


def test_disposal_without_a_gain_or_loss_account(books):
    """No account for a gain or loss refuses a disposal that books one; zero gain passes."""
    enable(books)
    plain = {k: v for k, v in CATEGORY.items() if k != "gain_loss_account"}
    books.play("add_asset_category", **dict(plain, name="Plain"))
    worn, _ = register(books, category="Plain", life_months=2)
    books.play("make_depreciation_schedule", asset=worn)
    books.play("post_depreciation", asset=worn, through="2026-02-28")
    books.play("dispose_asset", asset=worn, disposal_date="2026-02-28", kind="scrap")
    second, _ = register(books, category="Plain")
    books.play("make_depreciation_schedule", asset=second)
    books.play("post_depreciation", asset=second, through="2026-02-28")
    text = refusal(books, "dispose_asset", "fa_gain_loss_account", asset=second,
                   disposal_date="2026-02-28", kind="scrap")
    assert "gain or loss" in text, text
    assert books.read("get_asset", asset=second)["status"] == "registered"
    books.play("dispose_asset", asset=second, disposal_date="2026-02-28", kind="scrap",
               gain_loss_account="4220")
    assert ("4220", 3400, 0) in money_entries(books), money_entries(books)
    books.play("add_asset_category", **dict(plain, name="Plain two"))
    third, _ = register(books, category="Plain two")
    books.play("make_depreciation_schedule", asset=third)
    books.play("change_asset_category", category="Plain two", gain_loss_account="4220")
    books.play("make_depreciation_schedule", asset=third)
    books.play("post_depreciation", asset=third, through="2026-02-28")
    books.play("dispose_asset", asset=third, disposal_date="2026-02-28", kind="scrap")
    assert books.read("get_asset", asset=third)["status"] == "disposed"


def holds_at(book, number, end):
    """The asset's row and the two account totals of the register as of `end`."""
    report = register_report(book, end)
    row = next(r for r in report["assets"] if r["asset"] == number)
    return ((row["status"], row["disposal_date"], row["accumulated"], row["book_value"]),
            account_total(report, "1430")[:2], account_total(report, "1490")[2:])


def tied(amount):
    """A register total and its ledger balance, both `amount`."""
    return Decimal(amount), Decimal(amount)


def test_the_register_between_a_disposal_and_its_reversal(books, press):
    """A later reversal does not change what the register held on an earlier date."""
    number, _ = press
    books.play("dispose_asset", asset=number, disposal_date="2026-03-31", **SELL_BANK)
    books.play("reverse_asset_disposal", asset=number, reversal_date="2026-04-30")
    in_use = (("registered", None, "200.00", "3400.00"), tied("3600.00"), tied("200.00"))
    disposed = (("disposed", "2026-03-31", "300.00", "0.00"), tied("0.00"), tied("0.00"))
    assert holds_at(books, number, "2026-02-28") == in_use
    assert holds_at(books, number, "2026-03-31") == disposed
    assert holds_at(books, number, "2026-04-29") == disposed
    assert holds_at(books, number, "2026-04-30") == in_use


def test_the_register_keeps_a_month_reversed_later(books, press):
    """A depreciation line counts from its posting date until the date of its reversal."""
    number, _ = press
    books.play("reverse_depreciation", asset=number, month="2026-02", reversal_date="2026-04-30")
    both = (("registered", None, "200.00", "3400.00"), tied("3600.00"), tied("200.00"))
    assert holds_at(books, number, "2026-02-28") == both
    assert holds_at(books, number, "2026-04-30") == (
        ("registered", None, "100.00", "3500.00"), tied("3600.00"), tied("100.00"))
    books.play("reverse_depreciation", asset=number, month="2026-01", reversal_date="2026-04-30")
    books.play("remove_asset", asset=number)
    assert account_total(register_report(books, "2026-02-28"), "1490")[2:] == tied("200.00")


def test_the_register_keeps_the_account_each_month_was_posted_to(books, press):
    """A category's new accumulated account does not move what an earlier date held."""
    number, _ = press
    books.play("dispose_asset", asset=number, disposal_date="2026-03-31", **SELL_BANK)
    books.play("add_account", number="1390", name="Old depreciation", parent="1000")
    books.play("change_asset_category", category="Machinery", accumulated_account="1390")
    february = register_report(books, "2026-02-28")
    assert account_total(february, "1490")[2:] == tied("200.00"), february["accounts"]
    assert account_total(register_report(books), "1490")[2:] == tied("0.00")


def test_the_register_counts_a_cost_from_the_date_it_was_posted(books, press):
    """Before the bill's date the asset has no cost or book value in the books."""
    number, _ = press
    assert holds_at(books, number, "2026-01-14") == (
        ("registered", None, "0.00", "0.00"), tied("0.00"), tied("0.00"))


def test_the_bill_of_a_disposed_asset_cannot_be_cancelled(books, press):
    """The disposal cleared the cost, so cancelling the bill would clear it a second time."""
    number, bill = press
    books.play("dispose_asset", asset=number, disposal_date="2026-03-31", **SELL_BANK)
    text = refusal(books, "cancel_bill", "bill_is_asset_cost", bill=bill)
    assert number in text and "Reverse the disposal" in text, text
    books.play("reverse_asset_disposal", asset=number, reversal_date="2026-03-31")
    text = refusal(books, "cancel_bill", "bill_is_asset_cost", bill=bill)
    assert number in text and "Reverse the disposal" not in text, text


def account_balance(book, number, day):
    with book.engine.connect() as conn:
        ctx = company_ctx(conn)
        return ledger.balance(ctx, ledger.account_by_number(ctx, number)["id"], day)


def test_a_disposal_clears_the_account_each_month_was_posted_to(books, press):
    """A category's new accumulated account between two disposals leaves nothing on either account."""
    number, _ = press
    books.play("dispose_asset", asset=number, disposal_date="2026-02-28", kind="scrap")
    books.play("add_account", number="1390", name="Old depreciation", parent="1000")
    books.play("change_asset_category", category="Machinery", accumulated_account="1390")
    books.play("reverse_asset_disposal", asset=number, reversal_date="2026-02-28")
    saved = books.play("dispose_asset", asset=number, disposal_date="2026-03-31", kind="scrap")
    assert saved["data"]["accumulated"] == "300.00", saved
    for account in ("1490", "1390", "1430"):
        assert account_balance(books, account, date(2026, 3, 31)) == 0, account
    report = register_report(books, "2026-03-31")
    assert account_total(report, "1490")[2:] == tied("0.00")
    assert account_total(report, "1390")[2:] == tied("0.00")


def today(book):
    with book.engine.connect() as conn:
        return company_ctx(conn).today.isoformat()


def reverse_both_months(book, number):
    for month in ("2026-02", "2026-01"):
        book.play("reverse_depreciation", asset=number, month=month, reversal_date="2026-04-30")


def test_the_register_keeps_an_asset_removed_later(books, press):
    """An asset counts as removed only from the day it was removed."""
    number, _ = press
    reverse_both_months(books, number)
    books.play("remove_asset", asset=number)
    assert holds_at(books, number, "2026-02-28") == (
        ("registered", None, "200.00", "3400.00"), tied("3600.00"), tied("200.00"))
    report = register_report(books, today(books))
    row = next(r for r in report["assets"] if r["asset"] == number)
    assert (row["status"], row["book_value"]) == ("removed", "0.00"), row
    assert account_total(report, "1430")[:2] == (Decimal("0.00"), Decimal("3600.00"))


def test_a_line_registered_again_counts_once_on_each_date(books, press):
    """The cost of a released and re-registered line is in the register once, before and after the removal."""
    number, bill = press
    reverse_both_months(books, number)
    books.play("remove_asset", asset=number)
    again = books.play("add_asset", category="Machinery", name="Press again", source_document=bill,
                       in_use_date="2026-01-01")["data"]["number"]
    before = register_report(books, "2026-02-28")
    assert [r["asset"] for r in before["assets"]] == [number]
    assert account_total(before, "1430")[:2] == tied("3600.00"), before["accounts"]
    now = register_report(books, today(books))
    assert [(r["asset"], r["status"]) for r in now["assets"]] == [(number, "removed"), (again, "registered")]
    assert account_total(now, "1430")[:2] == tied("3600.00"), now["accounts"]


NO_SCHEDULE = "No depreciation schedule covers the months to 2026-03-31; no depreciation is posted for them."


def schedule_rows(book, number):
    card = book.card("dispose_asset", asset=number, disposal_date="2026-03-31", kind="scrap")
    return [row["value"] for row in card["rows"] if row["label"] == "Schedule"]


def test_the_disposal_card_says_when_no_schedule_covers_the_months(books, press):
    """An asset never scheduled, or whose schedule a change voided, is disposed of only with a word about it."""
    number, _ = press
    assert schedule_rows(books, number) == []
    second, _ = register(books)
    assert schedule_rows(books, second) == [NO_SCHEDULE]
    books.play("make_depreciation_schedule", asset=second)
    assert schedule_rows(books, second) == []
    books.play("change_asset", asset=second, name="Lathe")
    assert schedule_rows(books, second) == [NO_SCHEDULE]


def test_the_forecast_leaves_out_a_line_with_no_amount(books, press):
    """A zero line kept by an earlier schedule is neither forecast nor counted."""
    number, _ = press
    with books.engine.begin() as conn:
        ctx = company_ctx(conn)
        asset_id = conn.scalar(select(asset.c.id).where(asset.c.number == number))
        conn.execute(schedule_line.insert().values(id=new_id(), company_id=ctx.company_id, asset_id=asset_id,
            line_no=37, date=date(2029, 1, 31), amount="0.00", status="planned"))
    rows = books.read("get_report", report="asset_forecast")["rows"]
    assert rows and not any(row["month"] == "2029-01" for row in rows), rows


def registered_again(book, first, bill):
    """Take the asset off its bill line and register the line again, scheduled from January."""
    book.play("remove_asset", asset=first)
    again = book.play("add_asset", category="Machinery", name="Press again", source_document=bill,
                      in_use_date="2026-01-01")["data"]["number"]
    book.play("make_depreciation_schedule", asset=again)
    return again


def unposted(book, monkeypatch):
    """One asset with nothing posted, in books read on 20 December."""
    monkeypatch.setenv("ERPCLAW_TODAY", "2026-12-20")
    enable(book)
    book.play("add_asset_category", **CATEGORY)
    return register(book)


def test_a_line_registered_again_gives_its_cost_to_the_asset_that_depreciates(books, monkeypatch):
    """Before the removal, the asset whose months are in the books holds the cost; the removed one shows nothing."""
    first, bill = unposted(books, monkeypatch)
    again = registered_again(books, first, bill)
    books.play("post_depreciation", asset=again, through="2026-11-30")
    for end, accumulated, book in (("2026-01-31", "100.00", "3500.00"), ("2026-11-30", "1100.00", "2500.00")):
        assert holds_at(books, again, end) == (
            ("registered", None, accumulated, book), tied("3600.00"), tied(accumulated))
        assert [r["asset"] for r in register_report(books, end)["assets"]] == [again]


def test_a_line_registered_again_and_scrapped_leaves_no_cost_with_the_removed_asset(books, monkeypatch):
    """Once the new asset is scrapped, no row holds a book value on that date."""
    first, bill = unposted(books, monkeypatch)
    again = registered_again(books, first, bill)
    books.play("dispose_asset", asset=again, disposal_date="2026-11-30", kind="scrap")
    assert holds_at(books, again, "2026-11-30") == (
        ("disposed", "2026-11-30", "1100.00", "0.00"), tied("0.00"), tied("0.00"))
    assert [r["asset"] for r in register_report(books, "2026-11-30")["assets"]] == [again]


def test_two_assets_with_months_from_one_line_count_its_cost_once_and_say_where(books, press):
    """With months of both standing, the book values add up to the ledger and the row without the cost names it."""
    first, bill = press
    reverse_both_months(books, first)
    again = registered_again(books, first, bill)
    books.play("post_depreciation", asset=again, through="2026-03-31")
    period = dict(kind="from_to", start="2026-01-01", end="2026-03-31")
    out = books.act("get_report", report="asset_register", period=period)
    rows = {r["asset"]: (r["cost"], r["accumulated"], r["book_value"]) for r in out["data"]["assets"]}
    assert rows == {first: ("3600.00", "200.00", "3400.00"), again: ("0.00", "300.00", "-300.00")}, rows
    assert f"Its cost is counted at {first} on this date." in out["text"], out["text"]
    assert account_total(out["data"], "1430")[:2] == tied("3600.00")
    assert account_total(out["data"], "1490")[2:] == tied("500.00")


def test_a_disposal_dated_before_an_earlier_ones_reversal_is_refused(books, press):
    """The earlier disposal stands until its reversal date, so a second one starts there or later."""
    number, _ = press
    books.play("dispose_asset", asset=number, disposal_date="2026-03-31", **SELL_BANK)
    books.play("reverse_asset_disposal", asset=number, reversal_date="2026-04-30")
    posted = len(entries(books, "asset_disposal"))
    for day in ("2026-03-31", "2026-04-29"):
        text = refusal(books, "dispose_asset", "asset_disposal_overlaps", asset=number, disposal_date=day, **SELL_BANK)
        assert text.startswith(f"{number} was disposed of on 2026-03-31 and that disposal was reversed on 2026-04-30. "
                               "Give a disposal date on or after 2026-04-30."), text
    assert len(entries(books, "asset_disposal")) == posted
    assert books.read("get_asset", asset=number)["status"] == "registered"
    books.play("dispose_asset", asset=number, disposal_date="2026-04-30", **SELL_BANK)
    for end in ("2026-03-31", "2026-04-30"):
        assert account_total(register_report(books, end), "1430")[:2] == tied("0.00"), end


def test_a_disposal_reversed_on_its_own_date_leaves_earlier_dates_open(books, press):
    """It stood on no day, so the sale can be entered again at its true date."""
    number, _ = press
    books.play("dispose_asset", asset=number, disposal_date="2026-03-31", **SELL_BANK)
    books.play("reverse_asset_disposal", asset=number, reversal_date="2026-03-31")
    saved = books.play("dispose_asset", asset=number, disposal_date="2026-03-15", **SELL_BANK)
    assert saved["data"]["accumulated"] == "248.39", saved
    march = [r for r in books.read("get_asset", asset=number)["schedule"]
             if r["date"] == "2026-03-15" and r["status"] == "posted"]
    assert [r["amount"] for r in march] == ["48.39"], march
    for day in (date(2026, 3, 15), date(2026, 3, 31)):
        assert account_balance(books, "1430", day) == 0, day


def test_only_a_disposal_that_stood_on_some_day_limits_the_next_date(books, press):
    """A later one reversed on its own date does not lift the limit of an earlier one that stood."""
    number, _ = press
    books.play("dispose_asset", asset=number, disposal_date="2026-03-31", **SELL_BANK)
    books.play("reverse_asset_disposal", asset=number, reversal_date="2026-04-30")
    books.play("dispose_asset", asset=number, disposal_date="2026-05-31", **SELL_BANK)
    books.play("reverse_asset_disposal", asset=number, reversal_date="2026-05-31")
    text = refusal(books, "dispose_asset", "asset_disposal_overlaps", asset=number, disposal_date="2026-04-29",
                   **SELL_BANK)
    assert "was disposed of on 2026-03-31" in text and "on or after 2026-04-30" in text, text
    books.play("dispose_asset", asset=number, disposal_date="2026-04-30", **SELL_BANK)


def test_the_reversal_card_says_its_date_and_what_it_closes(books, press):
    """A reversal dated after the disposal says the earliest date a new disposal can take."""
    number, _ = press
    books.play("dispose_asset", asset=number, disposal_date="2026-03-31", **SELL_BANK)
    warning = (f"The reversal is dated 2026-04-30. {number} cannot be disposed of again before that date: a new "
               "disposal must be dated on or after it. To date a new disposal earlier than that, give 2026-03-31 as "
               "the reversal date.")
    card = books.card("reverse_asset_disposal", asset=number, reversal_date="2026-04-30")
    assert card["warnings"] == [warning] and card["filled_in"] == [], card
    assert ("Reversal date", "2026-04-30") in [(r["label"], r["value"]) for r in card["rows"]], card
    same_day = books.card("reverse_asset_disposal", asset=number, reversal_date="2026-03-31")
    assert same_day["warnings"] == [], same_day
    day = today(books)
    undated = books.card("reverse_asset_disposal", asset=number)
    assert undated["filled_in"] == [{"field": "reversal_date", "value": day, "why": "today",
                                     "text": f"{day}: you did not send reversal_date, so today is used."}], undated
    assert undated["warnings"][0].startswith(f"The reversal is dated {day}."), undated


def disposed_then_registered_again(book, first, bill):
    """Sell the asset in March, undo the sale at the end of April, then put its bill line on a new asset."""
    book.play("dispose_asset", asset=first, disposal_date="2026-03-31", **SELL_BANK)
    book.play("reverse_asset_disposal", asset=first, reversal_date="2026-04-30")
    reverse_both_months(book, first)
    book.play("remove_asset", asset=first)
    return book.play("add_asset", category="Machinery", name="Press again", source_document=bill,
                     in_use_date="2026-01-01")["data"]["number"]


def cost_on_every_day(book):
    """The cost account's balance at the end of each day of 2026."""
    start = date(2026, 1, 1)
    days = (start + timedelta(days=n) for n in range(365))
    return {day: account_balance(book, "1430", day) for day in days}


def postings(book):
    return len(entries(book, "asset_disposal")), len(entries(book, "asset_depreciation"))


@pytest.mark.parametrize("allowed", ["2026-04-30", "2026-05-15"])
def test_the_line_registered_again_waits_for_the_first_disposals_reversal(books, press, allowed):
    """The first asset's sale still takes the cost off until its reversal date, so the new one cannot before it."""
    first, bill = press
    again = disposed_then_registered_again(books, first, bill)
    posted = postings(books)
    for day in ("2026-03-15", "2026-03-31", "2026-04-29"):
        text = refusal(books, "dispose_asset", "asset_disposal_overlaps", asset=again, disposal_date=day, **SELL_BANK)
        assert text.startswith(f"{first} was disposed of on 2026-03-31 and that disposal was reversed on 2026-04-30. "
                               "Give a disposal date on or after 2026-04-30."), text
    assert postings(books) == posted
    assert books.read("get_asset", asset=again)["status"] == "registered"
    saved = books.play("dispose_asset", asset=again, disposal_date=allowed, **SELL_BANK)
    assert (saved["data"]["book_value"], saved["data"]["gain_loss"]) == ("3600.00", "-100.00"), saved
    balances = cost_on_every_day(books)
    assert min(balances.values()) == Decimal("0.00"), balances
    held = {day for day, amount in balances.items() if amount}
    assert {balances[day] for day in held} == {Decimal("3600.00")}
    off_from = date.fromisoformat(allowed)
    for day, amount in balances.items():
        if date(2026, 3, 31) <= day < date(2026, 4, 30) or day >= off_from:
            assert amount == Decimal("0.00"), day
    for end in ("2026-03-31", allowed):
        assert account_total(register_report(books, end), "1430")[:2] == tied("0.00"), end


def test_the_latest_reversal_of_any_asset_on_the_line_sets_the_date(books, press):
    """The refusal names the asset whose disposal stood last, whether another asset's or the asset's own."""
    first, bill = press
    again = disposed_then_registered_again(books, first, bill)
    books.play("dispose_asset", asset=again, disposal_date="2026-05-31", **SELL_BANK)
    books.play("reverse_asset_disposal", asset=again, reversal_date="2026-06-30")
    own = refusal(books, "dispose_asset", "asset_disposal_overlaps", asset=again, disposal_date="2026-04-29",
                  **SELL_BANK)
    assert own.startswith(f"{again} was disposed of on 2026-05-31") and "on or after 2026-06-30" in own, own
    books.play("remove_asset", asset=again)
    third = books.play("add_asset", category="Machinery", name="Press once more", source_document=bill,
                       in_use_date="2026-01-01")["data"]["number"]
    text = refusal(books, "dispose_asset", "asset_disposal_overlaps", asset=third, disposal_date="2026-06-29",
                   **SELL_BANK)
    assert text.startswith(f"{again} was disposed of on 2026-05-31 and that disposal was reversed on 2026-06-30."), text
    books.play("dispose_asset", asset=third, disposal_date="2026-06-30", **SELL_BANK)
    assert min(cost_on_every_day(books).values()) == Decimal("0.00")


def test_an_asset_from_another_cost_line_is_not_held_back(books, press):
    first, _ = press
    books.play("dispose_asset", asset=first, disposal_date="2026-03-31", **SELL_BANK)
    books.play("reverse_asset_disposal", asset=first, reversal_date="2026-04-30")
    other, _ = register(books)
    books.play("dispose_asset", asset=other, disposal_date="2026-03-31", **SELL_BANK)


def test_the_disposal_card_is_bound_to_the_other_assets_disposals(books, press):
    """The card and its approval read the same set, which holds the first asset's reversed disposal."""
    first, bill = press
    again = disposed_then_registered_again(books, first, bill)
    with books.engine.connect() as conn:
        ctx = company_ctx(conn)
        earlier = conn.scalar(select(disposal.c.id).join(asset, disposal.c.asset_id == asset.c.id)
                              .where(asset.c.number == first))
        reads = dispose_read_set(ctx, Dispose(asset=again, disposal_date="2026-04-30", **SELL_BANK))
    assert (disposal.name, earlier) in reads, reads


SCRAP = dict(kind="scrap")


def before_cost(number, bill, day, posted="2026-01-15"):
    return (f"{number} cannot be disposed of on {day}: its cost document {bill} is posted on {posted}. "
            f"Give a disposal date on or after {posted}.")


@pytest.mark.parametrize("terms", [SELL_BANK, SCRAP], ids=["sell", "scrap"])
def test_a_disposal_dated_before_its_cost_is_refused(books, press, terms):
    """The card and the commit both refuse, and the date the refusal gives then works."""
    number, bill = register(books)
    out = books.act("dispose_asset", asset=number, disposal_date="2026-01-14", **terms)
    assert (out.get("code"), out.get("field")) == ("asset_disposal_before_cost", "disposal_date"), out
    assert out["text"] == before_cost(number, bill, "2026-01-14"), out
    with books.engine.connect() as conn:
        with pytest.raises(Refusal) as stopped:
            commit_dispose(company_ctx(conn), Dispose(asset=number, disposal_date="2026-01-14", **terms), new_id())
    assert (stopped.value.code, stopped.value.data["field"]) == ("asset_disposal_before_cost", "disposal_date")
    assert entries(books, "asset_disposal") == []
    assert books.read("get_asset", asset=number)["status"] == "registered"
    books.play("dispose_asset", asset=number, disposal_date="2026-01-15", **terms)
    assert min(cost_on_every_day(books).values()) == Decimal("0.00")


def test_the_cost_date_is_said_before_the_posted_depreciation(books, press):
    """No reversal of depreciation makes a date before the cost work, so the date is refused first."""
    number, bill = press
    text = refusal(books, "dispose_asset", "asset_disposal_before_cost", asset=number, disposal_date="2026-01-14",
                   **SCRAP)
    assert text == before_cost(number, bill, "2026-01-14"), text


def test_a_reversal_later_than_the_cost_sets_the_date(books, press):
    """Before both limits the refusal gives the later one, the reversal date, and that date works."""
    number, _ = register(books)
    books.play("dispose_asset", asset=number, disposal_date="2026-03-31", **SELL_BANK)
    books.play("reverse_asset_disposal", asset=number, reversal_date="2026-04-30")
    text = refusal(books, "dispose_asset", "asset_disposal_overlaps", asset=number, disposal_date="2026-01-14",
                   **SELL_BANK)
    assert "on or after 2026-04-30." in text, text
    books.play("dispose_asset", asset=number, disposal_date="2026-04-30", **SELL_BANK)


@pytest.mark.parametrize("reversed_on", ["2026-01-10", "2026-01-15"])
def test_a_reversal_no_later_than_the_cost_leaves_the_cost_date(books, press, reversed_on):
    """Books may hold a disposal dated before its cost. Its reversal date would not work, so the cost's date is said."""
    number, bill = register(books)
    books.play("dispose_asset", asset=number, disposal_date="2026-01-15", **SELL_BANK)
    books.play("reverse_asset_disposal", asset=number, reversal_date="2026-01-31")
    with books.engine.begin() as conn:
        asset_id = conn.scalar(select(asset.c.id).where(asset.c.number == number))
        conn.execute(disposal.update().where(disposal.c.asset_id == asset_id).values(
            disposal_date=date(2026, 1, 2), reversal_date=date.fromisoformat(reversed_on)))
    text = refusal(books, "dispose_asset", "asset_disposal_before_cost", asset=number, disposal_date="2026-01-05",
                   **SELL_BANK)
    assert text == before_cost(number, bill, "2026-01-05"), text
    books.play("dispose_asset", asset=number, disposal_date="2026-01-15", **SELL_BANK)


def register_answer(book, end):
    """The register's text and the rows of its data by asset number, as of `end`."""
    period = dict(kind="from_to", start="2026-01-01", end=end)
    out = book.act("get_report", report="asset_register", period=period)
    lines = {line.split(" ", 1)[0]: line for line in out["text"].split("\n")}
    return lines, {row["asset"]: row for row in out["data"]["assets"]}


def cost_facts(row):
    return row["cost_in_books"], row["cost_posted_on"], row["cost_reversed_on"]


def test_the_register_says_a_cost_is_not_in_the_books_yet(books, press):
    """The row before the cost's date says why its book value is nothing, and the day of the cost says nothing."""
    number, bill = press
    words = f" Its cost is not in the books on this date: {bill} is posted on 2026-01-15."
    lines, rows = register_answer(books, "2026-01-14")
    assert lines[number].endswith("book value 0.00 USD." + words), lines
    assert cost_facts(rows[number]) == (False, "2026-01-15", None), rows
    lines, rows = register_answer(books, "2026-01-15")
    assert lines[number].endswith("book value 3,600.00 USD."), lines
    assert cost_facts(rows[number]) == (True, "2026-01-15", None), rows


def test_the_register_says_so_beside_depreciation_posted_before_the_cost(books, press):
    """Months posted before the cost's date keep their figures, and the row says the cost is not in the books."""
    number, bill = register(books, bill_date="2026-03-10")
    books.play("make_depreciation_schedule", asset=number)
    books.play("post_depreciation", asset=number, through="2026-02-28")
    lines, rows = register_answer(books, "2026-02-28")
    row = rows[number]
    assert (row["cost"], row["accumulated"], row["book_value"]) == ("3600.00", "200.00", "0.00"), row
    assert lines[number].endswith(f" Its cost is not in the books on this date: {bill} is posted on 2026-03-10."), lines
    assert cost_facts(row) == (False, "2026-03-10", None), row


def test_the_register_says_a_reversed_cost_was_reversed(books, press):
    """A cost that was in the books is not called not yet posted."""
    source = books.play("record_journal", date="2026-01-15", lines=[
        {"account": "1430", "debit": "1200.00"}, {"account": "1100", "credit": "1200.00"}])["data"]["number"]
    number = books.play("add_asset", category="Machinery", name="Lathe", source_document=source,
                        in_use_date="2026-01-01")["data"]["number"]
    books.play("reverse_journal", journal=source, date="2026-03-10")
    lines, rows = register_answer(books, "2026-03-09")
    assert "not in the books" not in lines[number] and rows[number]["book_value"] == "1200.00", lines
    assert cost_facts(rows[number]) == (True, "2026-01-15", None), rows
    lines, rows = register_answer(books, "2026-03-10")
    assert lines[number].endswith(
        f"book value 0.00 USD. Its cost is not in the books on this date: {source} was reversed on 2026-03-10."), lines
    assert cost_facts(rows[number]) == (False, "2026-01-15", "2026-03-10"), rows
    lines, rows = register_answer(books, "2026-01-14")
    assert lines[number].endswith(f"{source} is posted on 2026-01-15."), lines
    assert cost_facts(rows[number]) == (False, "2026-01-15", None), rows


def test_a_cost_not_in_the_books_is_counted_at_no_asset(books, press):
    """Where two assets have months from one line, neither row places a cost the books do not hold."""
    first, bill = register(books, bill_date="2026-03-10")
    books.play("make_depreciation_schedule", asset=first)
    books.play("post_depreciation", asset=first, through="2026-02-28")
    reverse_both_months(books, first)
    again = registered_again(books, first, bill)
    books.play("post_depreciation", asset=again, through="2026-02-28")
    lines, rows = register_answer(books, "2026-02-28")
    words = f" Its cost is not in the books on this date: {bill} is posted on 2026-03-10."
    assert lines[first].endswith(words) and lines[again].endswith(words), lines
    assert "counted at" not in lines[again], lines
    assert (rows[again]["cost"], rows[again]["book_value"]) == ("0.00", "-200.00"), rows


def test_the_card_names_the_posted_credit_it_counts(books, press):
    """The card, the result and its data say which line of which document is taken as the proceeds."""
    number, _ = press
    books.play("add_account", number="4230", name="Asset sales", parent="4000")
    journal = books.play("record_journal", lines=[{"account": "1100", "debit": "3500.00"},
                                                  {"account": "4230", "credit": "3500.00"}])["data"]["number"]
    line = credit_line(books, "journal", "4230")
    card = books.card("dispose_asset", asset=number, disposal_date="2026-03-31", kind="sell",
                      proceeds_document=journal.lower(), proceeds_line=line.line_no)
    rows = {row["label"]: row["value"] for row in card["rows"]}
    assert rows["Proceeds credit"] == f"{journal} line {line.line_no}, account 4230 Asset sales, 3,500.00 USD", rows
    saved = books.approve(card)
    assert saved["kind"] == "posted", saved
    assert f"Proceeds are the credit on line {line.line_no} of {journal}." in saved["text"], saved["text"]
    assert (saved["data"]["proceeds_document"], saved["data"]["proceeds_line"]) == (journal, line.line_no), saved


@pytest.mark.parametrize("terms", [SELL_BANK, SCRAP], ids=["sell", "scrap"])
def test_no_credit_is_named_without_a_posted_one(books, press, terms):
    number, _ = press
    card = books.card("dispose_asset", asset=number, disposal_date="2026-03-31", **terms)
    assert "Proceeds credit" not in [row["label"] for row in card["rows"]], card
    saved = books.approve(card)
    assert "line" not in saved["text"] and "proceeds_document" not in saved["data"], saved
    assert "proceeds_line" not in saved["data"], saved


def lathe_from_a_journal(book):
    """A lathe whose cost of 1200.00 is a journal line, dated 15 January."""
    source = book.play("record_journal", date="2026-01-15", lines=[
        {"account": "1430", "debit": "1200.00"}, {"account": "1100", "credit": "1200.00"}])["data"]["number"]
    number = book.play("add_asset", category="Machinery", name="Lathe", source_document=source,
                       in_use_date="2026-01-01")["data"]["number"]
    return source, number


def cost_reversed(number, source, first):
    return (f"{number} cannot be disposed of: its cost document {source} is reversed, so there is no cost to take "
            f"off. {first} If the cost was right, record it again, add the asset from the new document and dispose "
            "of that one.")


@pytest.mark.parametrize("depreciated", [False, True], ids=["nothing posted", "depreciated"])
@pytest.mark.parametrize("terms", [SELL_BANK, SCRAP], ids=["sell", "scrap"])
def test_a_disposal_of_a_reversed_cost_is_refused_and_the_way_out_works(books, press, terms, depreciated):
    """The card and the commit both refuse, and doing what the refusal says leads to a disposal."""
    source, number = lathe_from_a_journal(books)
    first = "Remove the asset."
    if depreciated:
        books.play("make_depreciation_schedule", asset=number)
        books.play("post_depreciation", asset=number, through="2026-02-28")
        first = (f"Reverse its posted depreciation first ({number} Jan 2026, {number} Feb 2026), "
                 "then remove the asset.")
    ask = dict(asset=number, disposal_date="2026-03-31", **terms)
    made_before = books.card("dispose_asset", **ask)
    books.play("reverse_journal", journal=source, date="2026-03-10")
    posted = postings(books)
    out = books.act("dispose_asset", **ask)
    assert (out.get("code"), out.get("field")) == ("fa_source_reversed", "asset"), out
    assert out["text"] == cost_reversed(number, source, first), out
    # no date makes it work, so a date before the cost is not what gets said
    text = refusal(books, "dispose_asset", "fa_source_reversed", **dict(ask, disposal_date="2026-01-14"))
    assert text == cost_reversed(number, source, first), text
    with books.engine.connect() as conn:
        with pytest.raises(Refusal) as stopped:
            commit_dispose(company_ctx(conn), Dispose(**ask), new_id())
    assert stopped.value.code == "fa_source_reversed"
    assert books.approve(made_before)["kind"] != "posted"
    assert postings(books) == posted
    assert books.read("get_asset", asset=number)["status"] == "registered"

    if depreciated:
        for month in ("2026-02", "2026-01"):
            books.play("reverse_depreciation", asset=number, month=month)
    books.play("remove_asset", asset=number)
    again, new_number = lathe_from_a_journal(books)
    books.play("make_depreciation_schedule", asset=new_number)
    books.play("dispose_asset", **dict(ask, asset=new_number))
    assert again != source
    assert account_balance(books, "1430", date(2026, 12, 31)) == Decimal("3600.00")  # the press alone


def test_a_disposal_is_still_reversed_after_its_cost_was(books, press):
    """The disposal can be undone as before; only a new one is refused. The cost's reversal is written to the ledger,
    as books hold it from before a counted journal was kept from being undone."""
    source, number = lathe_from_a_journal(books)
    books.play("dispose_asset", asset=number, disposal_date="2026-03-31", **SCRAP)
    # the journal is held while the disposal stands, but books can already hold its cost reversed
    with books.engine.begin() as conn:
        ctx = company_ctx(conn)
        ledger.reverse(ctx, ledger.posting_for_voucher(ctx, "journal", source)["id"], date(2026, 4, 10))
    books.play("reverse_asset_disposal", asset=number, reversal_date="2026-04-30")
    assert books.read("get_asset", asset=number)["status"] == "registered"
    assert account_balance(books, "1430", date(2026, 4, 30)) == Decimal("3600.00")
    text = refusal(books, "dispose_asset", "fa_source_reversed", asset=number, disposal_date="2026-04-29", **SCRAP)
    assert text == cost_reversed(number, source, "Remove the asset."), text
    books.play("remove_asset", asset=number)


def test_sold_and_scrapped_assets_are_listed_as_disposed(books, press):
    number, _ = press
    kept, _ = register(books, amount="1200.00")
    scrapped, _ = register(books, amount="600.00")
    for said, how in ((number, SELL_BANK), (scrapped, {"kind": "scrap"})):
        books.play("dispose_asset", asset=said, disposal_date="2026-03-31", **how)

    def listed(**fields):
        return [row["asset"] if "asset" in row else row["number"]
                for row in books.read("list_assets", **fields)["assets"]]

    assert listed(status="disposed") == [number, scrapped]
    assert listed(status="registered") == [kept]
    assert listed(status="disposed", category="Machinery") == [number, scrapped]
    assert listed() == [number, kept, scrapped]
    offered = REGISTRY.contracts["list_assets"].tool_schema()["function"]["parameters"]
    assert offered["properties"]["status"]["enum"] == ["registered", "removed", "disposed"]


def test_the_app_words_mention_selling_and_scrapping():
    plugin = REGISTRY.plugins["fixed_assets"]
    words = [area.words for area in plugin.manifest.areas] + [plugin.adds]
    for text in words:
        assert "selling" in text.lower() and "scrapping" in text.lower(), text
