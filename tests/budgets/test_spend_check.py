"""Budget checks through the spend cards and the approved posting transaction."""
import json

import pytest
from sqlalchemy import func, select

from erpclaw_core import door, models as m
from erpclaw_core.common import company_ctx
from erpclaw_core.plugins import call_service
from tests.budgets.scenarios import act, approve, save
from tests.payments_results.results_support import plant_finding, plant_link

DAY = "2026-03-10"
MONTHS = ["0"] * 2 + ["500.00"] + ["0"] * 9


@pytest.fixture
def spend_books(base_books):
    save(base_books, "change_account", account="6100", name="Supplies")
    save(base_books, "add_supplier", name="Paper Mill")
    return base_books


def budget(books, action="warn", account="6100", **scope):
    return save(books, "set_budget", **({"account": account, "year": 2026, "months": MONTHS,
                                         "action": action} | scope))


def bill(books, amount, *, draft=False, date=DAY):
    fields = {"supplier": "Paper Mill", "date": date, "submit": not draft,
              "lines": [{"account": "6100", "amount": amount}]}
    return act(books, "record_bill", **fields)


def budget_rows(card):
    assert card["kind"] == "card", card
    return [r["value"] for r in card["rows"] if r["label"] == "Budget left"]


def policy_class(books, card):
    assert card["kind"] == "card", card
    with books.connect() as conn:
        stored = conn.scalar(select(m.approval.c.card_json).where(m.approval.c.id == card["card_id"]))
    return json.loads(stored).get("policy_class")


def counts(books):
    with books.connect() as conn:
        return tuple(conn.scalar(select(func.count()).select_from(table)) for table in
                     (m.posting, m.ledger_entry))


def warnings(books):
    answer = act(books, "list_budget_warnings")
    assert answer["kind"] == "read", answer
    return answer["data"]["rows"]


def test_bill_warning_and_replay(spend_books):
    """1, 2, 6. Under-budget spending posts normally; a warning overrides the owner's limit."""
    books = spend_books
    number = budget(books)["number"]
    under = bill(books, "200.00")
    assert budget_rows(under) == ["300.00 for 6100 Supplies in March 2026"]
    with books.connect() as conn:
        _, reads = conn.execute(select(m.approval.c.id, m.approval.c.read_set_json)
                                .where(m.approval.c.id == under["card_id"])).one()
    assert {"budget", "budget_month"} <= {table for table, _, _ in json.loads(reads)}
    approve(books, under)
    assert warnings(books) == []
    save(books, "set_policy_limit", amount="1000.00")
    over = bill(books, "600.00")
    assert policy_class(books, over) == "ask"
    assert "over budget" in budget_rows(over)[0]
    before = counts(books)
    saved = approve(books, over)
    replay = approve(books, over)
    assert (replay["data"], replay["text"], replay["ledger"]) == (saved["data"], saved["text"], [])
    assert counts(books) == (before[0] + 1, before[1] + 2)
    row, = warnings(books)
    assert (row["budget"], row["document"], row["amount_over"], row["actor"]) == (
        number, saved["data"]["number"], "300.00", "owner")
    with books.connect() as conn:
        audit, = conn.execute(select(m.audit_log).where(m.audit_log.c.action == "budget_warning")).mappings()
        assert (audit["actor"], json.loads(audit["detail"])["amount_over"]) == ("owner", "300.00")
        due = call_service(company_ctx(conn), "budgets", "reports.account_sums", {
            "from": DAY, "to": DAY, "roots": ["expense"]})
        assert next(r["debit"] for r in due["rows"] if r["number"] == "6100") == "800.00"
    from alembic import command
    from erpclaw_core import migrate
    from erpclaw_core.plugins import REGISTRY
    with books.connect() as conn:
        ctx = company_ctx(conn)
        svc = REGISTRY.services["budgets.due_work"]
        assert svc.fn(ctx, svc.input_model()) == {"count": 1, "summary": "1 spend went over its budget."}
        ctx.extra["time_zone"] = None  # a company may keep no time zone
        assert svc.fn(ctx, svc.input_model(date="2026-01-01")) == {"count": 0, "summary": ""}
    with books.begin() as conn, pytest.raises(RuntimeError, match="budget warning"):
        command.downgrade(migrate.config(conn), "budgets_0001_budgets")
    assert warnings(books) == [row]


