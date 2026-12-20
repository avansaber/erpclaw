"""Bill project time and reconcile it with the tagged books."""

from dataclasses import replace
from decimal import Decimal

import pytest
from sqlalchemy import func, select

from erpclaw_core import dimensions, models as m
from erpclaw_core.common import company_ctx
from erpclaw_core.plugins import REGISTRY, call_service
from erpclaw_sales import tables as sales
from erpclaw_sales.make_invoice import MakeInvoiceIn, preview_make_invoice
from tests.make_invoice import maker_plugin
from tests.service_plugins import install
from tests.support.books import Books as TrialBooks, server_url
from tests.support.demo_books import seed_base

from test_projects_time import Books, HARBOR


PERIOD = {"kind": "from_to", "start": "2026-01-01", "end": "2026-12-31"}
BILL = {"project": "Harbor", "taxes": ["VAT"]}
POSTING = [("1200", "debit", "1056.00"), ("2210", "credit", "96.00"), ("4200", "credit", "960.00")]


def _time(books, task="Design", hours="2", **overrides):
    return books.play("record_time", **{"project": "Harbor", "task": task, "date": "2026-10-20",
                                          "hours": hours, **overrides})["data"]["number"]


@pytest.fixture
def harbor(base_books, request):
    books = Books(base_books)
    books.start_projects()
    tag_kind = getattr(request, "param", None)
    if tag_kind:
        books.play("add_dimension_kind", name=tag_kind)
    books.play("add_project", **HARBOR)
    books.play("add_tax_rate", name="VAT", kind="sale", rate="10", start="2026-01-01")
    for name in ("Design", "Build"):
        books.play("add_task", project="Harbor", name=name)
    _time(books)
    _time(books, hours="3", date="2026-10-21")
    _time(books, task="Build", hours="4", bill_rate="90.00", date="2026-10-22")
    return books


def _posting(result):
    entry, = result["ledger"]
    assert entry["voucher_type"] == "sales_invoice"
    return sorted((line["account"], line["side"], line["amount"]) for line in entry["lines"])


def _invoice_count(books):
    with books.engine.connect() as conn:
        return conn.scalar(select(func.count()).select_from(sales.invoice))


def _service_legs(lines):
    return sorted((line["account_number"], "debit", line["debit"]) if line["debit"] != "0.00"
                  else (line["account_number"], "credit", line["credit"]) for line in lines)


def _ordinary_invoice(monkeypatch):
    trials = TrialBooks(server_url())
    try:
        engine = trials.open(trials.create_database(f"{trials.prefix}_test"))
        seed_base(engine)
        books = Books(engine)
        books.play("add_account", name="Consulting", parent="4000", number="4200")
        books.play("add_tax_rate", name="VAT", kind="sale", rate="10", start="2026-01-01")
        books.play("add_dimension_kind", name="Project")
        books.play("add_dimension_value", kind="Project", name="Harbor")
        with engine.connect() as conn:
            customer = conn.scalar(select(m.party.c.id).where(m.party.c.name == "Hooli"))
            account = conn.scalar(select(m.account.c.id).where(m.account.c.number == "4200"))
        lines = [{"account_id": account, "amount": amount, "taxes": ["VAT"], "dimensions": {"Project": "Harbor"}}
                 for amount in ("600.00", "360.00")]
        with monkeypatch.context() as patch:
            install(patch, engine, maker_plugin.maker())
            invoice = books.play(maker_plugin.CARD, invoices=[{"customer_id": customer, "lines": lines}])
        return invoice["data"]["outs"][0]["total"], _posting(invoice)
    finally:
        trials.close()


def _links(books):
    from erpclaw_projects.tables import time_entry

    with books.engine.connect() as conn:
        return list(conn.scalars(select(time_entry.c.billing_id).order_by(time_entry.c.number)))


