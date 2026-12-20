"""Pipeline figures and the estimate handover."""

import json
from decimal import Decimal

import pytest
from sqlalchemy import select

from erpclaw_core import approval_scope, models
from erpclaw_core.common import Refusal, company_ctx, new_id
from erpclaw_core.contracts import Input, Preview, Result, Shown, WriteContract
from erpclaw_core.plugins import REGISTRY, call_service
from erpclaw_sales.tables import invoice, invoice_line
from erpclaw_sales_quotes.tables import estimate

from test_lead_conversion import Books, TODAY, books, books_off

WIRE = {"item": "Copper Wire", "quantity": "3"}
VALID_TILL = "2026-12-17"


def _opportunity(books, title, amount="0.00", **links):
    return books.save("add_opportunity", title=title, expected_amount=amount, **links)["number"]


def test_pipeline_total_counts_open_stages_only(books):
    """Opportunities 1. Qualification counts in the pipeline and a win leaves it."""
    refused = books.refuse("add_opportunity", "invalid_field", title="Renewal",
                           expected_amount="1,5", customer="Hooli")
    assert refused["field"] == "expected_amount"
    renewal = _opportunity(books, "Renewal", "1000.00", customer="Hooli")
    refused = books.refuse("change_opportunity_stage", "invalid_field", opportunity=renewal,
                           stage="qualified", expected_amount="1,5")
    assert refused["field"] == "expected_amount"
    assert books.read("get_opportunity", opportunity=renewal)["expected_amount"] == "1000.00"
    books.save("change_opportunity_stage", opportunity=renewal, stage="qualified", expected_amount="1000.00")
    _opportunity(books, "Extra sites", "250.50", customer="Hooli")
    assert books.read("list_opportunities", customer="Hooli")["open_total"] == "1250.50"
    books.refuse("change_opportunity_stage", "crm_bad_stage",
                 "Stage must be new, qualified, proposal, negotiation, won or lost.",
                 opportunity=renewal, stage="sold")
    books.save("change_opportunity_stage", opportunity=renewal, stage="won")
    assert books.read("list_opportunities", customer="Hooli")["open_total"] == "250.50"
    books.refuse("change_opportunity_stage", "crm_opportunity_closed",
                 f"Opportunity {renewal} is won; it is closed.", opportunity=renewal, stage="lost")
    books.refuse("record_activity", "crm_opportunity_closed", subject="Discuss", kind="meeting",
                 opportunity=renewal)
    books.refuse("add_opportunity", "crm_no_party", title="Unlinked", expected_amount="1.00")
    books.refuse("add_opportunity", "crm_bad_expected", title="Negative", expected_amount="-0.001",
                 customer="Hooli")


def test_an_expected_amount_finer_than_the_currency_is_refused(books):
    """An amount with more places than the books currency keeps is refused, never rounded."""
    words = "The expected amount must be a plain amount in USD: more than 2 decimal places for USD."
    for amount in ("1.005", "0.001"):
        refused = books.refuse("add_opportunity", "bad_amount", words, title="Renewal",
                               expected_amount=amount, customer="Hooli")
        assert refused["field"] == "expected_amount"
    assert books.read("list_opportunities")["rows"] == []
    renewal = _opportunity(books, "Renewal", "10.500", customer="Hooli")
    refused = books.refuse("change_opportunity_stage", "bad_amount", words, opportunity=renewal,
                           stage="qualified", expected_amount="2.675")
    assert refused["field"] == "expected_amount"
    kept = books.read("get_opportunity", opportunity=renewal)
    assert (kept["stage"], kept["expected_amount"]) == ("new", "10.50")


def test_the_pipeline_head_covers_every_match(books):
    """Opportunities 2. The books show 50 rows and total all 51 matching open records."""
    for n in range(51):
        _opportunity(books, f"Site {n}", "1.00", customer="Hooli")
    won = _opportunity(books, "Signed", "1000.00", customer="Hooli")
    books.save("change_opportunity_stage", opportunity=won, stage="won")
    result = books.read("list_opportunities", customer="Hooli")
    assert len(result["rows"]) == 50
    assert result["rows"][0]["number"] == won
    assert result["open_total"] == "51.00"