def test_due_work_counts_spends_not_warning_rows(spend_books):
    """One spend over two budgets is one spend, while the list keeps a line for each budget."""
    from erpclaw_core.plugins import REGISTRY

    books = spend_books
    numbers = [budget(books, account=account)["number"] for account in ("6100", "6200")]
    both = act(books, "record_journal", date=DAY, lines=[
        {"account": "6100", "debit": "600.00"}, {"account": "6200", "debit": "600.00"},
        {"account": "1100", "credit": "1200.00"}])
    assert len(budget_rows(both)) == 2
    approve(books, both)

    def due():
        with books.connect() as conn:
            svc = REGISTRY.services["budgets.due_work"]
            return svc.fn(company_ctx(conn), svc.input_model())

    assert sorted(row["budget"] for row in warnings(books)) == sorted(numbers)
    assert due() == {"count": 1, "summary": "1 spend went over its budget."}
    approve(books, act(books, "record_expense", account="6100", amount="10.00", date=DAY))
    assert due() == {"count": 2, "summary": "2 spends went over their budgets."}
    listed = act(books, "list_budget_warnings")
    assert len(listed["data"]["rows"]) == len(listed["text"].splitlines()) == 3


def test_stop_credits_and_competing_cards(spend_books, monkeypatch):
    """3, 4, 5, 7. A stop leaves no business writes; credits and reversals remain available."""
    books = spend_books
    original = approve(books, bill(books, "600.00"))["data"]["number"]
    save(books, "add_item", name="Delivery", price="20.00", unit="each", kind="service")
    order = save(books, "create_purchase_order", supplier="Paper Mill", delivery_date=DAY, lines=[
        {"item": "Delivery", "quantity": "1", "rate": "20.00", "account": "6100"}])["number"]
    ordered = save(books, "record_bill", supplier="Paper Mill", date=DAY, lines=[
        {"item": "Delivery", "quantity": "1", "order": order}])["number"]
    budget(books, "stop")
    before = counts(books)
    stopped = bill(books, "10.00")
    assert stopped["code"] == "budget_stopped"
    assert stopped["text"] == (
        "6100 Supplies would be 630.00 for March 2026, over its budget of 500.00. Nothing was saved.")
    assert counts(books) == before
    credit = save(books, "record_supplier_credit", bill=ordered, date=DAY,
                  lines=[{"item": "Delivery", "quantity": "1"}])
    assert credit["total"] == "20.00"
    save(books, "cancel_bill", bill=original, date=DAY)

    first, second = (bill(books, "300.00", date=day) for day in (DAY, "2026-03-11"))
    assert budget_rows(first) and budget_rows(second)
    results = door.approve_batch(books, [(c["card_id"], c["digest"]) for c in (first, second)],
                                 door.person(books))["results"]
    assert [r["kind"] for r in results] == ["posted", "refusal"]
    assert results[1]["code"] == "budget_stopped"
    from erpclaw_purchases.tables import purchase_bill
    with books.connect() as conn:
        assert set(conn.scalars(select(purchase_bill.c.number).where(
            purchase_bill.c.status != "cancelled"))) == {ordered, results[0]["data"]["number"]}
    assert warnings(books) == []

    # Force the commit to see a larger posting than the matching preview.
    # This exercises the rollback through approval after the ledger write.
    from erpclaw_core.plugins import REGISTRY
    contract = REGISTRY.contracts["record_bill"]
    commit = contract.commit

    def larger_posting(ctx, inp, key):
        lines = [inp.lines[0].model_copy(update={"amount": "250.00"})]
        return commit(ctx, inp.model_copy(update={"lines": lines}), key)

    candidate = bill(books, "150.00", date="2026-03-12")
    monkeypatch.setattr(contract, "commit", larger_posting)
    before_commit = counts(books)
    rejected = door.approve(books, candidate["card_id"], candidate["digest"], door.person(books))
    assert rejected["code"] == "budget_stopped"
    assert counts(books) == before_commit


