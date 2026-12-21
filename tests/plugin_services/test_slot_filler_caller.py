"""Who calls a service from a pay-link slot filler: our app's filler is the caller wherever the slot is asked, only
while it runs and only with the context it was given; it still cannot approve, write or call out there. Another
maker's filler calls a service inside an approved commit only, as before."""
from __future__ import annotations

import threading
from contextvars import copy_context

import pytest
from sqlalchemy import select

from erpclaw_core import approval_scope, approvals, door, models as m, outside_runs, setup
from erpclaw_core.common import Refusal, company_ctx
from erpclaw_core.manifest import PUBLISHER
from erpclaw_core.payment_link import link_for
from erpclaw_core.plugins import REGISTRY, call_service, disable_plugin
from erpclaw_sales import tables as sales

from service_plugins import install
from test_plugins import plug

STATE = "sales.invoice_state"
READ = ("link_app", STATE)


def _install_filler(monkeypatch, engine, link, uses, publisher=PUBLISHER) -> None:
    """A test's own payment_link filler in place of the payments one."""
    with engine.begin() as conn:
        disable_plugin(conn, "payments")
    app = plug("link_app", slots={"payment_link": link}, depends={"sales": ">=0.0.1"}, uses=uses,
               publisher=publisher)
    install(monkeypatch, engine, app)
    monkeypatch.setitem(REGISTRY.slots["payment_link"], app.name, link)


def _answer(number: str) -> dict:
    return {"provider": "link_app", "url": f"https://pay.example/{number}", "state": "ready"}


def _number_of(ctx, invoice_id: str, caller: str = "link_app") -> str:
    return call_service(ctx, caller, STATE, {"invoice_id": invoice_id})["number"]


def _refused(operation) -> str | None:
    try:
        operation()
    except Refusal as refusal:
        return refusal.code
    return None


def _approve(engine, owner, action, fields):
    card = door.act(engine, action, fields, owner)
    assert card["kind"] == "card", card
    posted = door.approve(engine, card["card_id"], card["digest"], owner)
    assert posted["kind"] == "posted", posted
    return card, posted


def _new_invoice(engine) -> tuple[str, str]:
    """A new invoice of the demo books: (its id, its number)."""
    _, posted = _approve(engine, door.person(engine), "create_invoice",
                         {"customer": "Hooli", "items": [{"item": "Copper Wire", "quantity": "2"}]})
    number = posted["data"]["number"]
    with engine.connect() as conn:
        found = conn.execute(select(sales.invoice.c.id).where(sales.invoice.c.number == number)).scalar_one()
    return found, number


def test_our_filler_is_the_caller_in_a_read_a_preview_a_document_and_a_commit(engine, monkeypatch):
    seen = []

    def link(ctx, invoice_id):
        number = _number_of(ctx, invoice_id)
        # who runs, whether a card is committing, and whether the filler could write (never)
        seen.append((approval_scope.running_app(), approval_scope.related_issued(ctx), approval_scope.committing(ctx)))
        return _answer(number)

    _install_filler(monkeypatch, engine, link, uses=[STATE])
    invoice_id, number = _new_invoice(engine)
    url = f"https://pay.example/{number}"
    owner = door.person(engine)

    with engine.connect() as conn:
        assert link_for(company_ctx(conn), invoice_id)["url"] == url
    assert seen == [("link_app", False, None)]

    document = door.act(engine, "get_invoice_document", {"invoice": number, "format": "html"}, owner)
    assert document["data"]["pay_link"] == {"provider": "link_app", "url": url}
    assert url in document["data"]["html"]

    card = door.act(engine, "email_invoice", {"invoice": number}, owner)
    assert card["kind"] == "card", card
    assert url in {row["label"]: row["value"] for row in card["rows"]}["Pay link"]

    seen.clear()
    posted = door.approve(engine, card["card_id"], card["digest"], owner)
    assert posted["kind"] == "posted", posted
    assert ("link_app", True, None) in seen
    with engine.connect() as conn:
        body = conn.execute(select(m.outbox.c.body).where(m.outbox.c.subject.like(f"%{number}%"))).scalar_one()
    assert body.endswith(f"\nPay online: {url}"), body
    assert approval_scope.running_app() is None