def test_estimate_from_an_opportunity_equals_the_tool(books):
    """Opportunities 3 and 5. Convert the lead and compare both routes to the same estimate figures."""
    posting_count = books.count(models.posting)
    lead = books.save("add_lead", name="Bright Dental")["number"]
    opportunity = _opportunity(books, "Fit out the new office", lead=lead)
    books.refuse("make_estimate_for_opportunity", "crm_no_customer",
                 f"Opportunity {opportunity} has no customer yet. Convert its lead first.",
                 opportunity=opportunity, items=[WIRE])
    assert books.count(estimate) == 0
    books.save("convert_lead", lead=lead)
    books.refuse("make_estimate_for_opportunity", "valid_both", "Give either valid_days or valid_till, not both.",
                 opportunity=opportunity, items=[WIRE], valid_days=30, valid_till=VALID_TILL)
    for action, party in (("make_estimate_for_opportunity", {"opportunity": opportunity}),
                          ("create_estimate", {"customer": "Bright Dental"})):
        for field in ("quantity", "rate"):
            refused = books.refuse(action, "invalid_field", **party, items=[{**WIRE, field: "1,5"}])
            assert refused["field"] == f"items.0.{field}"
        refused = books.refuse(action, "bad_amount", **party, items=[WIRE, {**WIRE, "quantity": "0.0001"}])
        assert refused["field"] == "items.1.quantity"
    assert books.count(estimate) == 0
    card = books.card("make_estimate_for_opportunity", opportunity=opportunity[-5:], items=[WIRE])
    rows = [(row["label"], row["value"]) for row in card["rows"]]
    assert ("Item", "3 x Copper Wire @ 28.00 = 84.00") in rows
    assert ("Total", "84.00 USD") in rows
    assert ("Valid till", "17 Dec 2026") in rows
    assert card["books"] == [{"text": "Nothing is posted.", "amount": None}]
    result = books.approve(card)
    assert result["kind"] == "posted", result
    first = result["data"]
    assert (first["number"], first["total"], first["valid_till"]) == ("EST-2026-00001", "84.00", VALID_TILL)
    second = books.save("create_estimate", customer="Bright Dental", items=[WIRE])
    assert second == {"number": "EST-2026-00002", "total": "84.00"}
    first_read = books.read("get_estimate", estimate=first["number"])
    second_read = books.read("get_estimate", estimate=second["number"])
    for quote in (first_read, second_read):
        assert (quote["customer"], quote["status"], quote["posting_date"], quote["valid_till"], quote["total"]) == (
            "Bright Dental", "open", TODAY.isoformat(), VALID_TILL, "84.00")
        line, = quote["lines"]
        assert (line["item"], line["quantity"], line["rate"], line["amount"]) == ("Copper Wire", "3", "28.00", "84.00")
    assert {row["number"]: row["total"] for row in books.read("list_estimates", status="open")["rows"]} == {
        first["number"]: "84.00", second["number"]: "84.00"}
    linked = books.read("get_opportunity", opportunity=opportunity)
    assert (linked["latest_estimate_id"], linked["latest_estimate_number"]) == (first["id"], first["number"])

    mixed = [WIRE, {"item": "Copper Wire", "quantity": "2.00000", "rate": "12.34500"}]
    third = books.save("make_estimate_for_opportunity", opportunity=opportunity, items=mixed, valid_days=10)
    fourth = books.save("create_estimate", customer="Bright Dental", items=mixed, valid_days=10)
    assert third["total"] == fourth["total"] == "108.69"
    assert third["valid_till"] == "2026-11-27"
    linked = books.read("get_opportunity", opportunity=opportunity)
    assert (linked["latest_estimate_number"], linked["stage"]) == ("EST-2026-00003", "new")
    assert books.approve(card)["data"] == first
    assert books.read("get_opportunity", opportunity=opportunity)["latest_estimate_id"] == third["id"]

    quote = books.read("get_estimate", estimate=third["number"])
    draft_card = books.card("convert_estimate", estimate=quote["number"], submit=False)
    amounts = [line["amount"] for line in quote["lines"]]
    total_row, = (row for row in draft_card["rows"] if row["label"] == "Total")
    assert total_row["value"] == f"{Decimal(quote['total']):,f} USD"
    assert total_row["amounts"] == [quote["total"]]
    assert [row["amounts"][-1] for row in draft_card["rows"] if row["label"] == "Item"] == amounts
    with books.engine.connect() as conn:
        approval = conn.scalar(select(models.approval.c.card_json).where(
            models.approval.c.id == draft_card["card_id"]))
    assert json.loads(approval)["needs"]["amount"] == quote["total"]
    draft = books.approve(draft_card)
    assert draft["kind"] == "posted" and draft["ledger"] == [], draft
    assert draft["data"]["total"] == quote["total"]
    with books.engine.connect() as conn:
        stored = conn.execute(select(invoice.c.status, invoice.c.total, invoice_line.c.amount)
                              .join(invoice_line, invoice_line.c.invoice_id == invoice.c.id)
                              .where(invoice.c.number == draft["data"]["number"])
                              .order_by(invoice_line.c.line_no)).all()
    assert stored == [("draft", Decimal(quote["total"]), Decimal(amount)) for amount in amounts]
    assert books.count(models.posting) == posting_count