def test_writers_and_tag_scope(spend_books):
    """8, 9. Draft submission, expenses, journals, bank lines and refiles use the same budget."""
    books = spend_books
    budget(books)
    save(books, "add_dimension_kind", name="Department")
    for tag in ("Sales", "Ops"):
        save(books, "add_dimension_value", kind="Department", name=tag)
    budget(books, tag_kind="Department", tag_value="Sales")
    draft = approve(books, bill(books, "200.00", draft=True))["data"]["number"]
    submit = act(books, "submit_bill", bill=draft)
    assert budget_rows(submit) == ["300.00 for 6100 Supplies in March 2026"]
    approve(books, submit)
    for tag, expected in (("Ops", 1), ("Sales", 2)):
        expense = act(books, "record_expense", account="6100", amount="100.00", date=DAY,
                      dimensions={"Department": tag})
        assert len(budget_rows(expense)) == expected
        approve(books, expense)
    save(books, "import_statement", account="1100", file_name="march.csv",
         content="date,amount,description,reference\n2026-03-10,-20.00,Paper,ref\n")
    bank = act(books, "post_line_entry", statement="march.csv", account="1100", line_no=1,
               entry_kind="expense", to_account="6100")
    assert budget_rows(bank) == ["80.00 for 6100 Supplies in March 2026"]
    approve(books, bank)
    journal = act(books, "record_journal", date=DAY,
                  lines=[{"account": "6100", "debit": "30.00"}, {"account": "1100", "credit": "30.00"}])
    assert budget_rows(journal) == ["50.00 for 6100 Supplies in March 2026"]
    approve(books, journal)
    other = save(books, "record_journal", date=DAY,
                 lines=[{"account": "6200", "debit": "100.00"}, {"account": "1100", "credit": "100.00"}])
    refile = act(books, "recategorize_transaction", voucher=other["number"], line=1, account="6100")
    assert "over budget" in budget_rows(refile)[0]
    assert policy_class(books, refile) == "ask"
    approve(books, refile)
    row, = warnings(books)
    assert row["amount_over"] == "50.00"


def test_provider_own_fees_and_chargebacks(spend_books, monkeypatch):
    """8. The payment, chargeback and dispute fee use their actual posting amounts."""
    books = spend_books
    monkeypatch.setenv("ERPCLAW_TODAY", DAY)
    save(books, "set_up_payments")
    save(books, "add_customer", name="Atlas")
    save(books, "add_item", name="Consultation", price="600.00", unit="each", kind="service")
    invoice = save(books, "create_invoice", customer="Atlas",
                   items=[{"item": "Consultation", "quantity": "1"}])["number"]
    link = plant_link(books, "stripe", invoice, "Atlas", "600.00")
    budget(books, account="6310")
    budget(books, account="6320")
    plant_finding(books, "stripe", "paid", "paid", "600.00", charge="charge",
                  link_id=link, invoice=invoice, fee="490.00", occurred=DAY)
    paid = act(books, "post_provider_results")
    assert len(budget_rows(paid)) == 1
    approve(books, paid)
    plant_finding(books, "stripe", "dispute_lost", "dispute", "600.00", charge="charge",
                  invoice=invoice, fee="15.00", occurred=DAY)
    lost = act(books, "post_provider_results")
    assert len(budget_rows(lost)) == 2
    assert policy_class(books, lost) == "ask"
    approve(books, lost)
    assert sorted(r["amount_over"] for r in warnings(books)) == ["100.00", "5.00"]


