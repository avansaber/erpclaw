"""Cost sources, the asset register and the bill that bought the asset."""
from decimal import Decimal
from pathlib import Path

import pytest
from sqlalchemy import select

from erpclaw_core import door, ledger, models as m
from erpclaw_core.catalogue import catalogue
from erpclaw_core.common import company_ctx
from erpclaw_core.plugins import REGISTRY
from move_in_support import hold_csv
from tests.projects.test_projects_time import Books
from test_usa_chart_categories import us_books

CATEGORY = dict(name="Machinery", cost_account="1430", accumulated_account="1490",
                depreciation_account="6500", method="straight_line", life_months=36)
PRESS = dict(name="Press", category="Machinery", in_use_date="2026-10-26")
LINE = dict(account="1430", asset=True, amount="3600.00")


@pytest.fixture
def books(us_books):
    book = Books(us_books[0])
    book.play("add_supplier", name="Elm")
    return book


def enable(book):
    book.play("switch_on_plugin", plugin="fixed_assets")


def record(book, *lines, submit=True):
    return book.play("record_bill", supplier="Elm", lines=list(lines), submit=submit)["data"]["number"]


def journal(book, debit, credit, amount):
    return book.play("record_journal", lines=[{"account": debit, "debit": amount},
                     {"account": credit, "credit": amount}])["data"]["number"]


def refusal(book, tool, code, **fields):
    out = book.act(tool, **fields)
    assert out.get("code") == code, out
    return out["text"]


def balance(book):
    with book.engine.connect() as conn:
        account = conn.scalar(select(m.account.c.id).where(m.account.c.number == "1430"))
        ctx = company_ctx(conn)
        return ledger.balance(ctx, account, ctx.today)


def bill_read(book, service, number):
    with book.engine.connect() as conn:
        ctx = company_ctx(conn)
        srv = REGISTRY.services["purchases." + service]
        return srv.fn(ctx, srv.input_model(bill=number))


@pytest.mark.parametrize("submit", [True, False])
def test_a_bill_line_marked_as_an_asset(books, submit):
    """1, 7. Mixed bill lines keep their posted order and cost in both bill paths."""
    refusal(books, "record_bill", "account_not_expense", supplier="Elm", lines=[{"account": "1430", "amount": "3600.00"}])
    refusal(books, "record_bill", "account_not_fixed_asset", supplier="Elm", lines=[dict(LINE, account="6100")])
    books.play("add_item", name="Inspection", price="20.00", kind="service", unit="each")
    ordered = dict(item="Inspection", quantity="1", rate="20.00", account="6100")
    books.play("create_purchase_order", supplier="Elm", delivery_date="2026-10-26", lines=[ordered])
    goods = {"item": "Inspection", "quantity": "1"}
    refusal(books, "record_bill", "bill_line_mixed", supplier="Elm", lines=[dict(goods, asset=True)])
    bill = record(books, goods, {"account": "6100", "amount": "10.00"}, LINE, dict(LINE, amount="75.00"), submit=submit)
    if not submit:
        draft = bill_read(books, "bill_asset_lines", bill)
        assert draft["state"] == "draft"
        assert [(r["ledger_line"], r["books_amount"]) for r in draft["lines"]] == [(None, None), (None, None)]
        books.play("submit_bill", bill=bill)
    assert balance(books) == Decimal("3675.00")
    expense_lines = bill_read(books, "bill_expense_lines", bill)["lines"]
    assert [(r["number"], r["amount"]) for r in expense_lines] == [("6100", "10.00")]
    asset_lines = bill_read(books, "bill_asset_lines", bill)["lines"]
    assert [(r["line"], r["ledger_line"], r["books_amount"]) for r in asset_lines] == [
        (3, 2, "3600.00"), (4, 3, "75.00")]
    if submit:
        enable(books)
        books.play("add_asset_category", **CATEGORY)
        fields = dict(PRESS, source_document=bill)
        refusal(books, "add_asset", "line_ambiguous", **fields)
        refusal(books, "add_asset", "fa_wrong_line", **fields, source_line=2)
        assert books.play("add_asset", **fields, source_line=4)["data"]["cost"] == "75.00"


