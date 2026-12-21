"""Journal numbers in the journal file: each posting is its own entry, also where a payment's fee and
chargeback answer the payment's own number, in the same file or in a later one. A batch written under an
earlier numbering keeps its numbers, when written again and when shown.
"""
from __future__ import annotations

import csv
import io
import sys
import zipfile
from decimal import Decimal
from pathlib import Path

import pytest
from sqlalchemy import select

from erpclaw_core import approvals, models as m
from erpclaw_core.common import company_ctx
from erpclaw_core.db import data_root
from erpclaw_core.plugins import REGISTRY
from erpclaw_ledger_link import journal_file

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "payments_results"))
from results_support import (add_customer, add_item, make_invoice, plant_finding,  # noqa: E402
                             plant_link, post_results, set_up_provider, stage)  # noqa: E402,F401


def _run(engine, action: str, **fields):
    with engine.connect() as conn:
        company = company_ctx(conn).company_id
    card = approvals.propose(engine, REGISTRY.contracts[action], fields, company_id=company)
    assert card.status == "card", card.text
    out = approvals.approve(engine, card.approval_id, card.digest)
    assert out.status == "committed", out.text
    return out


def _paid_with_fee(engine, owner, monkeypatch) -> str:
    add_customer(engine, owner, "Pied Piper", monkeypatch)
    add_item(engine, owner, "Widget", "120.00", monkeypatch)
    number = make_invoice(engine, owner, "Pied Piper", "120.00", monkeypatch)
    set_up_provider(engine, "stripe")
    link_id = plant_link(engine, "stripe", number, "Pied Piper", "120.00")
    plant_finding(engine, "stripe", "paid", "cs_1", "120.00", charge="ch_1", link_id=link_id,
                  invoice=number, fee="3.78")
    post_results(engine, owner)
    return number


def _lose_the_dispute(engine, owner, number: str) -> None:
    plant_finding(engine, "stripe", "dispute_lost", "dp_1", "120.00", charge="ch_1", invoice=number,
                  fee="15.00")
    post_results(engine, owner)


def _paid_with_fee_and_lost_dispute(engine, owner, monkeypatch) -> None:
    _lose_the_dispute(engine, owner, _paid_with_fee(engine, owner, monkeypatch))


def _map_all(engine) -> None:
    """Switch the app on and map every account."""
    _run(engine, "switch_on_plugin", plugin="ledger_link")
    with engine.connect() as conn:
        company = company_ctx(conn).company_id
        accounts = conn.execute(select(m.account.c.number).where(
            m.account.c.company_id == company, m.account.c.is_group.is_(False))).scalars().all()
    _run(engine, "map_ledger_accounts",
         rows=[{"account": number, "target": f"QB {number}"} for number in accounts])


def _posting_count(engine) -> int:
    with engine.connect() as conn:
        return len(conn.execute(select(m.posting.c.id).where(
            m.posting.c.company_id == company_ctx(conn).company_id)).all())


def _text_of(file_name: str) -> str:
    with zipfile.ZipFile(io.BytesIO((data_root() / "exports" / file_name).read_bytes())) as bundle:
        return bundle.read(bundle.namelist()[0]).decode()


def _entries(file_name: str) -> dict[str, list[dict]]:
    out: dict[str, list[dict]] = {}
    for row in csv.DictReader(io.StringIO(_text_of(file_name))):
        out.setdefault(row["Journal No."], []).append(row)
    return out


def test_a_payment_fee_and_chargeback_are_entries_of_their_own(stage, monkeypatch):
    engine, owner = stage
    _paid_with_fee_and_lost_dispute(engine, owner, monkeypatch)
    _map_all(engine)
    made = _run(engine, "make_ledger_batch")
    entries = _entries(made.data["file_name"])
    assert len(entries) == made.data["postings"] == _posting_count(engine)
    for rows in entries.values():
        assert len({r["Journal Date"] for r in rows}) == 1
        assert sum(Decimal(r["Debits"] or "0") for r in rows) == \
            sum(Decimal(r["Credits"] or "0") for r in rows)
    shared = [number for number in entries if number.startswith("PAY-")]
    assert len(shared) == 1  # the payment keeps the number; its fee and the chargebacks take their own
    with engine.connect() as conn:
        ctx = company_ctx(conn)
        got = REGISTRY.contracts["get_ledger_batch"].run(
            ctx, REGISTRY.contracts["get_ledger_batch"].input_model(batch=made.data["number"]))
    assert [p["document"] for p in got.data["postings"]] == list(entries)


def test_a_batch_written_with_shared_numbers_is_written_again(stage, monkeypatch):
    engine, owner = stage
    _paid_with_fee_and_lost_dispute(engine, owner, monkeypatch)
    _map_all(engine)
    numbering = journal_file.journal_numbers

    def as_first_written(ctx, postings, batch_number, shared=False):
        return numbering(ctx, postings, batch_number, True)

    with monkeypatch.context() as patch:  # the batch as it was written when postings shared a number
        patch.setattr(journal_file, "journal_numbers", as_first_written)
        made = _run(engine, "make_ledger_batch")
    assert len(_entries(made.data["file_name"])) < made.data["postings"]
    again = _run(engine, "export_ledger_batch_again", batch=made.data["number"])
    assert _text_of(again.data["file_name"]) == _text_of(made.data["file_name"])


def _documents(engine, batch: str) -> list[str]:
    contract = REGISTRY.contracts["get_ledger_batch"]
    with engine.connect() as conn:
        got = contract.run(company_ctx(conn), contract.input_model(batch=batch))
    return [p["document"] for p in got.data["postings"]]


