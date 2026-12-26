"""Monthly schedules, reversals and the ledger reads for the press."""
from datetime import date
from decimal import Decimal
from pathlib import Path

import pytest
from sqlalchemy import select

from erpclaw_books_server.due_work import collect
from erpclaw_core import door, ledger, models as m
from erpclaw_core.common import Refusal, company_ctx, new_id
from erpclaw_fixed_assets.tables import asset, schedule_line
from test_asset_register import CATEGORY, LINE, books, enable, refusal, us_books


def register(book, amount="3600.00", **terms):
    bill = book.play("record_bill", supplier="Elm", date="2026-01-15",
                     lines=[dict(LINE, amount=amount)])["data"]["number"]
    number = book.play("add_asset", category="Machinery", name="Press", source_document=bill,
                       in_use_date="2026-01-15", **terms)["data"]["number"]
    return number, bill


@pytest.fixture
def press(books):
    enable(books)
    books.play("add_asset_category", **CATEGORY)
    return register(books)


def test_the_schedule_sums_to_the_cost(books, press):
    """1. Whole months, cumulative rounding and declining balance down to residual."""
    first, _ = press
    second, _ = register(books, "1000.00")
    third, _ = register(books, "1000.00", method="declining_balance", yearly_rate="40", residual="300.00")
    small, _ = register(books, "0.01", life_months=2)
    assert books.play("make_depreciation_schedule")["ledger"] == []
    refusal(books, "make_depreciation_schedule", "fa_has_schedule", asset=first)
    for number in (first, second, third):
        rows = books.read("get_asset", asset=number)["schedule"]
        assert (len(rows), rows[0]["date"], rows[-1]["date"]) == (36, "2026-01-31", "2028-12-31")
        amounts = [Decimal(r["amount"]) for r in rows]
        if number == first:
            assert set(amounts) == {100}
        elif number == second:
            assert amounts[:4] == list(map(Decimal, ["27.78", "27.78", "27.77", "27.78"]))
            assert sum(amounts) == 1000
        else:
            assert amounts[:2] == list(map(Decimal, ["33.33", "32.22"]))
            assert min(amounts) >= 0 and sum(amounts) == 700
            assert amounts[-1] == Decimal("5.26")

    tiny = books.read("list_depreciation", asset=small)["schedule"]
    assert [(r["date"], r["amount"]) for r in tiny] == [("2026-01-31", "0.01")]
    refusal(books, "make_depreciation_schedule", "fa_nothing_to_schedule")