def test_with_budgets_off_every_card_as_today(spend_books):
    """11. Switching the app on with no matching budget preserves every played card."""
    books = spend_books
    save(books, "import_statement", account="1100", file_name="march.csv",
         content="date,amount,description,reference\n2026-03-10,-20.00,Paper,ref\n")

    def cards():
        return {
            "bill": bill(books, "200.00"),
            "expense": act(books, "record_expense", account="6100", amount="100.00", date=DAY),
            "journal": act(books, "record_journal", date=DAY, lines=[
                {"account": "6100", "debit": "30.00"}, {"account": "1100", "credit": "30.00"}]),
            "bank": act(books, "post_line_entry", statement="march.csv", account="1100", line_no=1,
                        entry_kind="expense", to_account="6100"),
        }

    def read_tables(card):
        with books.connect() as conn:
            stored = conn.scalar(select(m.approval.c.read_set_json)
                                 .where(m.approval.c.id == card["card_id"]))
        return {table for table, _, _ in json.loads(stored)}

    save(books, "switch_off_plugin", plugin="budgets")
    off = cards()
    save(books, "switch_on_plugin", plugin="budgets")
    on = cards()
    for name, off_card in off.items():
        on_card = on[name]
        assert off_card["kind"] == on_card["kind"] == "card", (name, off_card, on_card)
        for field in ("rows", "books", "warnings", "footer", "policy_class"):
            assert off_card.get(field) == on_card.get(field), (name, field)
        assert read_tables(off_card) == read_tables(on_card), name
    approve(books, on["bill"])


def _press(books):
    """A machine of 3,600.00 over 36 months, in use from January and scheduled, nothing posted."""
    from tests.fixed_assets.scenarios import category_name

    category = category_name(books)
    source = save(books, "record_journal", date="2026-01-15", lines=[
        {"account": "1430", "debit": "3600.00"}, {"account": "1100", "credit": "3600.00"}])
    asset = save(books, "add_asset", category=category, source_document=source["number"],
                 name="Press", in_use_date="2026-01-15")["number"]
    save(books, "make_depreciation_schedule", asset=asset)
    return asset


def test_payroll_and_depreciation_keep_posting_with_stop_budgets(base_books):
    """8. A pay run and every dated entry of a depreciation card are warn-only."""
    from tests.payroll_import.scenarios import set_payroll_map

    set_payroll_map(None, base_books)  # switches the app on and approves the first map
    budget(base_books, "stop", "6110", months=["1000.00"] * 12)
    fields = {"provider": "Acme Payroll", "run_id": "R-1", "pay_date": "2026-03-15",
              "period_start": "2026-03-01", "period_end": "2026-03-15",
              "lines": [{"code": "GROSS", "debit": "5000.00"}, {"code": "NET", "credit": "5000.00"}]}
    pay_run = act(base_books, "import_pay_run", **fields)
    assert budget_rows(pay_run) == ["-4,000.00 for 6110 Salaries and Wages in March 2026 · 4,000.00 over budget"]
    approved = approve(base_books, pay_run)
    row, = warnings(base_books)
    assert (row["document"], row["amount_over"]) == (approved["data"]["number"], "4000.00")

    asset = _press(base_books)
    number = budget(base_books, "stop", "6500", months=["50.00"] * 2 + ["0"] * 10)["number"]
    depreciation = act(base_books, "post_depreciation", asset=asset, through="2026-02-28")
    assert len(budget_rows(depreciation)) == 2
    assert all("50.00 over budget" in row for row in budget_rows(depreciation))
    assert policy_class(base_books, depreciation) == "ask"
    assert approve(base_books, depreciation)["data"]["total"] == "200.00"
    assert [r["amount_over"] for r in warnings(base_books) if r["budget"] == number] == ["50.00", "50.00"]


