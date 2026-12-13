"""The card's scope, its approval amount, and what it declares.

Through the door on made-up books: the invoice field posts one invoice's
results only, and approving a card twice posts once. A payout with transfers
off stays on the card with its reason, and results of a provider that was
never set up name the set-up. The approval amount is the total the card
posts, and the module declares its tool place, the services it uses, its
voucher types with their protected posting words, and its approval amount.
"""
from __future__ import annotations

from decimal import Decimal


from sqlalchemy import func, select

from erpclaw_core import door
from erpclaw_core import models as m
from erpclaw_core.common import company_ctx
from erpclaw_core.plugins import REGISTRY

from erpclaw_payments import results as _results

from results_support import (ARRIVED, add_customer, add_item, figures, finding_row, make_invoice,
                             plant_finding, plant_link, post_results, set_up_provider,
                             stage)  # noqa: F401


def test_invoice_posts_only_that_invoice(stage, monkeypatch):
    engine, owner = stage
    add_customer(engine, owner, "Wayne Enterprises", monkeypatch)
    add_customer(engine, owner, "Hooli", monkeypatch)
    add_item(engine, owner, "Widget", "45.00", monkeypatch)
    first = make_invoice(engine, owner, "Wayne Enterprises", "90.00", monkeypatch)
    second = make_invoice(engine, owner, "Hooli", "135.00", monkeypatch)
    set_up_provider(engine, "stripe")
    link_one = plant_link(engine, "stripe", first, "Wayne Enterprises", "90.00")
    link_two = plant_link(engine, "stripe", second, "Hooli", "135.00")
    finding_one = plant_finding(engine, "stripe", "paid", "cs_121a", "90.00", charge="ch_121a",
                                link_id=link_one, invoice=first, fee="2.91")
    finding_two = plant_finding(engine, "stripe", "paid", "cs_121b", "135.00", charge="ch_121b",
                                link_id=link_two, invoice=second, fee="4.22")
    card, posted = post_results(engine, owner, {"invoice": second})
    assert figures(card)["Payment"] == ["135.00"]
    assert posted["data"] == {"posted": 1, "pending": []}
    assert finding_row(engine, finding_two)["state"] == "posted"
    assert finding_row(engine, finding_one)["state"] == "staged"
    _, rest = post_results(engine, owner)
    assert rest["data"] == {"posted": 1, "pending": []}
    assert finding_row(engine, finding_one)["state"] == "posted"


def test_approving_twice_posts_once(stage, monkeypatch):
    engine, owner = stage
    add_customer(engine, owner, "Hooli", monkeypatch)
    add_item(engine, owner, "Widget", "45.00", monkeypatch)
    number = make_invoice(engine, owner, "Hooli", "135.00", monkeypatch)
    set_up_provider(engine, "stripe")
    link_id = plant_link(engine, "stripe", number, "Hooli", "135.00")
    plant_finding(engine, "stripe", "paid", "cs_2x", "135.00", charge="ch_2x",
                  link_id=link_id, invoice=number, fee="4.22")

    def _postings():
        with engine.connect() as conn:
            return conn.execute(select(func.count()).select_from(m.posting)).scalar_one()

    card = door.act(engine, _results.NAME, {}, owner)
    assert card["kind"] == "card", card
    first = door.approve(engine, card["card_id"], card["digest"], owner)
    assert first["kind"] == "posted", first
    count = _postings()
    second = door.approve(engine, card["card_id"], card["digest"], owner)
    assert second["kind"] == "posted", second
    assert second["data"] == first["data"]
    assert _postings() == count


def test_payout_with_transfers_off_stays_on_the_card(stage, monkeypatch):
    engine, owner = stage
    add_customer(engine, owner, "Hooli", monkeypatch)
    add_item(engine, owner, "Widget", "45.00", monkeypatch)
    number = make_invoice(engine, owner, "Hooli", "135.00", monkeypatch)
    set_up_provider(engine, "stripe")
    link_id = plant_link(engine, "stripe", number, "Hooli", "135.00")
    plant_finding(engine, "stripe", "paid", "cs_off", "135.00", charge="ch_off",
                  link_id=link_id, invoice=number, fee="4.22")
    payout_id = plant_finding(engine, "stripe", "payout", "po_off", "130.78", arrival=ARRIVED)
    monkeypatch.delitem(REGISTRY.services, "transfer.preview_transfer")
    monkeypatch.delitem(REGISTRY.services, "transfer.make_transfer")
    card, posted = post_results(engine, owner)
    assert posted["data"] == {"posted": 1, "pending": []}
    payouts = [row for row in card["rows"] if row["label"] == "Payout"]
    assert len(payouts) == 1, card["rows"]
    assert payouts[0]["amounts"] == []
    assert "switch on transfers" in payouts[0]["value"]
    assert finding_row(engine, payout_id)["state"] == "staged"


