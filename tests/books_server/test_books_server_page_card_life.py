"""A card that waits on its page because its call cannot show it lives the waiting life.

The private server of one `erpclaw run` announces no form, so the books server
answers a change with `card_waits` "you" and the card's page link. That card
lives 24 hours: its footer says so, its page counts down from 24 hours, and a
Yes on its page an hour after the run still posts. The card of a call that can
show its page (`erpclaw serve` with the web page) keeps its 10 minutes. Once the
owner sets a posting limit, a routine entry within it from a run posts at once,
and no card waits.

The long wait does not skip the recheck: when what the card read changes while
it waits (the invoice it pays is paid by hand), a Yes on its page an hour later
is refused and posts nothing.
"""
from __future__ import annotations

import asyncio
from datetime import timedelta

from mcp import Client

from sqlalchemy import select

from erpclaw_books_server import cards, page as page_mod, tools
from erpclaw_core import approvals, common, door
from erpclaw_sales import tables as sales
from test_books_server_helpers import (Elicitation, approval_status, asgi_json, build_open,
                                       changed, meta, newest_card, picture, pictures,
                                       tool_payload, wait_for)

INVOICE = {"customer": "Acme Corporation", "items": [{"item": "Copper Wire", "quantity": "2"}]}
WAITING_FOOTER = "Valid 24 hours. Rechecked before saving."
SHORT_FOOTER = "Valid 10 minutes. Rechecked before saving."


def _later(monkeypatch, minutes):
    """Move forward the clock the engine reads and the clock the card pages read."""
    real_engine, real_pages = common.now, cards.utcnow

    def engine_moved():
        return real_engine() + timedelta(minutes=minutes)

    def pages_moved():
        return real_pages() + timedelta(minutes=minutes)

    monkeypatch.setattr(approvals, "now", engine_moved)
    monkeypatch.setattr(common, "now", engine_moved)
    for module in (cards, page_mod, tools):
        monkeypatch.setattr(module, "utcnow", pages_moved)


async def _run_card(built, action: str, fields: dict, session: str) -> tuple[str, dict]:
    """One change from a call that cannot show a card (a run's own server): the card waits for the person
    on its page for 24 hours. Its page token and its page."""
    async with Client(built.mcp_server, mode="legacy") as client:
        waits = tool_payload(await client.call_tool(action, dict(fields), meta=meta(session)))
    assert waits["kind"] == "card_waits" and waits["waits_for"] == "you", waits
    assert waits["link"].startswith(built.settings.public_url + "/a/"), waits
    token = waits["link"].rsplit("/", 1)[-1]
    status, page = await asgi_json(built.app, "GET", f"/api/cards/{token}")
    assert status == 200 and page["state"] == "waits", page
    assert page["footer"].endswith(WAITING_FOOTER), page["footer"]
    assert 23 * 3600 < page["expires_in_sec"] <= 24 * 3600, page
    return token, page


def _open_invoice(engine) -> tuple[str, str]:
    """The newest invoice of the demo books that nothing has paid yet: its number and what it owes."""
    with engine.connect() as conn:
        row = conn.execute(select(sales.invoice.c.number, sales.invoice.c.outstanding).where(
            sales.invoice.c.status == "submitted").order_by(
            sales.invoice.c.posting_date.desc(), sales.invoice.c.number.desc())).first()
    assert row is not None, "the demo books hold no open invoice"
    return row[0], str(row[1])