def _check_invoice_lines(books, card, invoice_id, kind, name, count):
    rows = {row["label"]: row["value"] for row in card["rows"]}
    with books.engine.connect() as conn:
        line = sales.invoice_line
        saved = conn.execute(select(line.c.dimension_set_id, line.c.note, line.c.amount)
                             .where(line.c.invoice_id == invoice_id).order_by(line.c.line_no)).all()
        tags = dimensions.names_of(company_ctx(conn), [row.dimension_set_id for row in saved])
    assert len(saved) == count
    for i, row in enumerate(saved, 1):
        (stored_kind, stored_name), = tags[row.dimension_set_id].items()
        assert (stored_kind, stored_name) == (kind, name)
        assert rows["Project"] == stored_name
        assert rows["Tag"] == f"{stored_kind}: {stored_name}"
        assert rows[f"Line {i}"] == f"{row.note} · {row.amount} USD"
    return [row.note for row in saved]


def test_billing_card_uses_the_saved_tag_for_taskless_time(base_books):
    from erpclaw_projects.tables import project

    books = Books(base_books)
    books.start_projects()
    saved = books.play("add_project", **{**HARBOR, "name": "North-Pier"})["data"]
    _time(books, project=saved["number"], task=None)

    # Give the project a different display spelling with the same lookup key.
    with books.engine.begin() as conn:
        conn.execute(project.update().where(project.c.company_id == company_ctx(conn).company_id,
                                            project.c.number == saved["number"]).values(name="North Pier"))
    found = books.read("get_project", project="Northpier")
    assert (found["name"], found["tag"]["name"], found["tag"]["value_id"]) == (
        "North Pier", "North-Pier", saved["tag_value_id"])

    card = books.card("bill_project_time", project="Northpier")
    result = books.approve(card)
    assert result["kind"] == "posted", result
    notes = _check_invoice_lines(books, card, result["data"]["invoice_id"], "Project", "North-Pier", 1)
    assert notes == ["Time: North-Pier, 2 h at 120.00, 2026-10-20 to 2026-10-20"]


def test_billing_card_debits_and_credits_match_the_posted_invoice(harbor):
    card = harbor.card("bill_project_time", **BILL)
    result = harbor.approve(card)
    assert result["kind"] == "posted", result
    assert _posting(result) == POSTING

    posting, = result["ledger"]
    expected = []
    for leg in posting["lines"]:
        party = f" ({leg['party']})" if leg["party"] else ""
        expected.append(f"{leg['account']} {leg['name']}: {leg['side']} {Decimal(leg['amount']):,.2f} USD{party}")
    assert sorted(row["text"] for row in card["books"]) == sorted(expected)


def test_billing_takes_each_entry_once(harbor, monkeypatch):
    """1. Grouped time uses the Sales figures, tags, maker and one standing invoice."""
    harbor.play("close_project", project="Harbor")
    card = harbor.card("bill_project_time", **BILL)
    rows = [(row["label"], row["value"]) for row in card["rows"]]
    assert ("Time entries", "3, 9 h") in rows
    assert ("Tax", "VAT on 960.00 = 96.00") in rows
    assert sorted((row["text"].split()[0], row["amount"]) for row in card["books"]) == [
        (account, amount) for account, _, amount in POSTING]
    result = harbor.approve(card)
    assert result["kind"] == "posted", result
    assert _posting(result) == POSTING
    data = result["data"]
    assert (data["number"], data["total"], data["hours"]) == ("PB-2026-00001", "1056.00", "9")
    assert _ordinary_invoice(monkeypatch) == (data["total"], _posting(result))
    assert data["invoice"] == "INV-2026-00001"
    with harbor.engine.connect() as conn:
        inv = conn.execute(select(sales.invoice).where(
            sales.invoice.c.number == data["invoice"])).mappings().one()
        assert (inv["made_by"], inv["outside_order_id"]) == ("projects", data["number"])
        lines = conn.execute(select(sales.invoice_line).where(
            sales.invoice_line.c.invoice_id == inv["id"]).order_by(sales.invoice_line.c.note)).mappings().all()
        assert [(r["note"], format(r["amount"], "f")) for r in lines] == [
            ("Time: Build, 4 h at 90.00, 2026-10-22 to 2026-10-22", "360.00"),
            ("Time: Design, 5 h at 120.00, 2026-10-20 to 2026-10-21", "600.00"),
        ]
    tagged = harbor.read("list_tagged_lines", kind="Project", value="Harbor")["lines"]
    assert [(row["account"], row["credit"]) for row in tagged] == [("4200", "960.00")]
    links = _links(harbor)
    assert len(set(links)) == 1 and links[0] is not None
    assert harbor.approve(card)["data"] == data
    assert _invoice_count(harbor) == 1
    harbor.refuse("bill_project_time", "proj_nothing_to_bill", "Project Harbor has no unbilled time up to 2026-10-26.",
                  **BILL)