@pytest.mark.parametrize("switch_off", [False, True])
def test_an_asset_takes_its_cost_once(books, switch_off):
    """2, 4, 6. One approval links the bill and tag, caps total cost and guards cancellation."""
    enable(books)
    bill = record(books, LINE)
    books.play("set_policy_limit", amount="1.00")
    assert books.play("add_asset_category", **CATEGORY)["ledger"] == []
    fields = dict(PRESS, source_document=bill)
    cancel = door.act(books.engine, "cancel_bill", {"bill": bill}, books.owner, conversation_id="cancel")
    assert cancel["kind"] == "card", cancel
    card = books.card("add_asset", **fields)
    number = "FA-2026-00001"
    assert ("Tag", "Asset: " + number) in [(r["label"], r["value"]) for r in card["rows"]]
    saved = books.approve(card)
    assert saved["kind"] == "posted" and saved["ledger"] == [], saved
    assert saved["data"]["number"] == number
    assert saved["data"]["cost"] == "3600.00"
    assert books.approve(card)["data"] == saved["data"]
    assert number in refusal(books, "add_asset", "fa_source_taken", **fields)
    tag = books.read("get_asset", asset=number)["tag"]
    assert tag["name"] == number and tag["value_id"] == saved["data"]["tag_value_id"]
    assert books.approve(cancel)["code"] == "bill_is_asset_cost"
    assert number in refusal(books, "cancel_bill", "bill_is_asset_cost", bill=bill)
    refusal(books, "record_supplier_credit", "credit_line_no_item", bill=bill,
            lines=[{"bill_line": 1, "quantity": "1"}])
    if switch_off:
        books.play("switch_off_plugin", plugin="fixed_assets")
        books.play("cancel_bill", bill=bill)
        enable(books)
        assert books.read("get_asset", asset=number)["source_status"] == "reversed"
    else:
        period = {"kind": "from_to", "start": "2026-10-01", "end": "2026-10-26"}
        sheet = books.read("get_report", report="balance_sheet", as_of=period["end"])
        trial = books.read("get_report", report="trial_balance", period=period)
        general = books.read("get_report", report="general_ledger", period=period, account="1430")
        assert next(r["amount"] for r in sheet["rows"] if r["number"] == "1430") == "3600.00"
        assert next(r["closing_debit"] for r in trial["rows"] if r["number"] == "1430") == "3600.00"
        assert general["accounts"][0]["closing"] == "3600.00"
        assert books.read("get_report", report="cash_flow", period=period)["investing"] == "-3600.00"
        source = journal(books, "1430", "1100", "500.00")
        waiting = books.card("add_asset", **dict(fields, source_document=source))
        journal(books, "1100", "1430", "500.00")
        assert books.approve(waiting)["code"] == "fa_over_balance"
        text = refusal(books, "add_asset", "fa_over_balance", **dict(fields, source_document=source))
        assert "4,100.00" in text and "3,600.00" in text
        assets = books.read("list_assets", category="Machinery", status="registered")["assets"]
        assert sum(Decimal(a["cost"]) for a in assets) == balance(books) == Decimal("3600.00")
        assert len(books.read("list_dimensions", kind="Asset")["kinds"][0]["values"]) == 1
        refusal(books, "change_asset", "fa_bad_life", asset=number, life_months=0)
        refusal(books, "change_asset", "fa_bad_residual", asset=number, residual="3600.00")
        changed = books.play("change_asset", asset=number, name="Shop press", residual="50.00")
        assert changed["data"]["source_document"] == bill and changed["data"]["cost"] == "3600.00"
        books.play("remove_asset", asset=number)
        replacement = books.play("add_asset", **fields)["data"]["number"]
        books.play("change_asset_category", category="Machinery", cost_account="1410")
        books.play("add_asset_category", **dict(CATEGORY, name="Workshop"))
        refusal(books, "add_asset", "fa_over_balance", **dict(fields, category="Workshop", source_document=source))
        assert books.read("get_asset", asset=replacement)["source_document"] == bill
        books.play("remove_asset", asset=replacement)
        books.play("cancel_bill", bill=bill)


def test_a_journal_line_and_the_opening_are_sources(books):
    """3, 5. Opening and journal debits supply cost, a reversed journal cannot."""
    enable(books)
    books.play("add_asset_category", **CATEGORY)
    hold_csv(books.engine, books.owner["name"], "balances.csv", b"Account,Debit,Credit\n1430,2000,\n3900,,2000\n")
    books.play("import_movein_balances", file="balances.csv", source="spreadsheet",
               column_map={"Account": "account", "Debit": "debit", "Credit": "credit"})
    for document, cost in [("OP-2026-00001", "2000.00"), (journal(books, "1430", "1100", "1200.00"), "1200.00")]:
        result = books.play("add_asset", **PRESS, source_document=document)
        assert result["data"]["cost"] == cost
    source = journal(books, "1430", "1100", "80.00")
    books.play("reverse_journal", journal=source)
    refusal(books, "add_asset", "fa_source_reversed", **PRESS, source_document=source)


