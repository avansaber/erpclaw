"""The sales document reads: an invoice reads the same through the declared read as through the document
model, an unknown number offers the fitting documents, the invoice state read answers by id, a sent rate over
the currency bound is refused on the invoice and the payment card alike, and a card approved twice over still
supersedes. The static check scans the three sales apps for contract breaks.
"""
from __future__ import annotations

import ast
import json
import sys
from datetime import date
from decimal import Decimal
from pathlib import Path

import pytest
from sqlalchemy import select

from erpclaw_core import approvals
from erpclaw_core import models as m
from erpclaw_core.common import Refusal, new_id
from erpclaw_core.plugins import REGISTRY, call_service
from erpclaw_currency.rates import RATE_TOO_LARGE
from erpclaw_currency.tables import currency_rate
from erpclaw_sales.service import _normalize_sent_rate
from erpclaw_sales_documents.documents import get_estimate_model, get_invoice_model
from erpclaw_sales_documents.order_documents import (DeliveryNoteDocument,
                                                     SalesOrderDocument,
                                                     get_delivery_note_document,
                                                     get_sales_order_document)
from erpclaw_sales_quotes.service import check_open, invoice_number

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "sales_stock"))
from sales_books import Books  # noqa: E402

ROOT = Path(__file__).resolve().parents[2]
APPS = (ROOT / "plugins/erpclaw-sales/src/erpclaw_sales",
        ROOT / "plugins/erpclaw-sales-documents/src/erpclaw_sales_documents",
        ROOT / "plugins/erpclaw-sales-quotes/src/erpclaw_sales_quotes")

FORBIDDEN = (
    "REGISTRY",
    "enabled_plugins",
    "def _token",
    "def _upper",
    "def _display(",
    "def _display_day",
    "_MONTHS =",
    "masters._match",
    "masters._near",
    "masters._norm",
    "units._company_units",
    "_inline_refs",
    "_Changed",
    "payables._supplier",
    "payables._authorize",
    "_row_digest",
    "approval_scope._",
    'metadata.tables.get("sales_',
    'metadata.tables.get("tax',
    'metadata.tables.get("currency_rate")',
    'metadata.tables["stock_',
    'metadata.tables["sales_',
    "metadata.tables.get('sales_",
    "metadata.tables.get('tax",
    "metadata.tables.get('currency_rate')",
    "metadata.tables['stock_",
    "metadata.tables['sales_",
    "metadata.tables['tax",
    "metadata.tables['currency_rate']",
    'metadata.tables["tax',
    'metadata.tables["currency_rate"]',
    "metadata.tables.get(",
    "metadata.tables[",
)


def _books(engine) -> Books:
    b = Books(engine, "Document Reads Co")
    b.warehouse("Main Warehouse", b.stock_account("1131", "Raw Materials"), default=True)
    b.customer("Acme Corporation")
    b.item("Widget", "20.00")
    b.receive("Widget", "Main Warehouse", "100", "10.00", date(2026, 1, 1))
    return b


def _invoice(b: Books, quantity: str = "5") -> str:
    _, out = b.run("create_invoice", customer="Acme Corporation",
                   items=[{"item": "Widget", "quantity": quantity}])
    assert out.status == "committed", out.text
    return out.data["number"]


def _private_core_imports(source: str) -> list[str]:
    """Every private name imported from core, as module.name, however the import statement is laid out."""
    found = []
    for node in ast.walk(ast.parse(source)):
        if isinstance(node, ast.ImportFrom):
            names = [f"{node.module}.{alias.name}" for alias in node.names] if node.module else []
        elif isinstance(node, ast.Import):
            names = [alias.name for alias in node.names]
        else:
            continue
        found += [name for name in names if name.split(".")[0] == "erpclaw_core"
                  and any(part.startswith("_") for part in name.split(".")[1:])]
    return found


