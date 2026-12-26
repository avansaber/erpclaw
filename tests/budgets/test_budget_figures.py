"""The row "Budget left" of every card that carries it: its text and the amounts recorded for it, in order.

Each card goes through the door, so the card's amounts are checked against its strings before it is stored. The
stored card gives the row and its figures; the figures stand in the order of the text.
"""
import pytest

from tests.budgets.scenarios import act, approve, save
from tests.card_figures import row_figures
from tests.payments_results.results_support import plant_finding, plant_link

DAY = "2026-03-10"
MONTHS = ["0"] * 2 + ["500.00"] + ["0"] * 9
LEFT = "Budget left"


@pytest.fixture
def books(base_books):
    save(base_books, "change_account", account="6100", name="Supplies")
    save(base_books, "add_supplier", name="Paper Mill")
    return base_books


def budget(books, action="warn", account="6100", months=MONTHS, **scope):
    return save(books, "set_budget", account=account, year=2026, months=months, action=action, **scope)


def bill(books, amount, *, draft=False):
    return act(books, "record_bill", supplier="Paper Mill", date=DAY, submit=not draft,
               lines=[{"account": "6100", "amount": amount}])


def left(books, card):
    assert card["kind"] == "card", card
    return row_figures(books, card["card_id"], LEFT)


UNDER = ("300.00 for 6100 Supplies in March 2026", ["300.00"])
OVER = ("-100.00 for 6100 Supplies in March 2026 · 100.00 over budget", ["-100.00", "100.00"])


def test_a_bill_shows_what_is_left_and_what_is_over(books):
    budget(books)
    assert left(books, bill(books, "200.00")) == [UNDER]
    assert left(books, bill(books, "600.00")) == [OVER]


def test_a_draft_bill_that_is_submitted_shows_what_is_left(books):
    budget(books)
    draft = approve(books, bill(books, "200.00", draft=True))["data"]["number"]
    assert left(books, act(books, "submit_bill", bill=draft)) == [UNDER]


def test_an_expense_shows_what_is_left(books):
    budget(books)
    assert left(books, act(books, "record_expense", account="6100", amount="200.00", date=DAY)) == [UNDER]


def test_a_journal_shows_what_is_left_for_each_budget(books):
    budget(books)
    budget(books, account="6200", months=["0"] * 2 + ["1000.00"] + ["0"] * 9)
    card = act(books, "record_journal", date=DAY, lines=[
        {"account": "6100", "debit": "600.00"}, {"account": "6200", "debit": "1200.00"},
        {"account": "1100", "credit": "1800.00"}])
    assert left(books, card) == [
        OVER, ("-200.00 for 6200 Electricity in March 2026 · 200.00 over budget", ["-200.00", "200.00"])]


def test_a_bank_line_entry_shows_what_is_left(books):
    budget(books)
    save(books, "import_statement", account="1100", file_name="march.csv",
         content="date,amount,description,reference\n2026-03-10,-200.00,Paper,ref\n")
    card = act(books, "post_line_entry", statement="march.csv", account="1100", line_no=1,
               entry_kind="expense", to_account="6100")
    assert left(books, card) == [UNDER]


def test_a_refiled_line_shows_what_is_left(books):
    budget(books)
    other = save(books, "record_journal", date=DAY,
                 lines=[{"account": "6200", "debit": "600.00"}, {"account": "1100", "credit": "600.00"}])
    card = act(books, "recategorize_transaction", voucher=other["number"], line=1, account="6100")
    assert left(books, card) == [OVER]


def test_provider_results_show_what_is_left(books, monkeypatch):
    monkeypatch.setenv("ERPCLAW_TODAY", DAY)
    save(books, "set_up_payments")
    save(books, "add_customer", name="Atlas")
    save(books, "add_item", name="Consultation", price="600.00", unit="each", kind="service")
    invoice = save(books, "create_invoice", customer="Atlas",
                   items=[{"item": "Consultation", "quantity": "1"}])["number"]
    link = plant_link(books, "stripe", invoice, "Atlas", "600.00")
    budget(books, account="6310")
    plant_finding(books, "stripe", "paid", "paid", "600.00", charge="charge",
                  link_id=link, invoice=invoice, fee="490.00", occurred=DAY)
    assert left(books, act(books, "post_provider_results")) == [
        ("10.00 for 6310 Provider Fees in March 2026", ["10.00"])]


def test_a_pay_run_shows_what_is_left(books):
    from tests.payroll_import.scenarios import set_payroll_map

    set_payroll_map(None, books)
    budget(books, "stop", "6110", months=["1000.00"] * 12)
    card = act(books, "import_pay_run", provider="Acme Payroll", run_id="R-1", pay_date="2026-03-15",
               period_start="2026-03-01", period_end="2026-03-15",
               lines=[{"code": "GROSS", "debit": "5000.00"}, {"code": "NET", "credit": "5000.00"}])
    assert left(books, card) == [
        ("-4,000.00 for 6110 Salaries and Wages in March 2026 · 4,000.00 over budget", ["-4000.00", "4000.00"])]


def _press(books):
    from tests.fixed_assets.scenarios import category_name

    category = category_name(books)
    source = save(books, "record_journal", date="2026-01-15", lines=[
        {"account": "1430", "debit": "3600.00"}, {"account": "1100", "credit": "3600.00"}])
    asset = save(books, "add_asset", category=category, source_document=source["number"],
                 name="Press", in_use_date="2026-01-15")["number"]
    save(books, "make_depreciation_schedule", asset=asset)
    return asset


def test_depreciation_shows_what_is_left_for_each_month(books):
    asset = _press(books)
    budget(books, "stop", "6500", months=["50.00"] * 2 + ["0"] * 10)
    card = act(books, "post_depreciation", asset=asset, through="2026-02-28")
    over = ("-50.00 for 6500 Depreciation expense in {month} 2026 · 50.00 over budget", ["-50.00", "50.00"])
    assert left(books, card) == [(over[0].format(month=month), over[1]) for month in ("January", "February")]


def test_a_disposal_shows_what_is_left_for_its_depreciation_and_its_loss(books):
    asset = _press(books)
    save(books, "add_account", number="6700", parent="6000", name="Loss on disposal")
    budget(books, "stop", "6500", months=["50.00"] * 2 + ["10.00"] + ["0"] * 9)
    budget(books, "stop", "6700", months=["0", "0", "1000.00"] + ["0"] * 9)
    card = act(books, "dispose_asset", asset=asset, disposal_date="2026-03-10", kind="scrap",
               gain_loss_account="6700")
    assert sorted(left(books, card)) == sorted([
        ("-50.00 for 6500 Depreciation expense in January 2026 · 50.00 over budget", ["-50.00", "50.00"]),
        ("-50.00 for 6500 Depreciation expense in February 2026 · 50.00 over budget", ["-50.00", "50.00"]),
        ("-22.26 for 6500 Depreciation expense in March 2026 · 22.26 over budget", ["-22.26", "22.26"]),
        ("-2,367.74 for 6700 Loss on disposal in March 2026 · 2,367.74 over budget", ["-2367.74", "2367.74"])])
