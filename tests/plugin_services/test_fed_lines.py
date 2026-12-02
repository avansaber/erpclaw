"""The bank-lines stub: both services refuse, the input refuses unknown fields, and the write runs only in an
approved card's commit."""
from __future__ import annotations

import pytest
from sqlalchemy import func, select

from erpclaw_core import approvals, ledger
from erpclaw_core import models as m
from erpclaw_core.common import Refusal, company_ctx, new_id
from erpclaw_core.plugins import REGISTRY, call_service
from erpclaw_bank import tables as t

import services_caller as caller
from service_plugins import install

TEXT = "Bank lines from a feed are not in ERPClaw yet."


def feed(account_id: str) -> dict:
    return {"account_id": account_id, "source": "First Bank feed", "card_key": new_id(), "lines": [
        {"line_id": "l1", "date": "2026-10-20", "amount": {"value": "12.50", "currency": "USD"},
         "description": "Coffee", "reference": "chk-1"},
        {"line_id": "l2", "date": "2026-10-21", "amount": {"value": "-40.00", "currency": "USD"},
         "description": "Supplier debit"}]}


@pytest.fixture
def books(engine, monkeypatch):
    install(monkeypatch, engine, caller.plugin())
    with engine.connect() as conn:
        bank = ledger.account_by_number(company_ctx(conn), "1100")["id"]
    return {"engine": engine, "bank": bank}


def test_the_preview_refuses(books):
    with books["engine"].connect() as conn:
        with pytest.raises(Refusal) as caught:
            call_service(company_ctx(conn), "caller", "bank.preview_fed_lines", feed(books["bank"]))
    assert (caught.value.code, str(caught.value)) == ("feed_lines_unsupported", TEXT)


def test_the_write_outside_a_commit_refuses(books):
    with books["engine"].connect() as conn:
        with pytest.raises(Refusal) as caught:
            call_service(company_ctx(conn), "caller", "bank.take_fed_lines", feed(books["bank"]))
    assert caught.value.code == "service_outside_commit"


def test_the_input_refuses_an_unknown_field(books):
    with books["engine"].connect() as conn:
        ctx = company_ctx(conn)
        with pytest.raises(Refusal) as caught:
            call_service(ctx, "caller", "bank.preview_fed_lines", {**feed(books["bank"]), "bogus": 1})
        assert caught.value.code == "service_input"
        bad = feed(books["bank"])
        bad["lines"][0]["bogus"] = 1
        with pytest.raises(Refusal) as caught:
            call_service(ctx, "caller", "bank.preview_fed_lines", bad)
        assert caught.value.code == "service_input"


def test_the_write_inside_a_commit_refuses_and_writes_nothing(books):
    with books["engine"].connect() as conn:
        postings = conn.execute(select(func.count()).select_from(m.posting)).scalar()
    card = approvals.propose(books["engine"], REGISTRY.contracts["caller_take_lines"], {
        "account_id": books["bank"], "source": "First Bank feed", "card_key": new_id(),
        "lines": [{"line_id": "l1", "date": "2026-10-20", "amount": "12.50", "description": "Coffee"}]})
    out = approvals.approve(books["engine"], card.approval_id, card.digest)
    assert out.status == "refused" and out.data.get("code") == "feed_lines_unsupported", out.text
    assert TEXT in out.text
    with books["engine"].connect() as conn:
        assert conn.execute(select(func.count()).select_from(t.statement)).scalar() == 0
        assert conn.execute(select(func.count()).select_from(m.posting)).scalar() == postings
