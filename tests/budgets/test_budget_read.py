"""Monthly budgets and posted spending through the books door."""
from concurrent.futures import ThreadPoolExecutor
from decimal import Decimal
import json

import pytest
from sqlalchemy import select

from erpclaw_core import door, models
from erpclaw_core.common import Refusal, company_ctx
from erpclaw_core.plugins import REGISTRY
from erpclaw_core.catalogue import catalogue
from tests.budgets.scenarios import act, approve, save


ANNUAL = {"account": "6100", "year": 2026, "year_amount": "1000.00", "action": "warn"}


@pytest.fixture
def books(base_books):
    save(base_books, "change_account", account="6100", name="Supplies")
    return base_books


def read(engine, tool="budget_against_actual", **fields):
    result = act(engine, tool, **fields)
    assert result["kind"] == "read", result
    return result


def test_months_sum_to_the_year(books):
    """4. Each decision has one effect and keeps its original answer."""
    save(books, "set_policy_limit", amount="5000.00")
    created = act(books, "set_budget", **{**ANNUAL, "year_amount": 1000})
    first = approve(books, created)["data"]
    number = first["number"]
    assert number.startswith("BUD-")
    row, = read(books)["data"]["rows"]
    assert [m["budget"] for m in row["months"]] == ["83.33"] * 11 + ["83.37"]
    changed = act(books, "change_budget", budget=number, months=["25.00"] * 12, action="stop")
    second = approve(books, changed)["data"]
    listed, = read(books, "list_budgets")["data"]["rows"]
    assert (listed["year_total"], listed["action"]) == ("300.00", "stop")
    archived = act(books, "archive_budget", budget=number)
    third = approve(books, archived)["data"]
    for card, expected in ((created, first), (changed, second), (archived, third)):
        assert approve(books, card)["data"] == expected
        with books.connect() as conn:
            key, reads = conn.execute(select(models.approval.c.operation_key, models.approval.c.read_set_json)
                                      .where(models.approval.c.id == card["card_id"])).one()
            contract = REGISTRY.contracts[card["action"]]
            assert (contract.moves_money, contract.policy_class) == (False, "ask")
            assert contract.find_by_operation_key(company_ctx(conn), key).data == expected
            tables = [table for table, _, _ in json.loads(reads)]
            assert {"budget", "account", "fiscal_year"} <= set(tables)
            if card == created:
                assert {"company", "currency"} <= set(tables)
            else:
                assert tables.count("budget_month") == 12
    row, = read(books, "list_budgets")["data"]["rows"]
    assert row["archived"]
    assert act(books, "set_budget", **{**ANNUAL, "year_amount": "0.06"})["code"] == "budget_bad_amount"


def test_actuals_for_a_bill_a_reversal_and_a_foreign_bill(books):
    """5. Bills use posted books amounts and reversals use their own dates."""
    save(books, "set_budget", account="6100", year=2026, months=["100.00"] * 12, action="warn")
    save(books, "add_supplier", name="Paper Mill")
    bill = save(books, "record_bill", supplier="Paper Mill", date="2026-03-07",
                lines=[{"account": "6100", "amount": "300.00"}])
    save(books, "cancel_bill", bill=bill["number"], date="2026-04-07")
    save(books, "record_bill", supplier="Paper Mill", date="2026-05-07", currency="EUR", rate="1.20",
         lines=[{"account": "6100", "amount": "100.00"}])
    direct = read(books)
    assert direct["data"] == read(books, "get_report", report="budget_against_actual")["data"]
    assert "reversal" in direct["text"].lower()
    row, = direct["data"]["rows"]
    march, april, may = row["months"][2:5]
    assert [(m["actual"], m["left"]) for m in (march, april, may)] == [
        ("300.00", "-200.00"), ("-300.00", "400.00"), ("120.00", "-20.00")]
    assert Decimal(march["share_spent"]) == 3
    assert row["totals"] == {"budget": "1200.00", "actual": "120.00", "left": "1080.00", "share_spent": "0.1"}


def test_the_text_rounds_the_share_and_the_data_stays_exact(books):
    save(books, "set_budget", account="6100", year=2026, months=["83.33"] * 12, action="warn")
    save(books, "record_expense", account="6100", amount="300", date="2026-03-05")
    result = read(books)
    march = result["data"]["rows"][0]["months"][2]
    assert march["share_spent"].startswith("3.60014400576")
    assert "share spent 3.6001\n" in result["text"]
    assert "3.60014" not in result["text"]


def test_a_closed_years_actual_is_not_zero(books):
    """6. Closing preserves spending and prevents every edit, even a pending card."""
    annual = {**ANNUAL, "year": 2025}
    number = save(books, "set_budget", **annual)["number"]
    save(books, "record_expense", account="6100", amount="300", date="2025-03-05")
    before = read(books)["data"]
    assert before["rows"][0]["totals"]["actual"] == "300.00"
    edit = {"budget": number, "action": "stop"}
    save(books, "lock_periods", through="2025-12-31")
    pending = act(books, "change_budget", **edit)
    save(books, "close_year", year=2025)
    late = door.approve(books, pending["card_id"], pending["digest"], door.person(books))
    assert (late["kind"], late["code"]) == ("refusal", "budget_year_closed")
    assert before == read(books)["data"]
    for tool, fields in (("set_budget", annual), ("change_budget", edit), ("archive_budget", {"budget": number})):
        result = act(books, tool, **fields)
        assert (result["code"], result["text"]) == ("budget_year_closed",
                                                  "2025 is closed; its budgets can be read, not changed.")
    assert read(books, "list_budgets")["data"]["rows"][0]["action"] == "warn"