def test_the_service_answers_once_per_key(books_off, monkeypatch):
    """Opportunities 4. Check the service boundary and replay a write within an approved caller."""
    books = books_off
    preview = "sales_quotes.preview_make_estimate"
    write = "sales_quotes.make_estimate"
    assert {preview, write} <= REGISTRY.services.keys(), "estimate creation services are missing"
    books.switch_on_crm()
    books.save("add_customer", name="Hooli")
    books.save("add_item", name="Copper Wire", price="28.00", kind="service")
    other_key = new_id()
    with books.engine.connect() as conn:
        ctx = company_ctx(conn)
        customer_id = conn.scalar(select(models.party.c.id).where(models.party.c.name == "Hooli"))
        item_id = conn.scalar(select(models.item.c.id).where(models.item.c.name == "Copper Wire"))
        fields = {"customer_id": customer_id, "items": [{"item_id": item_id, "quantity": "2"}]}
        data = call_service(ctx, "crm", preview, fields)
        assert (data["customer"], data["total"], data["valid_till"]) == ("Hooli", "56.00", VALID_TILL)
        assert data["lines"] == [{"item_id": item_id, "item": "Copper Wire", "quantity": "2", "rate": "28.00",
                                  "amount": "56.00"}]
        with pytest.raises(Refusal) as exc:
            call_service(ctx, "crm", preview, {**fields, "items": [{"item_id": "missing", "quantity": "2"}]})
        assert exc.value.code == "item_unknown"
        with pytest.raises(Refusal) as exc:
            call_service(ctx, "crm", preview, {**fields, "items": [*fields["items"], {
                "item_id": item_id, "quantity": "0.0001"}]})
        assert exc.value.code == "bad_amount"
        with pytest.raises(Refusal) as exc:
            call_service(ctx, "crm", write, {**fields, "operation_key": other_key})
        assert exc.value.code == "service_outside_commit"
    assert books.count(estimate) == 0

    def show(ctx, inp):
        card = Shown(ctx.currency)
        card.title("Save an estimate through an app")
        return Preview(card.card(), "estimate")

    def save(ctx, inp, key):
        missing_item = {**fields, "operation_key": key, "items": [{"item_id": "missing", "quantity": "2"}]}
        with pytest.raises(Refusal) as exc:
            call_service(ctx, "crm", write, missing_item)
        assert exc.value.code == "item_unknown"
        first = call_service(ctx, "crm", write, {**fields, "operation_key": key})
        repeated = call_service(ctx, "crm", write, missing_item)
        assert first == repeated
        with pytest.raises(Refusal) as exc:
            call_service(ctx, "crm", write, {**fields, "operation_key": other_key})
        assert exc.value.code == "not_approved"
        return Result(f"Saved {first['number']}.", first)

    probe = WriteContract("probe_estimate_write", "crm", "write", "Save an estimate.", Input,
                          preview=show, commit=save, find_by_operation_key=lambda ctx, key: None,
                          read_set=lambda ctx, inp: [("company", ctx.company_id)], moves_money=False)
    probe.commit = approval_scope._wrap_contract(probe.commit, "crm", probe.name, "commit")
    monkeypatch.setitem(REGISTRY.contracts, probe.name, probe)
    monkeypatch.setitem(REGISTRY.contract_plugin, probe.name, "crm")
    card = books.card(probe.name)
    result = books.approve(card)
    assert result["kind"] == "posted", result
    saved = result["data"]
    listed, = books.read("list_estimates", status="open")["rows"]
    assert (listed["number"], listed["total"]) == (saved["number"], "56.00")
    books.refuse("change_estimate", "bad_amount", estimate=saved["number"],
                 items=[WIRE, {**WIRE, "quantity": "0.0001"}])
    books.save("change_estimate", estimate=saved["number"], valid_days=10, items=[WIRE])
    assert books.approve(card)["data"] == saved
    assert books.count(estimate) == 1


def test_with_sales_quotes_off_only_the_estimate_card_refuses(base_books, monkeypatch):
    """Opportunities 6. CRM works with Sales quotes off."""
    monkeypatch.setenv("ERPCLAW_TODAY", TODAY.isoformat())
    books = Books(base_books)
    enabled = {app["name"] for app in books.read("list_plugins")["rows"] if app["status"] == "on"}
    for app in ("warehouse", "payments", "pos", "shop_link", "sales_documents", "sales", "sales_quotes"):
        if app in enabled:
            books.save("switch_off_plugin", plugin=app)
    lead = books.save("add_lead", name="Kite Clinic")["number"]
    opp = _opportunity(books, "Fitting", lead=lead, customer="Hooli")
    answer = books.act("make_estimate_for_opportunity", opportunity=opp, items=[WIRE])
    assert (answer["kind"], answer["next_action"], answer["next_fields"]) == (
        "switch_on", "switch_on_plugin", {"plugin": "sales_quotes"})
    with books.engine.connect() as conn:
        with pytest.raises(Refusal) as exc:
            call_service(company_ctx(conn), "crm", "sales_quotes.preview_make_estimate", {})
    assert exc.value.code == "plugin_not_enabled"
    assert books.count(estimate) == 0


def test_a_renamed_customer_shows_its_current_name(books):
    """Opportunities 7. The linked party is read live after a rename."""
    opp = _opportunity(books, "Fitting", customer="Hooli")
    before = books.read("get_opportunity", opportunity=opp)
    books.save("change_customer", customer="Hooli", name="Maple Studio")
    after = books.read("get_opportunity", opportunity=opp)
    assert (after["customer_id"], after["customer"]) == (before["customer_id"], "Maple Studio")