@pytest.mark.parametrize("source, found", [
    ("from erpclaw_core.common import _hidden\n", ["erpclaw_core.common._hidden"]),
    ("from erpclaw_core.common import (Refusal,\n                                 _hidden)\n",
     ["erpclaw_core.common._hidden"]),
    ("def late():\n    from erpclaw_core.masters import \\\n        _match as match\n",
     ["erpclaw_core.masters._match"]),
    ("from erpclaw_core import (models,\n                          _hidden)\n", ["erpclaw_core._hidden"]),
    ("import erpclaw_core._hidden\n", ["erpclaw_core._hidden"]),
    ("from erpclaw_core.common import (Refusal,\n                                 new_id)\n", []),
])
def test_the_private_import_check_reads_whole_statements(source, found):
    assert _private_core_imports(source) == found


def test_the_apps_use_only_the_declared_services():
    hits = []
    for folder in APPS:
        for path in sorted(folder.rglob("*.py")):
            text = path.read_text()
            for needle in FORBIDDEN:
                if needle in text:
                    hits.append(f"{path.relative_to(ROOT)}: {needle}")
            for name in _private_core_imports(text):
                hits.append(f"{path.relative_to(ROOT)}: private import {name}")
    assert hits == []
    sent = [str(p.relative_to(ROOT)) for folder in APPS for p in folder.rglob("*.py")
            if "def _normalize_sent_rate" in p.read_text()]
    assert sent == ["plugins/erpclaw-sales/src/erpclaw_sales/service.py"]
    convert = [str(p.relative_to(ROOT)) for folder in APPS for p in folder.rglob("*.py")
               if "def convert_to_books" in p.read_text()]
    assert convert == ["plugins/erpclaw-sales/src/erpclaw_sales/service.py"]


def test_a_document_reads_the_same_as_before(engine):
    b = _books(engine)
    number = _invoice(b)  # 5 Widgets at 20.00
    with b.engine.connect() as conn:
        ctx = b.ctx(conn)
        payload = call_service(ctx, "sales_documents", "sales.invoice_document", {"number": number})
        model = get_invoice_model(ctx, number)
    assert payload["found"] is True
    assert (payload["number"], payload["total"], payload["customer_id"]) == \
        (model["number"], format(model["total"], "f"), b.ids["Acme Corporation"])
    assert [(ln["quantity"], ln["rate"], ln["amount"]) for ln in payload["lines"]] == \
        [(format(ln["quantity"], "f"), format(ln["rate"], "f"), format(ln["amount"], "f"))
         for ln in model["lines"]]
    # the figures the document has always shown, pinned rather than echoed from the payload
    assert model["title"] == "Invoice"
    assert model["customer_name"] == "Acme Corporation"
    assert format(model["total"], "f") == "100.00"
    assert format(model["paid"], "f") == payload["paid"] == "0.00"
    assert format(model["outstanding"], "f") == "100.00"
    assert [(ln["item"], format(ln["quantity"], "f"), format(ln["rate"], "f"), format(ln["amount"], "f"))
            for ln in model["lines"]] == [("Widget", "5", "20.00", "100.00")]
    assert model["order"] is None
    assert model["taxes"] == []
    # a standing payment moves paid and outstanding on the document
    _, paid = b.run("record_payment", customer="Acme Corporation", amount="40.00", invoice=number)
    assert paid.status == "committed", paid.text
    with b.engine.connect() as conn:
        model = get_invoice_model(b.ctx(conn), number)
    assert format(model["paid"], "f") == "40.00"
    assert format(model["outstanding"], "f") == "60.00"
    # an unknown number offers the fitting documents through the read, and the model refuses with them
    with b.engine.connect() as conn:
        ctx = b.ctx(conn)
        missing = call_service(ctx, "sales_documents", "sales.invoice_document", {"number": "INV-2026-00999"})
        assert missing["found"] is False
        assert [row["number"] for row in missing["choices"]] == [number]
        with pytest.raises(Refusal) as caught:
            get_invoice_model(ctx, "INV-2026-00999")
    assert caught.value.code == "invoice_unknown"
    assert number in caught.value.options