def test_a_tag_scope_counts_only_its_tag(books):
    """7 and 9. Tagged scopes are independent and include only matching activity."""
    save(books, "add_dimension_kind", name="Department")
    for value in ("Sales", "Ops"):
        save(books, "add_dimension_value", kind="Department", name=value)
        fields = {**ANNUAL, "tag_kind": "Department", "tag_value": value}
        save(books, "set_budget", **fields)
        assert act(books, "set_budget", **fields)["code"] == "budget_exists"
    save(books, "set_budget", **ANNUAL)
    for name, amount in (("Sales", "30"), ("Ops", "50"), (None, "20")):
        save(books, "record_expense", account="6100", amount=amount, dimensions={"Department": name} if name else {})
    rows = read(books)["data"]["rows"]
    assert [r["totals"]["actual"] for r in rows] == ["30.00", "50.00", "100.00"]


def test_a_merged_account_is_followed(books):
    """8. The budget on the source follows spending onto the final account."""
    save(books, "set_budget", **ANNUAL)
    save(books, "add_account", number="6190", parent="6000", name="Office")
    for number, amount in (("6100", "30"), ("6190", "50")):
        save(books, "record_expense", account=number, amount=amount)
    save(books, "merge_accounts", source="6100", target="6190")
    assert read(books)["data"]["rows"][0]["totals"]["actual"] == "80.00"


def test_one_live_budget_per_account_year_and_tag(books):
    """9. Archiving keeps history and releases the untagged scope."""
    cards = [act(books, "set_budget", **{**ANNUAL, "action": action}) for action in ("warn", "stop")]
    owner = door.person(books)
    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(lambda c: door.approve(books, c["card_id"], c["digest"], owner), cards))
    posted, = [r for r in results if r["kind"] == "posted"]
    refused, = [r for r in results if r["kind"] == "refusal"]
    assert refused["code"] == "budget_exists"
    number = posted["data"]["number"]
    duplicate = act(books, "set_budget", **ANNUAL)
    assert (duplicate["code"], duplicate["text"]) == ("budget_exists", "6100 Supplies already has a budget for 2026.")
    save(books, "archive_budget", budget=number)
    assert save(books, "set_budget", **ANNUAL)["number"] != number
    for account in ("4100", "6000"):
        assert act(books, "set_budget", **{**ANNUAL, "account": account})["kind"] == "refusal"


def test_the_planned_entry_stands_with_the_app_off(base_books):
    """10. Switch-on delivers the planned area and actuals need Reports."""
    save(base_books, "switch_off_plugin", plugin="budgets")
    with base_books.connect() as conn:
        assert "planned.budgets" in {entry.id for entry in catalogue(conn)}
    card = act(base_books, "switch_on_plugin", plugin="Budgets app")
    assert {r["label"]: r["value"] for r in card["rows"]}["Adds"] == (
        "A budget per account and year, by month, and how spending stands against it.")
    approve(base_books, card)
    with base_books.connect() as conn:
        assert "planned.budgets" not in {entry.id for entry in catalogue(conn)}
    save(base_books, "switch_off_plugin", plugin="reports")
    for tool, fields in (("budget_against_actual", {}), ("get_report", {"report": "budget_against_actual"})):
        off = act(base_books, tool, **fields)
        assert (off["kind"], off["plugin"]) == ("switch_on", "reports"), off
        contract = REGISTRY.contracts[tool]
        with base_books.connect() as conn, pytest.raises(Refusal) as error:
            contract.run(company_ctx(conn), contract.input_model(**fields))
        assert (error.value.code, error.value.data["plugin"]) == ("plugin_not_enabled", "reports")
        assert "Reports app" in error.value.message


def test_explicit_months_follow_a_fiscal_year_starting_in_april():
    """4. The first amount belongs to the first saved fiscal period."""
    from conftest import drop_everything, empty_books
    from erpclaw_core.db import mark_demo
    from erpclaw_core.setup import create_company

    engine = empty_books()
    try:
        create_company(engine, "April Books", currency="KWD", fy_start_month=4)
        mark_demo(engine)
        save(engine, "set_budget", account="6100", year=2026, year_amount="1.000", action="warn")
        row, = read(engine)["data"]["rows"]
        assert [m["budget"] for m in row["months"]] == ["0.083"] * 11 + ["0.087"]
        save(engine, "change_budget", budget=row["number"], months=[0] * 11 + ["120.005"])
        row, = read(engine)["data"]["rows"]
        first, last = row["months"][0], row["months"][-1]
        assert (first["from"][5:], last["to"][5:]) == ("04-01", "03-31")
        assert first["share_spent"] is None
        assert last["budget"] == row["totals"]["budget"] == "120.005"
    finally:
        drop_everything(engine)
        engine.dispose()


def test_budget_downgrade_preserves_saved_budgets(books):
    from alembic import command
    from sqlalchemy import inspect
    from erpclaw_core import migrate

    with books.connect() as conn:
        transaction = conn.begin()
        command.downgrade(migrate.config(conn), "budgets@base")
        assert not {"budget", "budget_month"}.intersection(inspect(conn).get_table_names())
        transaction.rollback()
    number = save(books, "set_budget", **ANNUAL)["number"]
    save(books, "archive_budget", budget=number)
    with books.begin() as conn, pytest.raises(RuntimeError, match="budget"):
        command.downgrade(migrate.config(conn), "budgets@base")
    assert read(books, "list_budgets")["data"]["rows"][0]["year_total"] == "1000.00"
