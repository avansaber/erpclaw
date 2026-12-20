"""Journal numbers in the journal file: each posting of a batch is its own entry, also where a payment's fee
and chargeback answer the payment's own number, and a batch written with shared numbers can still be written
again.
"""
from __future__ import annotations

import csv
import io
import sys
import zipfile
from decimal import Decimal
from pathlib import Path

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


def _paid_with_fee_and_lost_dispute(engine, owner, monkeypatch) -> None:
    add_customer(engine, owner, "Pied Piper", monkeypatch)
    add_item(engine, owner, "Widget", "120.00", monkeypatch)
    number = make_invoice(engine, owner, "Pied Piper", "120.00", monkeypatch)
    set_up_provider(engine, "stripe")
    link_id = plant_link(engine, "stripe", number, "Pied Piper", "120.00")
    plant_finding(engine, "stripe", "paid", "cs_1", "120.00", charge="ch_1", link_id=link_id,
                  invoice=number, fee="3.78")
    post_results(engine, owner)
    plant_finding(engine, "stripe", "dispute_lost", "dp_1", "120.00", charge="ch_1", invoice=number,
                  fee="15.00")
    post_results(engine, owner)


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