def test_a_due_line_posts_once(books, press):
    """2, 5, 9, 10. Two tagged vouchers, their reports and protected labels, and a cancelled source."""
    number, _ = press
    books.play("make_depreciation_schedule", asset=number)
    card = books.card("post_depreciation", through="2026-02-28")
    saved = books.approve(card)
    assert saved["kind"] == "posted" and saved["data"]["total"] == "200.00", saved
    assert books.approve(card)["data"] == saved["data"]
    refusal(books, "post_depreciation", "fa_nothing_due", through="2026-02-28")
    assert books.read("list_depreciation")["assets"] == [{"asset": number, "book_value": "3400.00"}]
    tagged = books.read("list_tagged_lines", kind="Asset", value=number)
    assert tagged["count"] == 4
    with books.engine.begin() as conn:
        ctx = company_ctx(conn)
        postings = conn.execute(select(m.posting).where(m.posting.c.voucher_type == "asset_depreciation")
                                .order_by(m.posting.c.seq)).mappings().all()
        assert len(postings) == 2
        for posting in postings:
            entries = conn.execute(select(m.account.c.number, m.ledger_entry.c.debit, m.ledger_entry.c.credit)
                .join(m.ledger_entry, m.account.c.id == m.ledger_entry.c.account_id)
                .where(m.ledger_entry.c.posting_id == posting["id"]).order_by(m.ledger_entry.c.line_no)).all()
            assert entries == [("6500", 100, 0), ("1490", 0, 100)]
        assert ledger.verify_chain(conn, ctx.company_id) is None
        lines = [ledger.Line(ledger.account_by_number(ctx, "6500")["id"], debit=Decimal(100)),
                 ledger.Line(ledger.account_by_number(ctx, "1490")["id"], credit=Decimal(100))]
        with pytest.raises(Refusal) as err:
            ledger.post(ctx, postings[0]["posting_date"], "asset_depreciation", postings[0]["voucher_id"], lines)
        assert err.value.code == "duplicate_voucher"
    assert "reverse the depreciation line" in refusal(books, "recategorize_transaction", "document_has_undo",
                                                       voucher=str(postings[0]["seq"]), line=1, account="6100")
    period = dict(kind="from_to", start="2026-01-01", end="2026-02-28")
    balances = books.read("get_report", report="balance_sheet", as_of=period["end"])["rows"]
    amounts = {r["number"]: Decimal(r["amount"]) for r in balances}
    assert amounts["1430"] == 3600 and amounts["1490"] == -200
    profit = books.read("get_report", report="profit_and_loss", period=period)
    assert any(r["number"] == "6500" and Decimal(r["amount"]) == 200 for r in profit["rows"])
    cash = books.read("get_report", report="cash_flow", period=period)
    assert Decimal(cash["net_change"]) == 0
    assert any("depreciation" in r["name"].lower() and Decimal(r["amount"]) == 200 for r in cash["rows"])
    for rows in (books.read("list_transactions", account="6500", period=period)["rows"],
                 books.read("get_report", report="general_ledger", account="6500", period=period)["lines"]):
        assert {r["voucher"] for r in rows} == {number + " Jan 2026", number + " Feb 2026"}


def test_cancel_while_the_schedule_is_unposted(books, press):
    """2. Cancelling the bill with the app off invalidates even a prepared posting card."""
    number, bill = press
    books.play("make_depreciation_schedule", asset=number)
    card = door.act(books.engine, "post_depreciation", {"asset": number, "through": "2026-03-31"},
                    books.owner, conversation_id="monthly")
    assert card["kind"] == "card", card
    books.play("switch_off_plugin", plugin="fixed_assets")
    books.play("cancel_bill", bill=bill)
    enable(books)
    assert books.approve(card).get("code") == "fa_source_reversed"
    refusal(books, "post_depreciation", "fa_source_reversed", asset=number, through="2026-03-31")


def test_a_reversed_line_posts_again_under_a_new_id(books, press):
    """3, 7. Reversals preserve history and unlock asset, category and removal cards."""
    number, _ = press
    books.play("make_depreciation_schedule", asset=number)
    books.play("post_depreciation", through="2026-02-28")
    for tool, fields in [("change_asset", dict(asset=number, name="Mill")),
                         ("change_asset_category", dict(category="Machinery", life_months=48)),
                         ("remove_asset", dict(asset=number))]:
        refusal(books, tool, "fa_has_posted", **fields)
    feb = dict(asset=number, month="2026-02", reversal_date="2026-02-28")
    refusal(books, "reverse_depreciation", "reversal_before_original", **dict(feb, reversal_date="2026-02-01"))
    books.play("reverse_depreciation", **feb)
    refusal(books, "reverse_depreciation", "fa_line_not_posted", **feb)
    history = books.read("list_depreciation", asset=number)
    assert history["book_value"] == "3500.00"
    rows = [r for r in history["schedule"] if r["date"] == "2026-02-28"]
    old, = [r for r in rows if r["status"] == "reversed"]
    new, = [r for r in rows if r["status"] == "planned"]
    assert old["id"] != new["id"] and new["replaces_id"] == old["id"] and new["amount"] == old["amount"]
    with books.engine.begin() as conn:
        ctx = company_ctx(conn)
        for account, expected in (("6500", 100), ("1490", -100)):
            account_id = ledger.account_by_number(ctx, account)["id"]
            assert ledger.balance(ctx, account_id, date(2026, 2, 28)) == expected
        with pytest.raises(Refusal) as err:
            ledger.reverse(company_ctx(conn), old["posting_id"], date(2026, 2, 28))
        assert err.value.code == "already_reversed"
    books.play("post_depreciation", through="2026-02-28")
    assert books.read("get_asset", asset=number)["book_value"] == "3400.00"
    books.play("reverse_depreciation", **feb)
    books.play("reverse_depreciation", asset=number, month="2026-01")
    books.play("change_asset_category", category="Machinery", life_months=48)
    assert {r["status"] for r in books.read("get_asset", asset=number)["schedule"]} == {"void", "reversed"}
    books.play("change_asset", asset=number, life_months=12)
    books.play("make_depreciation_schedule", asset=number)
    books.play("remove_asset", asset=number)
    assert not any(r["status"] == "planned" for r in books.read("get_asset", asset=number)["schedule"])


