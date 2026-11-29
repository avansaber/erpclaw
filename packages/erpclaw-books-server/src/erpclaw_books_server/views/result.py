"""The block under the card after an answer."""
from __future__ import annotations

import html


def _esc(value) -> str:
    return html.escape(str(value if value is not None else ""), quote=True)


def _ledger_table(ledger) -> str:
    rows: list[str] = []
    for posting in ledger or []:
        if not isinstance(posting, dict):
            continue
        for line in posting.get("lines") or []:
            if not isinstance(line, dict):
                continue
            account = _esc(line.get("account") or "")
            name = _esc(line.get("name") or "")
            label = f"{account} {name}".strip() if name else account
            party = line.get("party")
            if party:
                label = f"{label} ({_esc(party)})" if label else f"({_esc(party)})"
            amount = _esc(line.get("amount") or "")
            if line.get("side") == "debit":
                rows.append(f"<tr><td>{label}</td><td>{amount}</td><td></td></tr>")
            else:
                rows.append(f"<tr><td>{label}</td><td></td><td>{amount}</td></tr>")
    if not rows:
        return "<p>Nothing was posted.</p>"
    return ("<h3>New ledger rows</h3>"
            "<table><tr><th>Account</th><th>Debit</th><th>Credit</th></tr>"
            + "".join(rows) + "</table>")


def result_block(card: dict) -> str:
    """The block under the card after an answer.

    After ``posted``: the door text, the document number when present,
    then the ledger table. After any other answered state: the matching
    line and no table. While the card waits: empty.
    """
    state = card.get("state") if isinstance(card, dict) else None
    if state == "posted":
        text = _esc(card.get("text") or "")
        data = card.get("data") if isinstance(card.get("data"), dict) else {}
        number = data.get("number")
        parts = [f"<div class=\"result\"><p>{text}</p>"]
        if number:
            parts.append(f"<p>{_esc(number)}</p>")
        parts.append(_ledger_table(card.get("ledger")))
        parts.append("</div>")
        return "".join(parts)
    if state == "declined":
        return "<div class=\"result\"><p>You said no. Nothing was saved.</p></div>"
    if state == "change_asked":
        note = _esc(card.get("note") or "")
        return ("<div class=\"result\"><p>You asked for a change. "
                f"Nothing was saved.</p><p class=\"note-text\">{note}</p></div>")
    if state == "too_old":
        return "<div class=\"result\"><p>This card is too old. Ask again in the chat.</p></div>"
    if state == "replaced":
        return "<div class=\"result\"><p>A newer card replaced this one.</p></div>"
    if state == "stopped":
        return "<div class=\"result\"><p>The chat stopped this card. Nothing was saved.</p></div>"
    if state == "refused":
        return f"<div class=\"result\"><p>{_esc(card.get('text') or '')}</p></div>"
    return ""
