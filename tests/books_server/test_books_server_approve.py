"""Approved change: a change with a client that can
show a link, answered yes on the page."""
from __future__ import annotations

import asyncio
import json

from mcp import Client

from erpclaw_core import door
from test_books_server_helpers import (INVOICE, Elicitation, Notes, asgi,
                                       asgi_json, build_open, changed,
                                       latest_approval, meta, newest_card,
                                       new_ledger_lines, picture, pictures,
                                       tool_payload, wait_for)


def test_approved_change_posts_only_after_yes(engine):
    async def scenario():
        owner = door.person(engine)
        built = build_open(engine, owner)
        elicit, notes = Elicitation("accept"), Notes()
        with pictures() as pic:
            before = picture(pic)
            async with Client(built.mcp_server, mode="legacy",
                              elicitation_callback=elicit, message_handler=notes) as client:
                task = asyncio.ensure_future(client.call_tool(
                    "create_invoice", dict(INVOICE), meta=meta("s-approve")))
                await wait_for(lambda: elicit.requests)
                request = elicit.requests[0]
                assert request.url.startswith("http://127.0.0.1:8001/a/")
                assert "Create and submit a sales invoice" in request.message
                assert request.message.endswith("Open the page to answer.")
                mid = picture(pic)
                assert set(changed(before, mid)) == {"approval"}
                card_id, digest = latest_approval(pic)
                assert card_id and digest
                assert card_id not in request.message and digest not in request.message
                assert card_id not in request.url and digest not in request.url
                card = newest_card(built, "s-approve")
                assert card is not None and card.state == "waits"
                token = card.page_token

                status, payload = await asgi_json(built.app, "GET", f"/api/cards/{token}")
                assert status == 200
                assert payload["state"] == "waits"
                assert payload["action"] == "create_invoice"
                assert payload["rows"][0]["label"] == "Company"
                assert payload["approvable"] is True and payload["replaces"] is False
                assert "card_id" not in payload and "digest" not in payload
                assert payload["expires_in_sec"] > 0

                status, page = await asgi(built.app, "GET", f"/a/{token}")
                assert status == 200
                text = page.decode()
                assert "Create and submit a sales invoice" in text
                assert "Yes, go ahead" in text and card_id not in text and digest not in text
                assert b"<style>" in page and page.count(b"<style>") == 1

                status, answered = await asgi_json(built.app, "POST", f"/api/cards/{token}/yes",
                                                   {"version": payload["version"]})
                assert status == 200 and answered["state"] == "posted"
                assert answered["text"] and answered["data"]["number"].startswith("INV-2026-")
                assert answered["ledger"] and "card_id" not in answered

                result = await asyncio.wait_for(task, 15)
                out = tool_payload(result)
                assert out["kind"] == "posted" and out["action"] == "create_invoice"
                # the model's text is the page's text, and then says who approved the card
                assert out["text"] == f"{answered['text']} {out['approved_by']} approved the card."
                assert out["data"] == answered["data"]
                blob = json.dumps(out)
                assert card_id not in blob and digest not in blob and token not in blob
                assert "http://127.0.0.1:8001/a/" not in blob

                await wait_for(lambda: [m for m in notes.items
                                        if getattr(m, "method", "") == "notifications/elicitation/complete"])
                complete = [m for m in notes.items
                            if getattr(m, "method", "") == "notifications/elicitation/complete"]
                assert complete[0].params.elicitation_id == request.elicitation_id

                status, page = await asgi(built.app, "GET", f"/a/{token}")
                shown = page.decode()
                assert "You said yes" in shown
                assert "<th>Debit</th>" in shown and "<th>Credit</th>" in shown

                status, again = await asgi_json(built.app, "POST", f"/api/cards/{token}/yes",
                                                {"version": answered["version"]})
                assert status == 200 and again["state"] == "posted"

            after = picture(pic)
        lines = new_ledger_lines(before, after)
        assert lines, "the approval posted no ledger lines"
        posted_lines = [line for posting in answered["ledger"] for line in posting["lines"]]
        assert sorted(map(json.dumps, lines), ) == sorted(map(json.dumps, posted_lines))

    asyncio.run(scenario())