def test_due_work_and_the_year_end_line(books, press):
    """4, 6. A locked month stays due and refuses the whole posting card."""
    number, _ = press
    day = date(2026, 3, 31)

    def due():
        return [r for r in collect(books.engine, day)["services"] if r["service"] == "fixed_assets.due_work"]

    def checklist():
        return books.act("run_year_end_checklist", year=2026)["text"]

    books.play("switch_off_plugin", plugin="fixed_assets")
    assert due() == []
    assert "Depreciation:" not in checklist()
    enable(books)
    assert due() == [{"service": "fixed_assets.due_work", "count": 0, "summary": "No depreciation is due."}]
    assert "Depreciation: nothing is due." in checklist()
    books.play("make_depreciation_schedule", asset=number)
    books.play("post_depreciation", through="2026-02-28")
    assert due() == [{"service": "fixed_assets.due_work", "count": 1, "summary": "1 depreciation line is due."}]
    second, _ = register(books, "1000.00")
    books.play("make_depreciation_schedule", asset=second)
    books.play("lock_periods", through="2026-01-31")
    assert second in refusal(books, "post_depreciation", "period_closed", through="2026-03-31")
    assert books.read("get_asset", asset=number)["book_value"] == "3400.00"
    result = books.act("run_year_end_checklist", year=2026)
    assert "Depreciation: 22 lines up to 2026-12-31 are not posted." in result["text"]
    assert result["data"]["items"][-1] == {
        "name": "depreciation", "pass": False, "figure": "22 lines up to 2026-12-31 are not posted"}


def test_never_through_the_journal():
    """8. Depreciation never goes through a journal service."""
    folder = Path(__file__).resolve().parents[2] / "plugins/erpclaw-fixed-assets/src"
    assert all("journal.make_entry" not in path.read_text() for path in folder.rglob("*.py"))


def test_a_locked_period_refuses(books, press):
    """4. A locked month refuses the whole posting card and names the line."""
    number, _ = press
    books.play("make_depreciation_schedule", asset=number)
    books.play("lock_periods", through="2026-01-31")
    text = refusal(books, "post_depreciation", "period_closed", through="2026-02-28")
    assert number + " Jan 2026" in text
    assert books.read("get_asset", asset=number)["book_value"] == "3600.00"
    assert all(r["status"] == "planned" for r in books.read("get_asset", asset=number)["schedule"])