def test_a_cancelled_invoice_frees_its_time(harbor, monkeypatch):
    """2. Sales cancels and rebills. Projects reads a simulated credited invoice status."""
    first = harbor.play("bill_project_time", **BILL)["data"]
    billed = harbor.read("list_time", state="billed")["entries"]
    assert len(billed) == 3 and {row["invoice"] for row in billed} == {first["invoice"]}
    entry = billed[0]["number"]
    harbor.refuse("cancel_time", "proj_time_billed",
                  f"Time entry {entry} is billed on invoice {first['invoice']}; cancel that invoice in sales first.",
                  entry=entry)
    harbor.play("cancel_invoice", invoice=first["invoice"])
    assert harbor.read("list_time", state="unbilled")["hours"] == "9"
    assert harbor.read("get_project", project="Harbor")["hours_unbilled"] == "9"
    second = harbor.play("bill_project_time", **BILL)["data"]
    assert second["number"] == "PB-2026-00002"
    rows = harbor.read("list_project_billings", project="Harbor")["billings"]
    assert [(r["number"], r["status"], r["hours"]) for r in rows] == [
        (second["number"], "submitted", "9"), (first["number"], "cancelled", "9")]
    assert harbor.read("list_projects")["projects"][0]["hours_unbilled"] == "0"
    credit = harbor.act("create_credit_note", invoice=second["invoice"], everything=True)
    assert credit["code"] == "credit_line_without_item"
    # Sales refuses credit notes for account lines. Supply the credited answer through the service boundary.
    service = REGISTRY.services["sales.invoice_state"]

    def credited_status(ctx, inp):
        result = service.fn(ctx, inp)
        if result["number"] == second["invoice"]:
            return {**result, "status": "credited", "outstanding": "0.00", "credited": result["total"]}
        return result

    monkeypatch.setitem(REGISTRY.services, "sales.invoice_state", replace(service, fn=credited_status))
    assert harbor.read("list_time", state="billed")["hours"] == "9"
    assert harbor.read("list_project_billings", project="Harbor")["billings"][0]["status"] == "credited"


def test_a_billing_card_goes_stale(harbor):
    """3. Newly eligible and already billed time invalidate a waiting card."""
    old = harbor.card("bill_project_time", **BILL)
    _time(harbor, hours="1")
    stale = harbor.approve(old)
    assert stale["kind"] == "card" and stale["card_id"] != old["card_id"], stale
    assert _invoice_count(harbor) == 0
    assert harbor.read("list_project_billings", project="Harbor")["billings"] == []
    assert _links(harbor) == [None] * 4
    fresh = harbor.card("bill_project_time", **BILL)
    harbor.play("bill_project_time", **BILL)
    ended = harbor.approve(fresh)
    assert (ended["kind"], ended["code"]) == ("refusal", "proj_nothing_to_bill"), ended
    assert _invoice_count(harbor) == 1