def test_old_us_books_keep_1490(books):
    """8. Older roleless accounts keep their debit side under category changes."""
    enable(books)
    for field, role, number, parent in [
        ("accumulated_account", "accumulated_depreciation", "1495", "1000"),
        ("depreciation_account", "depreciation", "6505", "6000"),
    ]:
        requested = {"number": number, "name": "Second account", "parent": parent, "role": role}
        refusal(books, "add_asset_category", f"several_{role}_accounts",
                **{**CATEGORY, field: number, "new_accounts": [requested]})
    with books.engine.begin() as conn:
        conn.execute(m.account.update().where(m.account.c.number == "1490").values(account_type=None, normal_side="debit"))
    for field, account, code in [("cost_account", "6100", "fa_cost_account"),
                                 ("accumulated_account", "1430", "fa_accumulated_account"),
                                 ("depreciation_account", "1430", "fa_expense_account")]:
        refusal(books, "add_asset_category", code, **{**CATEGORY, field: account})
    books.play("add_asset_category", **CATEGORY)
    books.play("add_account", number="1390", name="Old depreciation", parent="1000")
    books.play("change_asset_category", category="Machinery", accumulated_account="1390")
    assert books.read("list_asset_categories")["categories"][0]["accumulated_account"] == "1390"
    with books.engine.connect() as conn:
        assert conn.execute(select(m.account.c.normal_side).where(m.account.c.number.in_(["1390", "1490"]))).scalars().all() == ["debit", "debit"]


def test_books_with_the_app_off(books):
    """9. Ordinary expense bills still post and cancel."""
    bill = record(books, {"account": "6100", "amount": "100.00"})
    assert books.play("cancel_bill", bill=bill)["ledger"]


def test_the_register_posts_nothing():
    """10. Register cards declare no voucher and invoke no posting function."""
    folder = Path(__file__).resolve().parents[2] / "plugins/erpclaw-fixed-assets"
    for path in folder.rglob("*.py"):
        if path.name not in ("depreciation.py", "disposal.py"):
            assert "ledger.post(" not in path.read_text()
            assert "ledger.reverse(" not in path.read_text()
    if folder.exists():
        from erpclaw_fixed_assets import MANIFEST
        assert set(MANIFEST.voucher_types) <= {"asset_depreciation", "asset_disposal"}
        assert set(MANIFEST.posting_types) <= {"asset_depreciation", "asset_disposal"}


def test_the_planned_entry_stands_with_the_app_off(books):
    """11. The catalogue offers the planned entry while the app is off."""
    def planned():
        with books.engine.connect() as conn:
            return "planned.assets" in {entry.id for entry in catalogue(conn)}
    assert planned()
    enable(books)
    assert not planned()


def test_registered_cost_uses_the_posted_tax_base_and_exchange_rate(base_books):
    """1, 2, 7. A tax-inclusive foreign bill supplies its actual debit in books currency."""
    books = Books(base_books)
    active = {a["name"] for a in books.read("list_plugins")["rows"] if a["status"] == "on"}
    if "fixed_assets" not in active:
        enable(books)
    if "usa" in active:
        books.play("switch_off_plugin", plugin="usa")
    books.play("add_supplier", name="Elm")
    books.play("add_account", number="1390", name="Accumulated depreciation", parent="1000")
    books.play("add_asset_category", **dict(CATEGORY, accumulated_account="1390"), new_accounts=[
        {"number": "1430", "name": "Machinery", "parent": "1000", "role": "fixed_asset"},
        {"number": "6500", "name": "Depreciation", "parent": "6000", "role": "depreciation"}])
    books.play("add_tax_rate", name="Included", kind="purchase", rate="6", price_included=True)
    bill = books.play("record_bill", supplier="Elm", currency="EUR", rate="1.1", submit=False,
                      lines=[dict(LINE, amount="106.00", taxes=["Included"])])["data"]["number"]
    books.play("submit_bill", bill=bill)
    out = bill_read(books, "bill_asset_lines", bill)
    assert out["currency"] == "EUR"
    line, = out["lines"]
    assert (line["amount"], line["books_amount"]) == ("106.00", "110.00")
    result = books.play("add_asset", **PRESS, source_document=bill)
    assert Decimal(result["data"]["cost"]) == balance(books) == Decimal("110.00")