def test_a_disposal_warns_on_its_depreciation_and_its_loss(base_books):
    """A scrap posts two whole months, ten days of March and the loss; stop budgets on both only warn."""
    asset = _press(base_books)
    save(base_books, "add_account", number="6700", parent="6000", name="Loss on disposal")
    depreciation = budget(base_books, "stop", "6500", months=["50.00"] * 2 + ["10.00"] + ["0"] * 9)["number"]
    loss = budget(base_books, "stop", "6700", months=["0", "0", "1000.00"] + ["0"] * 9)["number"]
    card = act(base_books, "dispose_asset", asset=asset, disposal_date="2026-03-10", kind="scrap",
               gain_loss_account="6700")
    rows = budget_rows(card)
    assert len(rows) == 4 and all("over budget" in row for row in rows), rows
    with base_books.connect() as conn:
        reads = conn.scalar(select(m.approval.c.read_set_json).where(m.approval.c.id == card["card_id"]))
    assert {"budget", "budget_month"} <= {table for table, _, _ in json.loads(reads)}
    approve(base_books, card)
    assert sorted((r["budget"], r["amount_over"]) for r in warnings(base_books)) == sorted([
        (depreciation, "50.00"), (depreciation, "50.00"), (depreciation, "22.26"), (loss, "2367.74")])
    from erpclaw_core.plugins import REGISTRY
    with base_books.connect() as conn:
        svc = REGISTRY.services["budgets.due_work"]
        assert svc.fn(company_ctx(conn), svc.input_model()) == {"count": 1, "summary": "1 spend went over its budget."}


def test_with_reports_off_a_covered_spend_is_refused(spend_books):
    """What was spent cannot be read, so a covered spend waits, even under a warn budget."""
    books = spend_books
    budget(books)
    save(books, "switch_off_plugin", plugin="reports")
    before = counts(books)
    covered = bill(books, "10.00")
    assert (covered["kind"], covered.get("plugin")) == ("switch_on", "reports"), covered
    assert counts(books) == before
    uncovered = act(books, "record_expense", account="6200", amount="10.00", date=DAY)
    assert budget_rows(uncovered) == []
    approve(books, uncovered)


def _plant_foreign_link(books, invoice, customer, amount):
    """A paid pay link in GBP for the invoice, as the foreign payment tests plant one."""
    from erpclaw_core.common import new_id, now
    from erpclaw_payments import tables as payment_tables

    with books.begin() as conn:
        ctx = company_ctx(conn)
        party = conn.execute(select(m.party.c.id).where(
            m.party.c.company_id == ctx.company_id, m.party.c.kind == "customer",
            m.party.c.name == customer)).scalar_one()
        link_id = new_id()
        conn.execute(payment_tables.link.insert().values(
            id=link_id, company_id=ctx.company_id, provider="stripe", invoice_number=invoice,
            customer_id=party, currency="GBP", amount=amount, idempotency_key=new_id(),
            provider_link_id=f"plink_{link_id[:8]}", url=f"https://pay.example/{link_id[:8]}",
            state="paid", off_confirmed=None, created_at=now(), changed_at=now()))
        return link_id


def _foreign_fee_card(books, monkeypatch, *, action, month_amount, rate):
    """The provider card of a GBP payment of 1,000.00 with a fee of 30.00 GBP, and the counts before it."""
    monkeypatch.setenv("ERPCLAW_TODAY", DAY)
    save(books, "set_up_payments")
    save(books, "set_exchange_rate", currency="GBP", rate=rate, date=DAY)
    save(books, "add_customer", name="Thames")
    save(books, "add_item", name="Widget", price="1000.00", unit="each", kind="service")
    invoice = save(books, "create_invoice", customer="Thames", currency="GBP",
                   items=[{"item": "Widget", "quantity": "1", "rate": "1000.00"}])["number"]
    link = _plant_foreign_link(books, invoice, "Thames", "1000.00")
    budget(books, action, "6310", months=["0", "0", month_amount] + ["0"] * 9)
    plant_finding(books, "stripe", "paid", "paid", "1000.00", charge="charge",
                  link_id=link, invoice=invoice, fee="30.00", occurred=DAY, currency="GBP")
    before = counts(books)
    return act(books, "post_provider_results"), before