def test_card_of_a_call_that_cannot_show_it_lives_the_waiting_life(engine, monkeypatch):
    async def scenario():
        owner = door.person(engine)
        built = build_open(engine, owner)

        # A call that can show the page (the web page's form): the card keeps 10 minutes.
        elicit = Elicitation("accept")
        async with Client(built.mcp_server, mode="legacy", elicitation_callback=elicit) as client:
            task = asyncio.ensure_future(client.call_tool(
                "create_invoice", dict(INVOICE), meta=meta("s-life-form")))
            await wait_for(lambda: elicit.requests)
            shown = newest_card(built, "s-life-form")
            assert shown.card["footer"].endswith(SHORT_FOOTER), shown.card["footer"]
            status, page = await asgi_json(built.app, "GET", f"/api/cards/{shown.page_token}")
            assert status == 200 and 0 < page["expires_in_sec"] <= 600, page
            status, answered = await asgi_json(built.app, "POST", f"/api/cards/{shown.page_token}/no")
            assert status == 200 and answered["state"] == "declined", answered
            assert tool_payload(await asyncio.wait_for(task, 15))["kind"] == "declined"

        # A call that cannot show it (no form, as a run's own server): the card waits on its page for 24 hours.
        token, page = await _run_card(built, "create_invoice", INVOICE, "s-life-run")

        # An hour later the 10 minutes are long gone; a Yes on the page still posts.
        _later(monkeypatch, 60)
        status, answered = await asgi_json(built.app, "POST", f"/api/cards/{token}/yes",
                                           {"version": page["version"]})
        assert status == 200 and answered["state"] == "posted", answered

        # Once the owner sets a posting limit, a routine entry within it from a run posts at once: no card waits.
        limit = door.act(engine, "set_policy_limit", {"amount": "500.00"}, owner)
        assert door.approve(engine, limit["card_id"], limit["digest"], owner)["kind"] == "posted"
        # (an invoice unlike the one posted above: the same one again within 30 minutes asks for a Yes)
        other = {"customer": "Acme Corporation", "items": [{"item": "Copper Wire", "quantity": "3"}]}
        async with Client(built.mcp_server, mode="legacy") as client:
            posted = tool_payload(await client.call_tool("create_invoice", other, meta=meta("s-life-limit")))
        assert posted["kind"] == "posted", posted
        assert "Posted within the owner's limit, without a card. Rechecked before saving." in posted["text"], posted
        assert approval_status_of(engine, posted["card_id"]) == "consumed"

    asyncio.run(scenario())


def approval_status_of(engine, card_id: str) -> str:
    """The status of one approval row."""
    from erpclaw_core import models as m

    with engine.connect() as conn:
        return conn.execute(select(m.approval.c.status).where(m.approval.c.id == card_id)).scalar_one()


def test_a_run_card_is_still_rechecked_after_the_long_wait(engine, monkeypatch):
    async def scenario():
        owner = door.person(engine)
        built = build_open(engine, owner)
        number, owed = _open_invoice(engine)
        payment = {"invoice": number, "amount": owed, "method": "check"}

        # A run asks to record the payment of an open invoice: the card waits on its page for 24 hours.
        token, page = await _run_card(built, "record_payment", payment, "s-life-recheck")
        run_card = built.store.by_token(token, cards.utcnow()).card_id

        # Meanwhile the invoice is paid by hand: the card's read set is no longer what it read.
        by_hand = door.act(engine, "record_payment", dict(payment), owner)
        assert by_hand["kind"] == "card", by_hand
        assert door.approve(engine, by_hand["card_id"], by_hand["digest"], owner)["kind"] == "posted"

        # An hour later, on the engine's clock and the page's: the card still waits on its page.
        _later(monkeypatch, 60)
        status, again = await asgi_json(built.app, "GET", f"/api/cards/{token}")
        assert status == 200 and again["state"] == "waits", again
        assert again["version"] == page["version"], again

        # The Yes reaches the recheck, which refuses it as stale: nothing is saved, nothing posts.
        with pictures() as pic:
            before = picture(pic)
            status, answered = await asgi_json(built.app, "POST", f"/api/cards/{token}/yes",
                                               {"version": page["version"]})
            after = picture(pic)
            ended = approval_status(pic, run_card)
        assert status == 200 and answered["state"] == "refused", answered
        assert answered["text"].startswith(
            "Something changed since that card was made, so nothing was saved"), answered
        assert number in answered["text"] and "already paid" in answered["text"], answered
        moved = changed(before, after)
        for table in ("ledger_entry", sales.payment.name, sales.allocation.name, sales.invoice.name):
            assert table not in moved, (table, moved.get(table))
        assert ended == "superseded"
        status, later = await asgi_json(built.app, "GET", f"/api/cards/{token}")
        assert status == 200 and later["state"] == "refused", later

    asyncio.run(scenario())