def test_the_reports_after_two_months(books, press):
    """5. The balance sheet, profit and loss and cash flow after two months."""
    number, _ = press
    books.play("make_depreciation_schedule", asset=number)
    books.play("post_depreciation", through="2026-02-28")
    period = dict(kind="from_to", start="2026-01-01", end="2026-02-28")
    amounts = {r["number"]: Decimal(r["amount"]) for r in
               books.read("get_report", report="balance_sheet", as_of=period["end"])["rows"]}
    assert amounts["1430"] == 3600 and amounts["1490"] == -200
    profit = books.read("get_report", report="profit_and_loss", period=period)
    assert any(r["number"] == "6500" and Decimal(r["amount"]) == 200 for r in profit["rows"])
    on_cash = books.read("get_report", report="profit_and_loss", period=period, basis="cash")
    assert any(r["number"] == "6500" and Decimal(r["amount"]) == 200 for r in on_cash["rows"])
    cash = books.read("get_report", report="cash_flow", period=period)
    assert Decimal(cash["net_change"]) == 0
    assert any("depreciation" in r["name"].lower() and Decimal(r["amount"]) == 200 for r in cash["rows"])
    tagged = books.read("list_tagged_lines", kind="Asset", value=number)
    assert tagged["count"] == 4
    with books.engine.begin() as conn:
        assert ledger.verify_chain(conn, company_ctx(conn).company_id) is None


def test_changes_wait_for_reversals(books, press):
    """7. Changes, category changes and removal wait until posted lines are reversed."""
    number, _ = press
    books.play("make_depreciation_schedule", asset=number)
    books.play("post_depreciation", through="2026-01-31")
    for tool, fields in [("change_asset", dict(asset=number, name="Mill")),
                         ("change_asset_category", dict(category="Machinery", life_months=48)),
                         ("remove_asset", dict(asset=number))]:
        text = refusal(books, tool, "fa_has_posted", **fields)
        assert number in text
    books.play("reverse_depreciation", asset=number, month="2026-01")
    books.play("change_asset", asset=number, name="Mill")
    rows = books.read("get_asset", asset=number)["schedule"]
    assert {r["status"] for r in rows} == {"void", "reversed"}
    books.play("make_depreciation_schedule", asset=number)
    assert any(r["status"] == "planned" for r in books.read("get_asset", asset=number)["schedule"])


def test_the_label(books, press):
    """9. Transaction and ledger reads show the asset and month."""
    number, _ = press
    books.play("make_depreciation_schedule", asset=number)
    books.play("post_depreciation", through="2026-01-31")
    period = dict(kind="from_to", start="2026-01-01", end="2026-01-31")
    rows = books.read("list_transactions", account="6500", period=period)["rows"]
    assert {r["voucher"] for r in rows} == {number + " Jan 2026"}
    lines = books.read("get_report", report="general_ledger", account="6500", period=period)["lines"]
    assert {r["voucher"] for r in lines} == {number + " Jan 2026"}


def test_recategorize_refuses_a_depreciation_line(books, press):
    """10. Recategorize offers the reversal words for a depreciation posting."""
    number, _ = press
    books.play("make_depreciation_schedule", asset=number)
    books.play("post_depreciation", through="2026-01-31")
    with books.engine.connect() as conn:
        posting = conn.execute(select(m.posting).where(
            m.posting.c.voucher_type == "asset_depreciation")).mappings().one()
        assert posting["voucher_type"] == "asset_depreciation"
    text = refusal(books, "recategorize_transaction", "document_has_undo",
                   voucher=str(posting["seq"]), line=1, account="6100")
    assert "reverse the depreciation line" in text


def test_months_with_nothing_to_depreciate_never_block_the_others(books, press):
    """A declining balance reaches its residual early; no later month is planned, posted or due."""
    second, _ = press
    early, _ = register(books, "1000.00", method="declining_balance", yearly_rate="100",
                        residual="900.00", life_months=12)
    books.play("make_depreciation_schedule")
    rows = books.read("get_asset", asset=early)["schedule"]
    assert [(r["date"], r["amount"]) for r in rows] == [("2026-01-31", "83.33"), ("2026-02-28", "16.67")]
    # a line kept at zero by an earlier schedule
    with books.engine.begin() as conn:
        ctx = company_ctx(conn)
        asset_id = conn.scalar(select(asset.c.id).where(asset.c.number == early))
        conn.execute(schedule_line.insert().values(id=new_id(), company_id=ctx.company_id, asset_id=asset_id,
            line_no=3, date=date(2026, 3, 31), amount="0.00", status="planned"))
    saved = books.play("post_depreciation", through="2026-04-30")["data"]
    assert (saved["count"], saved["total"]) == (6, "500.00")
    assert books.read("get_asset", asset=second)["book_value"] == "3200.00"
    assert books.read("get_asset", asset=early)["book_value"] == "900.00"
    refusal(books, "post_depreciation", "fa_nothing_due", asset=early, through="2026-04-30")
    due = [r for r in collect(books.engine, date(2026, 4, 30))["services"] if r["service"] == "fixed_assets.due_work"]
    assert due == [{"service": "fixed_assets.due_work", "count": 0, "summary": "No depreciation is due."}]
    text = books.act("run_year_end_checklist", year=2026)["text"]
    assert "Depreciation: 8 lines up to 2026-12-31 are not posted." in text