def _two_batches(engine, owner, monkeypatch, second_as=None, another_sale=False):
    """The payment and its fee in one batch, the lost dispute's postings in the next one, with another sale
    to the customer when asked; `second_as` numbers the second batch as an earlier version wrote it."""
    invoice = _paid_with_fee(engine, owner, monkeypatch)
    _map_all(engine)
    first = _run(engine, "make_ledger_batch")
    _run(engine, "confirm_ledger_batch", batch=first.data["number"])
    _lose_the_dispute(engine, owner, invoice)
    if another_sale:
        make_invoice(engine, owner, "Pied Piper", "120.00", monkeypatch)
    with monkeypatch.context() as patch:
        if second_as is not None:
            patch.setattr(journal_file, "journal_numbers", second_as)
        second = _run(engine, "make_ledger_batch")
    return first, second


def test_a_later_file_never_repeats_a_document_number(stage, monkeypatch):
    engine, owner = stage
    first, second = _two_batches(engine, owner, monkeypatch)
    one, two = _entries(first.data["file_name"]), _entries(second.data["file_name"])
    assert len([number for number in one if number.startswith("PAY-")]) == 1
    assert not set(one) & set(two)
    assert len(two) == second.data["postings"]
    for rows in two.values():
        assert sum(Decimal(r["Debits"] or "0") for r in rows) == \
            sum(Decimal(r["Credits"] or "0") for r in rows)
    assert _documents(engine, first.data["number"]) == list(one)
    assert _documents(engine, second.data["number"]) == list(two)
    for made in (first, second):  # the later batch changes nothing in the earlier one
        again = _run(engine, "export_ledger_batch_again", batch=made.data["number"])
        assert _text_of(again.data["file_name"]) == _text_of(made.data["file_name"])


def test_a_later_batch_that_repeated_a_number_keeps_it(stage, monkeypatch):
    engine, owner = stage
    numbering = journal_file.journal_numbers

    def as_written_before(ctx, postings, batch_number, shared=False):
        return numbering(ctx, postings, batch_number, earlier=False)

    first, second = _two_batches(engine, owner, monkeypatch, second_as=as_written_before)
    held = list(_entries(second.data["file_name"]))
    assert set(_entries(first.data["file_name"])) & set(held)
    assert _documents(engine, second.data["number"]) == held
    again = _run(engine, "export_ledger_batch_again", batch=second.data["number"])
    assert _text_of(again.data["file_name"]) == _text_of(second.data["file_name"])
    (data_root() / "exports" / again.data["file_name"]).unlink()  # the numbers then come from the digest
    assert _documents(engine, second.data["number"]) == held
    third = _run(engine, "export_ledger_batch_again", batch=second.data["number"])
    assert list(_entries(third.data["file_name"])) == held


def _shown(engine, batch: str):
    contract = REGISTRY.contracts["get_ledger_batch"]
    with engine.connect() as conn:
        return contract.run(company_ctx(conn), contract.input_model(batch=batch))


def test_numbers_that_cannot_be_checked_against_the_file_say_so(stage, monkeypatch):
    engine, owner = stage
    numbering = journal_file.journal_numbers

    def as_written_before(ctx, postings, batch_number, shared=False):
        return numbering(ctx, postings, batch_number, earlier=False)

    # the sale's receivable line carries the customer's name, so a rename changes what a rebuild writes
    _first, second = _two_batches(engine, owner, monkeypatch, second_as=as_written_before, another_sale=True)
    held = list(_entries(second.data["file_name"]))
    checked = _shown(engine, second.data["number"])
    assert "numbers_checked" not in checked.data and "could not be checked" not in checked.text
    (data_root() / "exports" / second.data["file_name"]).unlink()
    with engine.begin() as conn:  # no rebuild gives the file's bytes any more
        conn.execute(m.party.update().where(m.party.c.name == "Pied Piper").values(name="Aviato"))
    got = _shown(engine, second.data["number"])
    assert [p["document"] for p in got.data["postings"]] != held
    assert got.data["numbers_checked"] is False
    said = got.data["warning"]
    assert "could not be checked against the file" in said
    assert "may differ from what was imported" in said
    assert said in got.text


@pytest.mark.parametrize("since", ["nothing", "the file is gone", "the customer is renamed"])
def test_a_batch_written_with_shared_numbers_shows_them(stage, monkeypatch, since):
    engine, owner = stage
    _paid_with_fee_and_lost_dispute(engine, owner, monkeypatch)
    _map_all(engine)
    numbering = journal_file.journal_numbers

    def as_first_written(ctx, postings, batch_number, shared=False):
        return numbering(ctx, postings, batch_number, True)

    with monkeypatch.context() as patch:
        patch.setattr(journal_file, "journal_numbers", as_first_written)
        made = _run(engine, "make_ledger_batch")
    with zipfile.ZipFile(io.BytesIO((data_root() / "exports" / made.data["file_name"]).read_bytes())) as bundle:
        rows = list(csv.DictReader(io.StringIO(bundle.read(bundle.namelist()[0]).decode())))
    with engine.connect() as conn:  # the file's Journal No. of each posting, by its ledger lines
        lines = conn.execute(select(m.posting.c.seq, m.ledger_entry.c.id).join(
            m.ledger_entry, m.ledger_entry.c.posting_id == m.posting.c.id)
            .where(m.posting.c.company_id == company_ctx(conn).company_id)
            .order_by(m.posting.c.seq)).all()
    held = list({line.seq: row["Journal No."] for line, row in zip(lines, rows, strict=True)}.values())
    assert len(set(held)) < len(held)
    if since == "the file is gone":
        (data_root() / "exports" / made.data["file_name"]).unlink()
    elif since == "the customer is renamed":
        with engine.begin() as conn:
            conn.execute(m.party.update().where(m.party.c.name == "Pied Piper").values(name="Aviato"))
    assert _documents(engine, made.data["number"]) == held