def test_refusals(base_books):
    """4. Missing terms and more than twenty groups leave the books and time unchanged."""
    books = Books(base_books)
    books.start_projects()
    terms = {"bill_rate": "120.00", "cost_rate": "40.00"}
    books.play("add_project", name="No customer", **terms)
    books.refuse("bill_project_time", "proj_no_customer",
                 "Project No customer has no customer; name one with change_project first.", project="No customer")
    books.play("add_project", name="North-Pier", customer="Hooli", **terms)
    books.play("change_project", project="Northpier", bill_rate="145.00")
    project = books.read("get_project", project="Northpier")
    assert (project["bill_rate"], project["income_account"]) == ("145.00", None)
    books.refuse("bill_project_time", "proj_no_income_account", "Name an income account for project North-Pier.",
                 project="Northpier")
    books.play("add_project", **HARBOR)
    for number in range(21):
        task = f"Visit {number + 1}"
        books.play("add_task", project="Harbor", name=task)
        _time(books, task=task)
    books.refuse("bill_project_time", "proj_too_many_lines",
                 "This billing needs 21 invoice lines; an invoice holds 20. Bill up to an earlier date.",
                 project="Harbor")
    assert _invoice_count(books) == 0
    assert _links(books) == [None] * 21

    for _ in range(2):
        _time(books, project="Northpier", task=None, hours="0.25", bill_rate="0.01")
    card = books.card("bill_project_time", project="Northpier", income_account="Consulting")
    rounded = books.approve(card)["data"]
    assert (rounded["hours"], rounded["total"]) == ("0.5", "0.01")
    notes = _check_invoice_lines(books, card, rounded["invoice_id"], "Project", "North-Pier", 1)
    assert notes == ["Time: North-Pier, 0.5 h at 0.01, 2026-10-20 to 2026-10-20"]


def _record_costs(books, kind="Project"):
    books.play("add_supplier", name="Dock Works")
    tags = {kind: "Harbor"}
    books.play("record_bill", supplier="Dock Works",
               lines=[{"account": "6100", "amount": "500.00", "dimensions": tags}])
    books.play("record_expense", account="6100", amount="50.00", dimensions=tags)


def _job_cost(books, period=PERIOD):
    return books.read("get_report", report="project_job_cost", period=period)["rows"][0]


@pytest.mark.parametrize("harbor", ["Pro-ject"], indirect=True)
def test_job_cost_keeps_the_two_rates_apart(harbor):
    """5. The report separates tagged books income and costs from the cost of time."""
    report = harbor.act("get_report", report="project_job_cost", period=PERIOD)
    assert report["kind"] == "read", report
    card = harbor.card("bill_project_time", project="Har-bor", taxes=["VAT"])
    result = harbor.approve(card)
    assert result["kind"] == "posted", result
    _check_invoice_lines(harbor, card, result["data"]["invoice_id"], "Pro-ject", "Harbor", 2)
    _record_costs(harbor, "Pro-ject")
    _time(harbor, hours="1")
    harbor.play("change_project", project="Harbor", cost_rate="55.00")
    assert harbor.read("get_project", project="Harbor")["cost_rate"] == "55.00"
    figures = _job_cost(harbor)
    assert figures == {
        "project": "PRJ-2026-00001", "name": "Harbor", "income": "960.00", "costs": "550.00",
        "books_margin": "410.00", "hours_recorded": "10", "hours_billed": "9", "hours_unbilled": "1",
        "unbilled_value": "120.00", "time_cost": "400.00", "margin_after_time": "10.00",
    }
    harbor.play("close_project", project="Harbor")
    harbor.play("add_project", **{**HARBOR, "name": "Wharf"})
    query = {"report": "project_job_cost", "period": PERIOD}
    assert [row["name"] for row in harbor.read("get_report", **query)["rows"]] == ["Wharf"]
    assert harbor.read("get_report", project="Harbor", **query)["rows"] == [figures]
    harbor.refuse("get_report", "proj_unknown", "There is no project Pier.", project="Pier", **query)
    bad = harbor.act("get_report", report="project_job_cost",
                     period={**PERIOD, "start": "2027-01-01"})
    assert bad["code"] == "invalid_period"
    harbor.play("switch_off_plugin", plugin="reports")
    off = harbor.act("get_report", report="project_job_cost")
    assert (off["kind"], off["plugin"]) == ("switch_on", "reports"), off