def test_a_line_with_no_period_is_named(books, press):
    """Every refusal of a posting card names the asset and month it stopped at."""
    number, _ = press
    early = books.play("add_asset", category="Machinery", name="Lathe", in_use_date="2020-01-15",
                       source_document=record_cost(books, "500.00"))["data"]["number"]
    books.play("make_depreciation_schedule")
    text = refusal(books, "post_depreciation", "no_period", through="2026-02-28")
    assert early + " Jan 2020" in text
    assert books.read("get_asset", asset=number)["book_value"] == "3600.00"


def record_cost(books, amount):
    return books.play("record_bill", supplier="Elm", date="2026-01-15",
                      lines=[dict(LINE, amount=amount)])["data"]["number"]


def card_text(books, tool, **fields):
    card = door.act(books.engine, tool, fields, books.owner, conversation_id="schedule-cards")
    assert card["kind"] == "card", card
    return "\n".join(f"{row['label']}: {row['value']}" for row in card["rows"])


AGAIN = "Voids 36 planned months. Make the depreciation schedule again."


def test_the_change_card_names_the_voided_months(books, press):
    number, _ = press
    assert "Voids" not in card_text(books, "change_asset", asset=number, name="Mill")
    books.play("make_depreciation_schedule", asset=number)
    assert AGAIN in card_text(books, "change_asset", asset=number, name="Mill")


def test_the_remove_card_names_the_voided_months(books, press):
    number, _ = press
    assert "Voids" not in card_text(books, "remove_asset", asset=number)
    books.play("make_depreciation_schedule", asset=number)
    text = card_text(books, "remove_asset", asset=number)
    assert "Voids 36 planned months. If the asset is registered again, make the depreciation schedule again." in text


def test_the_category_card_names_the_voided_months_of_each_asset(books, press):
    first, _ = press
    second, _ = register(books, "1000.00", life_months=1)
    assert "Voids" not in card_text(books, "change_asset_category", category="Machinery", name="Plant")
    books.play("make_depreciation_schedule")
    text = card_text(books, "change_asset_category", category="Machinery", name="Plant")
    assert f"Schedule of {first}: {AGAIN}" in text
    assert f"Schedule of {second}: Voids 1 planned month. Make the depreciation schedule again." in text


def test_the_asset_tag_of_a_depreciation_asks_for_no_tag_on_other_cards(books, press):
    """The tag that a depreciation carries is the program's own: a journal card after it gets no Tags row, until a
    person tags a journal line."""
    number, _ = press
    books.play("make_depreciation_schedule", asset=number)
    books.play("post_depreciation", through="2026-02-28")
    lines = [{"account": "6100", "debit": "40.00"}, {"account": "1100", "credit": "40.00"}]
    card = books.card("record_journal", lines=lines)
    assert [row["value"] for row in card["rows"] if row["label"] == "Tags"] == []
    assert "tag" not in books.approve(card)["text"]
    books.play("record_journal", lines=[{**lines[0], "dimensions": {"Asset": number}}, lines[1]])
    card = books.card("record_journal", lines=lines)
    assert [row["value"] for row in card["rows"] if row["label"] == "Tags"] == [
        "None. These books tag lines with Asset."]