def test_a_taxed_document_reads_its_stored_tax(engine):
    """A taxed invoice's document model carries the stored tax row through the reads: its base, amount,
    included flag and rate, with the lines plus the tax making the total."""
    b = _books(engine)
    _, tax = b.run("add_tax_rate", name="VAT", kind="sale", rate="20")
    assert tax.status == "committed", tax.text
    _, made = b.run("create_invoice", customer="Acme Corporation",
                    items=[{"item": "Widget", "quantity": "5", "taxes": ["VAT"]}])
    assert made.status == "committed", made.text
    with b.engine.connect() as conn:
        model = get_invoice_model(b.ctx(conn), made.data["number"])
    assert model["taxes"] == [{"name": "VAT", "base": Decimal("100.00"), "amount": Decimal("20.00"),
                               "included": False, "rate": "20"}]
    assert format(model["subtotal"], "f") == "100.00"
    assert format(model["total"], "f") == "120.00"
    assert format(model["outstanding"], "f") == "120.00"
    assert format(model["subtotal"] + model["taxes"][0]["amount"], "f") == format(model["total"], "f")


def test_the_other_document_routes_read_the_same(engine):
    b = _books(engine)
    # draft and cancelled invoices keep their titles
    _, draft = b.run("create_invoice", customer="Acme Corporation",
                     items=[{"item": "Widget", "quantity": "1"}], submit=False)
    assert draft.status == "committed", draft.text
    _, gone = b.run("create_invoice", customer="Acme Corporation",
                    items=[{"item": "Widget", "quantity": "1"}])
    assert gone.status == "committed", gone.text
    _, cancelled = b.run("cancel_invoice", invoice=gone.data["number"])
    assert cancelled.status == "committed", cancelled.text
    # a credit note names the invoice it credits and stands paid in full
    kept = _invoice(b, "2")
    _, credited = b.run("create_credit_note", invoice=kept, everything=True)
    assert credited.status == "committed", credited.text
    # an estimate's document carries its billing facts and no paid figure
    _, estimate = b.run("create_estimate", customer="Acme Corporation",
                        items=[{"item": "Widget", "quantity": "3"}])
    assert estimate.status == "committed", estimate.text
    # an order, its delivery, and the invoice made from the order
    _, so = b.run("create_sales_order", customer="Acme Corporation",
                  items=[{"item": "Widget", "quantity": "2"}], delivery_date="2026-12-01")
    assert so.status == "committed", so.text
    order_number = so.data["number"]
    _, delivered = b.run("deliver_order", order=order_number)
    assert delivered.status == "committed", delivered.text
    _, from_order = b.run("create_invoice", customer="Acme Corporation", order=order_number)
    assert from_order.status == "committed", from_order.text
    with b.engine.connect() as conn:
        ctx = b.ctx(conn)
        assert get_invoice_model(ctx, draft.data["number"])["title"] == "Draft Invoice"
        assert get_invoice_model(ctx, gone.data["number"])["title"] == "Cancelled Invoice"
        note = get_invoice_model(ctx, credited.data["number"])
        order_doc = get_sales_order_document(ctx, SalesOrderDocument(order=order_number))
        delivery_doc = get_delivery_note_document(
            ctx, DeliveryNoteDocument(delivery=delivered.data["number"]))
        quote = get_estimate_model(ctx, estimate.data["number"])
        billed = get_invoice_model(ctx, from_order.data["number"])
        with pytest.raises(Refusal) as caught_order:
            get_sales_order_document(ctx, SalesOrderDocument(order="SO-2026-00999"))
        with pytest.raises(Refusal) as caught_delivery:
            get_delivery_note_document(ctx, DeliveryNoteDocument(delivery="DN-2026-00999"))
    assert (note["kind"], note["title"], note["original_invoice"]) == ("credit_note", "Credit Note", kept)
    assert format(note["total"], "f") == format(note["paid"], "f") == "40.00"
    assert format(note["outstanding"], "f") == "0.00"
    assert (quote["kind"], quote["title"], quote["paid"]) == ("estimate", "Quote", None)
    assert format(quote["total"], "f") == "60.00"
    assert quote["customer_name"] == "Acme Corporation"
    assert order_doc.data["number"] == order_number
    assert order_doc.data["total"] == "40.00"
    assert order_doc.data["lines"] == [{"line": 1, "item": "Widget", "quantity": "2",
                                        "rate": "20.00", "amount": "40.00"}]
    assert delivery_doc.data["number"] == delivered.data["number"]
    assert delivery_doc.data["order"] == order_number
    assert delivery_doc.data["lines"] == [{"line": 1, "item": "Widget", "quantity": "2"}]
    assert billed["order"] == order_number
    assert caught_order.value.code == "order_unknown"
    assert caught_delivery.value.code == "delivery_unknown"
    assert caught_delivery.value.args[0] == "No delivery note DN-2026-00999 in these books."