def test_our_filler_cannot_approve_write_or_call_out_in_a_read_or_a_preview(engine, monkeypatch):
    tries = []

    def link(ctx, invoice_id):
        number = _number_of(ctx, invoice_id)
        line = {"customer": "Hooli", "items": [{"item": "Copper Wire", "quantity": "1"}]}
        tries.append((
            approval_scope.committing(ctx),
            _refused(lambda: approvals.approve(engine, "missing", None, principal=owner)),
            _refused(lambda: approvals.propose(engine, REGISTRY.contracts["create_invoice"], line, principal=owner)),
            _refused(lambda: call_service(ctx, "link_app", "sales.make_invoice", line)),
            _refused(lambda: outside_runs.take("link_app", "pay.example.com")),
            _refused(lambda: call_service(ctx, "link_app", "sales.open_invoices", {"as_of": ctx.today.isoformat()})),
        ))
        return _answer(number)

    _install_filler(monkeypatch, engine, link, uses=[STATE, "sales.make_invoice"])
    invoice_id, number = _new_invoice(engine)
    owner = door.person(engine)
    expected = (None, "forbidden", "forbidden", "service_outside_commit", "outside_closed", "undeclared_service")

    with engine.connect() as conn:
        assert link_for(company_ctx(conn), invoice_id) is not None
    card = door.act(engine, "email_invoice", {"invoice": number}, owner)
    assert card["kind"] == "card", card
    document = door.act(engine, "get_invoice_document", {"invoice": number}, owner)
    assert "pay_link" in document["data"]
    assert len(tries) >= 3 and set(tries) == {expected}, tries
    assert outside_runs.current() is None
    outside_runs.take("link_app", "pay.example.com")  # calls are open again once the filler has returned


def test_the_caller_lasts_only_while_the_filler_runs(engine, monkeypatch):
    saved, during = [], []

    def link(ctx, invoice_id):
        number = _number_of(ctx, invoice_id)
        saved.append((copy_context(), ctx))
        copy = copy_context()
        worker = threading.Thread(
            target=lambda: during.append(copy.run(_refused, lambda: _number_of(ctx, invoice_id))))
        worker.start()
        worker.join()
        return _answer(number)

    _install_filler(monkeypatch, engine, link, uses=[STATE])
    invoice_id, _ = _new_invoice(engine)
    with engine.connect() as conn:
        assert link_for(company_ctx(conn), invoice_id) is not None
        context, ctx = saved[0]
        assert during == ["undeclared_service"]
        assert context.run(_refused, lambda: _number_of(ctx, invoice_id)) == "undeclared_service"
        # outside any slot an app is held to its declared uses, as every ordinary read is
        assert _number_of(ctx, invoice_id)


@pytest.mark.postgres_only("more than one company in one books file")
def test_the_filler_reads_only_the_company_it_was_asked_for(engine, monkeypatch):
    other_tries = []

    def link(ctx, invoice_id):
        with engine.connect() as conn:
            other = company_ctx(conn, company_name="Other Books")
            other_tries.append(_refused(lambda: _number_of(other, invoice_id)))
        try:
            return _answer(_number_of(ctx, invoice_id))
        except Refusal as refusal:
            if refusal.code != "invoice_unknown":
                raise
            return None

    _install_filler(monkeypatch, engine, link, uses=[STATE])
    invoice_id, number = _new_invoice(engine)
    setup.create_company(engine, "Other Books")
    with engine.connect() as conn:
        first = conn.execute(select(sales.invoice.c.company_id).where(sales.invoice.c.id == invoice_id)).scalar_one()
        assert link_for(company_ctx(conn, company_id=first), invoice_id)["url"].endswith(number)
        assert link_for(company_ctx(conn, company_name="Other Books"), invoice_id) is None
    assert other_tries == ["undeclared_service", "undeclared_service"]


def test_another_makers_filler_gets_no_more_than_before(engine, monkeypatch):
    tries = []

    def link(ctx, invoice_id):
        undeclared = _refused(lambda: call_service(ctx, "link_app", "sales.open_invoices",
                                                   {"as_of": ctx.today.isoformat()}))
        declared = _refused(lambda: _number_of(ctx, invoice_id))
        tries.append((undeclared, declared))
        return None

    invoice_id, number = _new_invoice(engine)
    _install_filler(monkeypatch, engine, link, uses=[STATE], publisher="Another Maker")
    owner = door.person(engine)
    with engine.connect() as conn:
        assert link_for(company_ctx(conn), invoice_id) is None
    card = door.act(engine, "email_invoice", {"invoice": number}, owner)
    assert card["kind"] == "card", card
    assert door.act(engine, "get_invoice_document", {"invoice": number}, owner)["kind"] != "card"
    assert len(tries) >= 3 and set(tries) == {("undeclared_service", "undeclared_service")}, tries

    contract = REGISTRY.contracts["create_invoice"]
    original = contract.commit

    def commit(ctx, inp, key):
        assert link_for(ctx, invoice_id) is None
        return original(ctx, inp, key)

    monkeypatch.setattr(contract, "commit", approval_scope._wrap_contract(commit, "sales", contract.name, "commit"))
    tries.clear()
    _new_invoice(engine)
    assert tries == [("undeclared_service", None)]