def test_the_closing_entry_does_not_empty_the_job_cost(harbor, monkeypatch):
    """6. The job cost keeps the activity after the fiscal year is closed."""
    report = harbor.act("get_report", report="project_job_cost", period=PERIOD)
    assert report["kind"] == "read", report
    harbor.play("bill_project_time", **BILL)
    _record_costs(harbor)
    monkeypatch.setenv("ERPCLAW_TODAY", "2027-01-07")
    harbor.play("lock_periods", through="2026-12-31")
    harbor.play("close_year", year=2025)
    harbor.play("close_year", year=2026)
    row = _job_cost(harbor)
    assert (row["income"], row["costs"]) == ("960.00", "550.00")


def test_account_sums_follow_merges_and_tags(harbor):
    """7. Reports follow a merged account and keep only the chosen tag when requested."""
    assert "reports.account_sums" in REGISTRY.services
    harbor.play("add_account", name="Travel", parent="6000", number="6120")
    harbor.play("record_expense", account="6120", amount="50.00", dimensions={"Project": "Harbor"})
    harbor.play("record_expense", account="6100", amount="10.00")
    harbor.play("merge_accounts", source="6120", target="6100")
    tag = harbor.read("get_project", project="Harbor")["tag"]["value_id"]
    fields = {"from": PERIOD["start"], "to": PERIOD["end"], "roots": ["expense"]}
    with harbor.engine.connect() as conn:
        ctx = company_ctx(conn)
        all_rows = call_service(ctx, "projects", "reports.account_sums", fields)["rows"]
        tagged = call_service(ctx, "projects", "reports.account_sums",
                              {**fields, "tag": {"kind": "Project", "value_id": tag}})["rows"]
    expense = harbor.read("get_report", report="profit_and_loss", period=PERIOD)["expense_total"]
    assert [(r["number"], r["debit"], r["credit"]) for r in all_rows] == [("6100", expense, "0.00")]
    assert [(r["number"], r["debit"], r["credit"]) for r in tagged] == [("6100", "50.00", "0.00")]


def test_billing_posts_no_wage_line(harbor, monkeypatch):
    """8. Both the existing Sales preview and the billing use only receivable, tax and income."""
    with harbor.engine.connect() as conn:
        customer = conn.scalar(select(m.party.c.id).where(m.party.c.name == "Hooli"))
        account = conn.scalar(select(m.account.c.id).where(m.account.c.number == "4200"))
        preview = preview_make_invoice(company_ctx(conn), MakeInvoiceIn(
            customer_id=customer, lines=[
                {"account_id": account, "amount": amount, "taxes": ["VAT"], "dimensions": {"Project": "Harbor"}}
                for amount in ("600.00", "360.00")]))
    assert _service_legs(preview["lines"]) == POSTING
    if "bill_project_time" in REGISTRY.contracts:
        assert _posting(harbor.play("bill_project_time", **BILL)) == POSTING
    else:
        assert _ordinary_invoice(monkeypatch)[1] == POSTING


def test_sales_off_refuses_only_the_billing(harbor):
    """9. Without Sales, unlinked time still records and reads."""
    for app in ("pos", "shop_link", "warehouse", "sales_documents", "payments"):
        if any(row["name"] == app and row["status"] == "on" for row in harbor.read("list_plugins")["rows"]):
            harbor.play("switch_off_plugin", plugin=app)
    harbor.play("switch_off_plugin", plugin="sales")
    off = harbor.act("bill_project_time", **BILL)
    assert (off["kind"], off["plugin"]) == ("switch_on", "sales"), off
    _time(harbor)
    assert harbor.read("list_time", state="billed")["entries"] == []
    assert harbor.read("list_time", state="unbilled")["hours"] == "11"