def test_invoice_state_answers_by_id(engine):
    b = _books(engine)
    number = _invoice(b)
    with b.engine.connect() as conn:
        ctx = b.ctx(conn)
        payload = call_service(ctx, "sales_documents", "sales.invoice_document", {"number": number})
        by_id = call_service(ctx, "sales_quotes", "sales.invoice_state", {"invoice_id": payload["id"]})
        assert by_id["number"] == number
        with pytest.raises(Refusal) as caught:
            call_service(ctx, "sales_quotes", "sales.invoice_state", {"invoice_id": "no-such-invoice"})
    assert caught.value.code == "invoice_unknown"


def test_paid_keeps_the_invoice_currency_scale(engine):
    """The books are in a two-place currency and the invoice in a three-place one: paid keeps
    the third place, exactly as the stored payments sum."""
    b = _books(engine)
    _, made = b.run("create_invoice", customer="Acme Corporation",
                    items=[{"item": "Widget", "quantity": "1", "rate": "20"}], currency="BHD", rate="1.5")
    assert made.status == "committed", made.text
    _, paid = b.run("record_payment", customer="Acme Corporation", amount="10.005",
                    invoice=made.data["number"], currency="BHD", rate="1.5")
    assert paid.status == "committed", paid.text
    with b.engine.connect() as conn:
        ctx = b.ctx(conn)
        payload = call_service(ctx, "sales_documents", "sales.invoice_document",
                               {"number": made.data["number"]})
        model = get_invoice_model(ctx, made.data["number"])
    assert payload["paid"] == "10.005"
    assert model["paid"] == Decimal("10.005")


def test_quote_invoice_number_fallbacks(engine):
    """A quote's stored invoice link names the issued invoice: by id, by exact number, and by the
    legacy letter-case spelling; a miss or the sales app off keeps the stored text."""
    b = _books(engine)
    number = _invoice(b)
    est = {"status": "ordered", "converted_invoice_id": number.lower(),
           "number": "EST-2026-00001", "valid_till": date(2027, 1, 1)}
    with b.engine.connect() as conn:
        ctx = b.ctx(conn)
        assert invoice_number(ctx, number) == number
        assert invoice_number(ctx, number.lower()) == number
        assert invoice_number(ctx, f" {number.lower()} ") == number
        assert invoice_number(ctx, "INV-2099-99999") == "INV-2099-99999"
        with pytest.raises(Refusal) as caught:
            check_open(ctx, est)
    assert caught.value.code == "estimate_ordered"
    assert caught.value.args[0] == f"Already converted to {number}."
    with b.engine.begin() as conn:
        conn.execute(m.plugin_install.update().where(
            m.plugin_install.c.name == "sales").values(status="disabled"))
    with b.engine.connect() as conn:
        ctx = b.ctx(conn)
        assert invoice_number(ctx, number) == number
        assert invoice_number(ctx, number.lower()) == number.lower()
        with pytest.raises(Refusal) as caught_off:
            check_open(ctx, est)
    assert caught_off.value.args[0] == f"Already converted to {number.lower()}."