def test_unset_provider_names_the_set_up(stage, monkeypatch):
    engine, owner = stage
    add_customer(engine, owner, "Hooli", monkeypatch)
    add_item(engine, owner, "Widget", "45.00", monkeypatch)
    number = make_invoice(engine, owner, "Hooli", "135.00", monkeypatch)
    link_id = plant_link(engine, "stripe", number, "Hooli", "135.00")
    finding_id = plant_finding(engine, "stripe", "paid", "cs_noset", "135.00", charge="ch_noset",
                               link_id=link_id, invoice=number, fee="4.22")
    refused = door.act(engine, _results.NAME, {}, owner)
    assert refused["kind"] == "refusal", refused
    assert refused["code"] == "payments_not_set_up", refused
    assert "Run set_up_payments" in refused["text"], refused
    assert finding_row(engine, finding_id)["state"] == "staged"


def test_unset_provider_besides_posting_results(stage, monkeypatch):
    engine, owner = stage
    add_customer(engine, owner, "Hooli", monkeypatch)
    add_item(engine, owner, "Widget", "45.00", monkeypatch)
    first = make_invoice(engine, owner, "Hooli", "135.00", monkeypatch)
    second = make_invoice(engine, owner, "Hooli", "90.00", monkeypatch)
    set_up_provider(engine, "paypal")
    stripe_link = plant_link(engine, "stripe", first, "Hooli", "135.00")
    paypal_link = plant_link(engine, "paypal", second, "Hooli", "90.00")
    plant_finding(engine, "stripe", "paid", "cs_mix", "135.00", charge="ch_mix",
                  link_id=stripe_link, invoice=first, fee="4.22")
    plant_finding(engine, "paypal", "paid", "cs_paypal", "90.00", charge="ch_paypal",
                  link_id=paypal_link, invoice=second, fee="2.91")
    card, posted = post_results(engine, owner)
    assert posted["data"] == {"posted": 1, "pending": []}
    assert figures(card)["Payment"] == ["90.00"]
    assert any("Run set_up_payments" in row["value"] for row in card["rows"]), card["rows"]


def test_approval_amount_is_the_total_posted(stage, monkeypatch):
    engine, owner = stage
    add_customer(engine, owner, "Hooli", monkeypatch)
    add_item(engine, owner, "Widget", "45.00", monkeypatch)
    number = make_invoice(engine, owner, "Hooli", "135.00", monkeypatch)
    set_up_provider(engine, "stripe")
    link_id = plant_link(engine, "stripe", number, "Hooli", "135.00")
    plant_finding(engine, "stripe", "paid", "cs_amt", "135.00", charge="ch_amt",
                  link_id=link_id, invoice=number, fee="4.22")
    plant_finding(engine, "stripe", "payout", "po_amt", "130.78", arrival=ARRIVED)
    with engine.connect() as conn:
        ctx = company_ctx(conn)
        plan = _results._plan(ctx, _results.PostProviderResults())
    assert plan.total == Decimal("265.78")


def test_declarations():
    declared = _results.DECLARES
    assert declared["uses"] == ["sales.preview_customer_payment", "sales.make_customer_payment",
                                "sales.preview_customer_refund", "sales.make_customer_refund", "sales.invoice_state",
                                "transfer.preview_transfer?", "transfer.make_transfer?", "currency.lookup_rate?"]
    assert declared["voucher_types"] == ["provider_fee", "provider_chargeback"]
    assert declared["approval_amounts"] == ["post_provider_results"]
    place = declared["tool_areas"]["post_provider_results"]
    assert (place.area, place.place) == ("payments", 40)
    fee, chargeback = declared["posting_types"]["provider_fee"], declared["posting_types"]["provider_chargeback"]
    assert (fee.moves, fee.label, fee.undo, fee.source, fee.undo_action) == (
        "protected", "a provider fee", "record a journal entry that reverses it", "that payment result", None)
    assert (chargeback.moves, chargeback.label, chargeback.undo, chargeback.source, chargeback.undo_action) == (
        "protected", "a chargeback", "record a journal entry that reverses it", "that payment result", None)
    manifest = REGISTRY.plugins["payments"].manifest
    assert manifest.contracts["post_provider_results"] == "write"
    assert "post_provider_results" in manifest.approval_amounts


def test_contract_shape():
    contract = _results.CONTRACT
    assert contract.moves_money is True
    assert contract.amounts == ("total",)
    assert contract.no_date_reason == {"en": "Each posting uses the date the provider reported."}
    assert contract.input_model().takes_no_date(None) is True
    schema = contract.tool_schema()["function"]["parameters"]
    assert sorted(schema["properties"]) == ["bank_account", "invoice"]
    assert schema.get("required", []) == []