def test_foreign_provider_fee_row_uses_the_books_amount(spend_books, monkeypatch):
    """A fee of 30.00 GBP at 1.25 is 37.50 in books money, so 2.50 of a 40.00 budget is left."""
    card, _ = _foreign_fee_card(spend_books, monkeypatch, action="warn", month_amount="40.00", rate="1.25")
    assert budget_rows(card) == ["2.50 for 6310 Provider Fees in March 2026"]
    approve(spend_books, card)
    assert warnings(spend_books) == []


def test_foreign_provider_fee_stop_refuses_at_preview_on_books_amount(spend_books, monkeypatch):
    """A fee of 30.00 GBP at 1.25 is 37.50 in books money, over a stop budget of 30.00."""
    card, before = _foreign_fee_card(spend_books, monkeypatch, action="stop", month_amount="30.00", rate="1.25")
    assert (card["kind"], card["code"]) == ("refusal", "budget_stopped"), card
    assert card["text"] == ("6310 Provider Fees would be 37.50 for March 2026, "
                            "over its budget of 30.00. Nothing was saved.")
    assert counts(spend_books) == before
    assert warnings(spend_books) == []


def test_foreign_provider_fee_below_books_budget_is_not_refused(spend_books, monkeypatch):
    """A fee of 30.00 GBP at 0.80 is 24.00 in books money, inside a stop budget of 28.00."""
    card, _ = _foreign_fee_card(spend_books, monkeypatch, action="stop", month_amount="28.00", rate="0.80")
    assert budget_rows(card) == ["4.00 for 6310 Provider Fees in March 2026"]
    approve(spend_books, card)
    assert warnings(spend_books) == []


def test_journal_and_bank_stop_refuse_at_preview(spend_books):
    """A stop budget refuses the journal card and the bank expense card before anything posts."""
    books = spend_books
    budget(books, "stop")
    save(books, "import_statement", account="1100", file_name="march.csv",
         content="date,amount,description,reference\n2026-03-10,-600.00,Paper,ref\n")
    before = counts(books)
    journal = act(books, "record_journal", date=DAY, lines=[
        {"account": "6100", "debit": "600.00"}, {"account": "1100", "credit": "600.00"}])
    assert (journal["kind"], journal["code"]) == ("refusal", "budget_stopped"), journal
    bank = act(books, "post_line_entry", statement="march.csv", account="1100", line_no=1,
               entry_kind="expense", to_account="6100")
    assert (bank["kind"], bank["code"]) == ("refusal", "budget_stopped"), bank
    assert bank["text"] == ("6100 Supplies would be 600.00 for March 2026, "
                            "over its budget of 500.00. Nothing was saved.")
    assert counts(books) == before


def test_foreign_bill_row_uses_books_amount(spend_books):
    """A bill of 100.00 EUR at 1.20 is 120.00 in books money, so 380.00 of the March budget is left."""
    books = spend_books
    budget(books)
    card = act(books, "record_bill", supplier="Paper Mill", date=DAY, currency="EUR", rate="1.20",
               lines=[{"account": "6100", "amount": "100.00"}])
    assert budget_rows(card) == ["380.00 for 6100 Supplies in March 2026"]
    approve(books, card)
    assert warnings(books) == []


def test_merged_account_budget_covers_spend_on_the_target(spend_books):
    """A budget on a merged-away account follows spending onto the account it merged into."""
    books = spend_books
    budget(books)
    save(books, "record_expense", account="6100", amount="30.00", date=DAY)
    save(books, "add_account", number="6190", parent="6000", name="Office")
    save(books, "merge_accounts", source="6100", target="6190")
    card = act(books, "record_expense", account="6190", amount="200.00", date=DAY)
    assert budget_rows(card) == ["270.00 for 6190 Office in March 2026"]
    approve(books, card)
    assert warnings(books) == []