def test_a_huge_sent_rate_is_refused_in_sales(engine):
    with pytest.raises(Refusal) as caught:
        _normalize_sent_rate("9999999999999999")
    assert caught.value.code == "rate_too_large"
    assert caught.value.data["field"] == "rate"
    assert caught.value.args[0] == RATE_TOO_LARGE
    # an oversized negative rate meets the same bound, before any spelling is built
    for raw in ("-9999999999999999", "-1E+20"):
        with pytest.raises(Refusal) as caught_negative:
            _normalize_sent_rate(raw)
        assert caught_negative.value.code == "rate_too_large"
        assert caught_negative.value.data["field"] == "rate"
        assert caught_negative.value.args[0] == RATE_TOO_LARGE
    # zero and an ordinary negative rate keep the plain rate refusal
    for raw in ("0", "-5"):
        with pytest.raises(Refusal) as caught_bad:
            _normalize_sent_rate(raw)
        assert caught_bad.value.code == "bad_rate"
        assert caught_bad.value.data["field"] == "rate"
    assert _normalize_sent_rate("999999999999999") == "999999999999999"
    b = _books(engine)
    with pytest.raises(Refusal) as caught_invoice:
        approvals.propose(b.engine, REGISTRY.contracts["create_invoice"],
                          {"customer": "Acme Corporation",
                           "items": [{"item": "Widget", "quantity": "1"}],
                           "currency": "EUR", "rate": "9999999999999999"}, company_id=b.company)
    assert caught_invoice.value.code == "rate_too_large"
    # a payment caller refuses the same spelling the same way
    _, made = b.run("create_invoice", customer="Acme Corporation",
                    items=[{"item": "Widget", "quantity": "1", "rate": "20"}], currency="EUR", rate="1.10")
    assert made.status == "committed", made.text
    with pytest.raises(Refusal) as caught_payment:
        approvals.propose(b.engine, REGISTRY.contracts["record_payment"],
                          {"customer": "Acme Corporation", "amount": "10.00",
                           "invoice": made.data["number"], "currency": "EUR",
                           "rate": "9999999999999999"}, company_id=b.company)
    assert caught_payment.value.code == "rate_too_large"


def _rate_keys(engine, card) -> set:
    with engine.connect() as conn:
        stored = conn.execute(select(m.approval.c.read_set_json).where(
            m.approval.c.id == card.approval_id)).scalar_one()
    return {key for table, key, _digest in json.loads(stored) if table == "currency_rate"}


def test_a_superseded_card_still_supersedes(engine):
    """A foreign invoice card binds the stored rate row it priced from, whether it took that rate or
    carries a rate of its own: moving the row between the preview and the approval supersedes both.
    The custom card binds no rate row itself; it is superseded because its warning names the stored
    rate, which moved. Saying Yes to the card made again for the same request commits at the custom
    rate with the total the first card showed."""
    b = _books(engine)
    with b.engine.connect() as conn:
        today = b.ctx(conn).today
    with b.engine.begin() as conn:
        conn.execute(currency_rate.insert().values(
            id=new_id(), company_id=b.company, currency="EUR", rate_date=today, rate=Decimal("1.25")))
    with b.engine.connect() as conn:
        row_id = conn.execute(select(currency_rate.c.id).where(
            currency_rate.c.company_id == b.company,
            currency_rate.c.currency == "EUR")).scalar_one()
    card = approvals.propose(b.engine, REGISTRY.contracts["create_invoice"],
                             {"customer": "Acme Corporation",
                              "items": [{"item": "Widget", "quantity": "2", "rate": "20"}],
                              "currency": "EUR"},
                             company_id=b.company)
    assert _rate_keys(b.engine, card) == {row_id}
    custom = approvals.propose(b.engine, REGISTRY.contracts["create_invoice"],
                               {"customer": "Acme Corporation",
                                "items": [{"item": "Widget", "quantity": "2", "rate": "20"}],
                                "currency": "EUR", "rate": "1.10"},
                               company_id=b.company)
    assert _rate_keys(b.engine, custom) == set()
    with b.engine.begin() as conn:
        conn.execute(currency_rate.update().where(
            currency_rate.c.id == row_id).values(rate=Decimal("1.50")))
    moved = approvals.approve(b.engine, card.approval_id, card.digest)
    assert moved.status == "superseded", moved
    ended = approvals.approve(b.engine, custom.approval_id, custom.digest)
    assert ended.status == "superseded", ended
    assert ended.approval_id != custom.approval_id
    assert _rate_keys(b.engine, ended) == set()
    total = [line for line in custom.card["lines"] if line[0] == "Total"]
    assert total == [["Total", "40.00 EUR = 44.00 USD"]]
    assert [line for line in ended.card["lines"] if line[0] == "Total"] == total
    assert ["Rate", "1 EUR = 1.1 USD (custom)"] in ended.card["lines"]
    committed = approvals.approve(b.engine, ended.approval_id, ended.digest)
    assert committed.status == "committed", committed
    with b.engine.connect() as conn:
        model = get_invoice_model(b.ctx(conn), committed.data["number"])
    assert model["currency"] == "EUR" and format(model["total"], "f") == "40.00"
    assert {"44.00"} <= {a["value"] for a in committed.amounts}
