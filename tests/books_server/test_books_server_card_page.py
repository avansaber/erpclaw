"""The card page looks like the demo card. Pure render tests, no books."""
from __future__ import annotations

import re
import secrets

from erpclaw_books_server.views import STYLE, card_page, result_block


def base_card(**over) -> dict:
    card = {
        "state": "waits",
        "action": "create_invoice",
        "fields": {"customer": "Acme Corporation",
                   "items": [{"item": "Copper Wire", "quantity": "2"}]},
        "title": "Create and submit a sales invoice",
        "currency": "USD",
        "business_date": "2026-11-15",
        "rows": [{"label": "Company", "value": "Stark Manufacturing", "amounts": []},
                 {"label": "Total", "value": "56.00 USD", "amounts": ["56.00"]}],
        "books": [{"text": "Accounts Receivable (Acme Corporation) +56.00",
                   "amount": "56.00"}],
        "warnings": [],
        "filled_in": [{"field": "items.0.warehouse", "value": "Main Warehouse",
                       "why": "only_one",
                       "text": ("Main Warehouse: you did not name a warehouse, "
                                "and it is the only one.")}],
        "footer": "Valid 10 minutes. Rechecked before saving.",
        "prepared_by": "owner",
        "prepared_at": "2026-11-15T10:42:07Z",
        "approvable": True,
        "replaces": False,
        "expires_in_sec": 571,
    }
    card.update(over)
    return card


def posted_card(**over) -> dict:
    card = base_card(state="posted", **over)
    card["text"] = ("Saved and submitted invoice INV-2026-00007 for Acme Corporation: "
                    "56.00 USD, due 15 Dec 2026.")
    card["data"] = {"number": "INV-2026-00007", "total": "56.00"}
    card["amounts"] = [{"what": "total", "of": "INV-2026-00007",
                        "value": "56.00", "currency": "USD"}]
    card["ledger"] = [{"seq": 10, "date": "2026-11-15",
                       "voucher_type": "sales_invoice",
                       "lines": [
                           {"account": "1200", "name": "Accounts Receivable",
                            "side": "debit", "amount": "56.00",
                            "party": "Acme Corporation"},
                           {"account": "4100", "name": "Sales",
                            "side": "credit", "amount": "56.00", "party": None}]}]
    return card


def test_waiting_page_holds_every_part():
    card = base_card(rows=[
        {"label": "Total", "value": "56.00 USD", "amounts": ["56.00"]},
        {"label": "Company", "value": "Stark Manufacturing", "amounts": []}])
    page = card_page(card, "csrf-token", "owner")
    for fixed in ["CONFIRM", "Needs your OK",
                  "Create and submit a sales invoice",
                  "56.00 USD", "Do you want to go ahead?",
                  "No", "Change something", "Yes, go ahead",
                  "Valid 9:31."]:
        assert fixed in page, fixed
    assert page.index("Company") < page.index("Total")
    assert page.count("<style>") == 1 and STYLE in page


def test_details_reveal_books_filled_in_and_prepared_by():
    page = card_page(base_card(), "csrf-token", "owner")
    assert "Show details" in page
    assert "What the books get" in page
    assert "Accounts Receivable (Acme Corporation) +56.00" in page
    assert "Filled in for you" in page
    assert "Main Warehouse" in page
    assert "Prepared by owner" in page


def _result_table_rows(page: str) -> list[tuple[str, str, str]]:
    tables = re.findall(r"<table>(.*?)</table>", page, re.S)
    for body in tables:
        if "<th>Account</th>" in body and "<th>Debit</th>" in body \
                and "<th>Credit</th>" in body:
            rows = []
            for row in re.findall(r"<tr>(.*?)</tr>", body, re.S):
                cells = re.findall(r"<td>(.*?)</td>", row, re.S)
                if len(cells) == 3:
                    rows.append((cells[0], cells[1], cells[2]))
            return rows
    return []


