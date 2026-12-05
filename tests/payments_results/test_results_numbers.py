"""The fee and chargeback postings answer their payment's number.

On made-up books: a posted fee answers its payment's number, and a
chargeback answers its payment's number too; a finding whose payment never
posted answers the provider's own reference instead. A provider reference
finds its posting; an unknown pair or number stays silent.
"""
from __future__ import annotations

from erpclaw_core.common import company_ctx

from erpclaw_payments import numbers as _numbers

from results_support import (add_customer, add_item, finding_row, make_invoice, plant_finding,
                             plant_link, post_results, set_up_provider, stage)  # noqa: F401


def _ask(engine, **fields):
    with engine.connect() as conn:
        ctx = company_ctx(conn)
        return _numbers.voucher_numbers_fn(ctx, _numbers.VoucherNumbersIn(**fields))


def _ready(engine, owner, monkeypatch):
    add_customer(engine, owner, "Hooli", monkeypatch)
    add_item(engine, owner, "Widget", "45.00", monkeypatch)
    number = make_invoice(engine, owner, "Hooli", "135.00", monkeypatch)
    set_up_provider(engine, "stripe")
    link_id = plant_link(engine, "stripe", number, "Hooli", "135.00")
    return number, link_id


def test_fee_answers_the_payment_number(stage, monkeypatch):
    engine, owner = stage
    number, link_id = _ready(engine, owner, monkeypatch)
    finding_id = plant_finding(engine, "stripe", "paid", "cs_num", "135.00", charge="ch_num",
                               link_id=link_id, invoice=number, fee="4.22")
    post_results(engine, owner)
    pay = finding_row(engine, finding_id)["posted_ref"]
    assert pay.startswith("PAY-"), pay
    out = _ask(engine, pairs=[{"voucher_type": "provider_fee", "voucher_id": finding_id}])
    assert out["numbers"] == [{"voucher_type": "provider_fee", "voucher_id": finding_id,
                               "number": pay}]
    assert out["posting"] is None


def test_chargeback_answers_the_payment_number(stage, monkeypatch):
    engine, owner = stage
    number, link_id = _ready(engine, owner, monkeypatch)
    paid_id = plant_finding(engine, "stripe", "paid", "cs_lost", "120.00", charge="ch_lost",
                            link_id=link_id, invoice=number, fee="3.80")
    lost_id = plant_finding(engine, "stripe", "dispute_lost", "dp_lost", "120.00",
                            charge="ch_lost", invoice=number, fee="15.00")
    _, posted = post_results(engine, owner)
    assert posted["data"] == {"posted": 2, "pending": []}
    pay = finding_row(engine, paid_id)["posted_ref"]
    assert pay.startswith("PAY-"), pay
    out = _ask(engine, pairs=[{"voucher_type": "provider_chargeback", "voucher_id": lost_id},
                              {"voucher_type": "provider_fee", "voucher_id": lost_id},
                              {"voucher_type": "sales_payment", "voucher_id": lost_id},
                              {"voucher_type": "provider_fee", "voucher_id": "no-such-row"}])
    assert out["numbers"] == [
        {"voucher_type": "provider_chargeback", "voucher_id": lost_id, "number": pay},
        {"voucher_type": "provider_fee", "voucher_id": lost_id, "number": pay}]
    assert out["posting"] is None


def test_unposted_answers_the_provider_reference(stage, monkeypatch):
    engine, owner = stage
    number, link_id = _ready(engine, owner, monkeypatch)
    finding_id = plant_finding(engine, "stripe", "paid", "cs_ref", "135.00", charge="ch_ref",
                               link_id=link_id, invoice=number, fee="4.22")
    lost_id = plant_finding(engine, "stripe", "dispute_lost", "dp_nopay", "120.00",
                            charge="ch_nopay", invoice=number, fee="15.00")
    out = _ask(engine, pairs=[{"voucher_type": "provider_fee", "voucher_id": finding_id},
                              {"voucher_type": "provider_chargeback", "voucher_id": lost_id}])
    assert out["numbers"] == [
        {"voucher_type": "provider_fee", "voucher_id": finding_id, "number": "ch_ref"},
        {"voucher_type": "provider_chargeback", "voucher_id": lost_id, "number": "ch_nopay"}]


def test_provider_reference_finds_its_posting(stage, monkeypatch):
    engine, owner = stage
    number, link_id = _ready(engine, owner, monkeypatch)
    finding_id = plant_finding(engine, "stripe", "paid", "cs_rev", "135.00", charge="ch_rev",
                               link_id=link_id, invoice=number, fee="4.22")
    lost_id = plant_finding(engine, "stripe", "dispute_lost", "dp_rev", "120.00",
                            charge="ch_rev", invoice=number, fee="15.00")
    post_results(engine, owner)
    assert _ask(engine, number="cs_rev")["posting"] == {"voucher_type": "provider_fee",
                                                        "voucher_id": finding_id}
    assert _ask(engine, number="ch_rev")["posting"] == {"voucher_type": "provider_fee",
                                                        "voucher_id": finding_id}
    assert _ask(engine, number="dp_rev")["posting"] == {"voucher_type": "provider_chargeback",
                                                        "voucher_id": lost_id}
    assert _ask(engine, number="cs_missing")["posting"] is None
    pay = finding_row(engine, finding_id)["posted_ref"]
    assert _ask(engine, number=pay)["posting"] is None


def test_service_shape():
    assert _numbers.SERVICE.name == "voucher_numbers"
    assert _numbers.SERVICE.effect == "read"
    assert _numbers.SERVICES == [_numbers.SERVICE]
    assert _numbers.CONTRACTS == []
