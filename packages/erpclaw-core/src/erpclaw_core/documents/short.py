"""The text and HTML forms of one document.

Both are pure of the model and the branding: the same inputs always give
the same bytes. Every value the HTML shows is escaped; the page carries
no external file.
"""
from __future__ import annotations

import html

from ..money import fmt, fmt_qty, fmt_rate, to_decimal
from .branding import Branding
from .model import DocumentModel


def _rate_text(stored: str | None) -> str | None:
    """A stored percent without trailing zeros ("20.00" -> "20"). None stays None."""
    if stored is None:
        return None
    text = stored.strip()
    if "." in text:
        text = text.rstrip("0").rstrip(".")
    return text or "0"


def render_text(model: DocumentModel, branding: Branding) -> str:
    """The document as text, the parts joined by one space. A mark that is
    a sentence keeps its own full stop."""
    parts = [f"{model.title}."]
    if model.mark is not None:
        parts.append(model.mark if model.mark.endswith(".") else f"{model.mark}.")
    parts.append(f"{branding.company_name}.")
    for party in model.parties:
        parts.append(f"{party.label}: {party.name}.")
    for line in model.references:
        parts.append(line)
    if model.currency_line:
        parts.append(f"Amounts in {model.currency}.")
    if model.lines:
        for item in model.lines:
            qty = fmt_qty(to_decimal(item.quantity))
            rate = fmt_rate(to_decimal(item.rate), model.currency)
            amount = fmt(to_decimal(item.amount), model.currency)
            parts.append(f"{qty} x {item.item} @ {rate} = {amount}.")
    if model.table is not None:
        for row in model.table.rows:
            cells = [
                f"{column.title} {row[column.key]}"
                for column in model.table.columns
                if column.key in row
            ]
            parts.append("; ".join(cells) + ".")
    if model.money is not None:
        money = model.money
        parts.append(f"Subtotal {fmt(to_decimal(money.subtotal), model.currency)}.")
        if money.discount is not None:
            parts.append(f"Discount {fmt(to_decimal(money.discount), model.currency)}.")
        for tax in money.taxes:
            if tax.included:
                shown = _rate_text(tax.rate)
                base = fmt(to_decimal(tax.base), money.tax_currency)
                amount = fmt(to_decimal(tax.amount), money.tax_currency)
                if shown is None:
                    parts.append(f"Includes {tax.name} on {base}: {amount}.")
                else:
                    parts.append(f"Includes {tax.name} {shown} % on {base}: {amount}.")
            else:
                parts.append(
                    f"Tax {tax.name} on {fmt(to_decimal(tax.base), money.tax_currency)} = "
                    f"{fmt(to_decimal(tax.amount), money.tax_currency)}."
                )
        parts.append(f"Total {fmt(to_decimal(money.total), model.currency)}.")
        if money.paid is not None:
            parts.append(f"Paid {fmt(to_decimal(money.paid), model.currency)}.")
        if money.given_back is not None:
            parts.append(f"Given back {fmt(to_decimal(money.given_back), model.currency)}.")
        if money.due is not None:
            parts.append(f"Outstanding {fmt(to_decimal(money.due), model.currency)}.")
    if model.link is not None:
        parts.append(f"{model.link.label}: {model.link.url}.")
    if model.closing:
        parts.append(f"Thank you, {branding.company_name}.")
    return " ".join(parts)