def test_each_state_renders_pill_and_line():
    cases = [
        ("posted", "Done", "You said yes."),
        ("declined", "Not done", "You said no. Nothing was saved."),
        ("change_asked", "Not done", "You asked for a change. Nothing was saved."),
        ("too_old", "Too old", "This card is too old. Ask again in the chat."),
        ("replaced", "Replaced", "A newer card replaced this one."),
        ("stopped", "Not done", "The chat stopped this card. Nothing was saved."),
    ]
    assert "Needs your OK" in card_page(base_card(state="waits"), "c", None)
    for state, pill, line in cases:
        card = base_card(state=state)
        if state == "posted":
            card = posted_card()
        if state == "change_asked":
            card["note"] = "make it 3"
        page = card_page(card, "c", None)
        assert pill in page, (state, pill)
        assert line in page, (state, line)
    refused = base_card(state="refused", text="Only 12 in stock. This needs 20.")
    page = card_page(refused, "c", None)
    assert "Not done" in page
    assert "Only 12 in stock. This needs 20." in page
    assert "<a " not in card_page(base_card(state="replaced"), "c", None)


def test_posted_page_holds_document_and_ledger_table():
    page = card_page(posted_card(), "c", None)
    assert "You said yes." in page
    assert "INV-2026-00007" in page
    assert "New ledger rows" in page
    rows = _result_table_rows(page)
    assert rows, "no ledger table with Account/Debit/Credit"
    debit = [r for r in rows if "1200" in r[0]]
    credit = [r for r in rows if "4100" in r[0]]
    assert debit and debit[0][1] == "56.00" and debit[0][2] == ""
    assert credit and credit[0][2] == "56.00" and credit[0][1] == ""
    assert "1200 Accounts Receivable (Acme Corporation)" in page
    block = result_block(posted_card())
    assert "INV-2026-00007" in block and "<table>" in block
    for state in ["declined", "change_asked", "too_old", "replaced",
                  "stopped", "refused"]:
        card = base_card(state=state, note="make it 3", text="refused text")
        assert "<table>" not in result_block(card), state


def test_approvable_false_has_no_buttons():
    page = card_page(base_card(approvable=False), "c", None)
    assert "Yes, go ahead" not in page
    assert "<button" not in page
    assert "You can prepare this, but another person must approve it." in page


def test_replaces_true_shows_fresh_note():
    page = card_page(base_card(replaces=True), "c", None)
    assert "The books changed. This is the new card." in page


def test_no_page_holds_secrets():
    token = secrets.token_urlsafe(32)
    assert len(token) == 43
    extras = {"card_id": "4f0c" + "ab0123456789" * 3 + "ab01",
              "digest": "9a1e" + "cd0123456789" * 3 + "cd01",
              "page_token": token}
    for state in ["waits", "posted", "declined"]:
        card = base_card(state=state, **extras)
        if state == "posted":
            card = posted_card(**extras)
        page = card_page(card, "c", None)
        assert "card_id" not in page
        assert "digest" not in page
        assert token not in page
        assert "4f0c" not in page
        assert result_block(card).find(token) == -1


def test_money_is_exact_and_escaped():
    card = base_card(rows=[
        {"label": "Company", "value": "Stark Manufacturing", "amounts": []},
        {"label": "Total", "value": "123456789.99 USD", "amounts": ["123456789.99"]}])
    assert "123456789.99" in card_page(card, "c", None)
    evil = base_card(rows=[
        {"label": "Company", "value": "<b>Acme</b>", "amounts": []}])
    page = card_page(evil, "c", None)
    assert "<b>Acme</b>" not in page
    assert "&lt;b&gt;Acme&lt;/b&gt;" in page


def test_page_posts_from_its_own_path_with_csrf():
    page = card_page(base_card(), "forged-123", None)
    assert "forged-123" in page
    for part in ["/api/cards/", "/yes", "/no", "/change",
                 "location.pathname", "csrf", "note",
                 "maxlength=\"500\"", "setInterval", "disabled"]:
        assert part in page, part
    assert "<link" not in page and "script src" not in page
    assert "@import" not in page and "https://" not in page
    assert "#3a5a4e" in STYLE and "14px" in STYLE