def _money_html(model: DocumentModel) -> str:
    esc = html.escape
    money = model.money
    assert money is not None
    out = [f"<p>Subtotal {esc(fmt(to_decimal(money.subtotal), model.currency))}.</p>"]
    if money.discount is not None:
        out.append(f"<p>Discount {esc(fmt(to_decimal(money.discount), model.currency))}.</p>")
    for tax in money.taxes:
        if tax.included:
            shown = _rate_text(tax.rate)
            base = esc(fmt(to_decimal(tax.base), money.tax_currency))
            amount = esc(fmt(to_decimal(tax.amount), money.tax_currency))
            name = esc(tax.name)
            if shown is None:
                out.append(f"<p>Includes {name} on {base}: {amount}.</p>")
            else:
                out.append(f"<p>Includes {name} {esc(shown)} % on {base}: {amount}.</p>")
        else:
            out.append(
                f"<p>Tax {esc(tax.name)} on {esc(fmt(to_decimal(tax.base), money.tax_currency))} = "
                f"{esc(fmt(to_decimal(tax.amount), money.tax_currency))}.</p>"
            )
    out.append(f"<p>Total {esc(fmt(to_decimal(money.total), model.currency))}.</p>")
    if money.paid is not None:
        out.append(f"<p>Paid {esc(fmt(to_decimal(money.paid), model.currency))}.</p>")
    if money.given_back is not None:
        out.append(f"<p>Given back {esc(fmt(to_decimal(money.given_back), model.currency))}.</p>")
    if money.due is not None:
        out.append(f"<p>Outstanding {esc(fmt(to_decimal(money.due), model.currency))}.</p>")
    return "".join(out)


def render_html(model: DocumentModel, branding: Branding) -> str:
    """The document as one self-contained HTML page."""
    esc = html.escape
    head = (
        "<!DOCTYPE html><html><head><meta charset=\"utf-8\">"
        f"<title>{esc(model.title)} {esc(model.number)}</title>"
        "<style>body{font-family:sans-serif;max-width:40em;margin:2em}"
        "table{border-collapse:collapse}td,th{border:1px solid #ccc;padding:.25em .5em}"
        "td.n,th.n{text-align:right}</style></head><body>"
        f"<h1>{esc(model.title)}</h1>"
    )
    body = []
    if model.mark is not None:
        body.append(f"<p>{esc(model.mark)}</p>")
    body.append(f"<p>{esc(branding.company_name)}</p>")
    for party in model.parties:
        body.append(f"<p>{esc(party.label)}: {esc(party.name)}</p>")
    for line in model.references:
        body.append(f"<p>{esc(line)}</p>")
    if model.currency_line:
        body.append(f"<p>Amounts in {esc(model.currency)}.</p>")
    if model.lines:
        rows = []
        for item in model.lines:
            rows.append(
                f"<tr><td>{esc(fmt_qty(to_decimal(item.quantity)))}</td>"
                f"<td>{esc(item.item)}</td>"
                f"<td class=\"n\">{esc(fmt_rate(to_decimal(item.rate), model.currency))}</td>"
                f"<td class=\"n\">{esc(fmt(to_decimal(item.amount), model.currency))}</td></tr>"
            )
        body.append(
            "<table><tr><th>Qty</th><th>Item</th><th class=\"n\">Rate</th>"
            "<th class=\"n\">Amount</th></tr>"
            f"{''.join(rows)}</table>"
        )
    if model.table is not None:
        head_cells = []
        for column in model.table.columns:
            if column.align == "right":
                head_cells.append(f"<th class=\"n\">{esc(column.title)}</th>")
            else:
                head_cells.append(f"<th>{esc(column.title)}</th>")
        row_html = []
        for row in model.table.rows:
            cells = []
            for column in model.table.columns:
                value = esc(row.get(column.key, ""))
                if column.align == "right":
                    cells.append(f"<td class=\"n\">{value}</td>")
                else:
                    cells.append(f"<td>{value}</td>")
            row_html.append(f"<tr>{''.join(cells)}</tr>")
        body.append(f"<table><tr>{''.join(head_cells)}</tr>{''.join(row_html)}</table>")
    if model.money is not None:
        body.append(_money_html(model))
    if model.link is not None:
        body.append(
            f"<p>{esc(model.link.label)}: "
            f"<a href=\"{esc(model.link.url)}\">{esc(model.link.url)}</a>.</p>"
        )
    if model.closing:
        body.append(f"<p>Thank you, {esc(branding.company_name)}.</p>")
    return head + "".join(body) + "</body></html>"
