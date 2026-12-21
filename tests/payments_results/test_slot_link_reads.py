"""Invoice pay links, import refusals and books amounts through the app contract."""
from __future__ import annotations

import ast
import json
from collections import Counter
from decimal import Decimal
from pathlib import Path

import pytest
from sqlalchemy import select

from erpclaw_core import door, models, plugins, setup, uploads
from erpclaw_core.common import Refusal, company_ctx, new_id
from erpclaw_core.payment_link import link_for
from erpclaw_move_in.open_items import ImportOpenInvoices, commit_import_open_invoices
from erpclaw_plugin_kit import check_imports
from erpclaw_plugin_kit.target import Target
from erpclaw_sales.tables import invoice

from results_support import plant_link, stage  # noqa: F401
from test_results_card_foreign import _fee_entries, _gbp_card


def _approve(engine, owner, action, fields):
    card = door.act(engine, action, fields, owner)
    assert card["kind"] == "card", card
    posted = door.approve(engine, card["card_id"], card["digest"], owner)
    assert posted["kind"] == "posted", posted
    return card, posted


@pytest.mark.postgres_only("more than one company in one books file")
def test_invoice_mail_and_document_keep_the_made_link(engine):
    owner = door.person(engine)
    _, posted = _approve(engine, owner, "create_invoice", {
        "customer": "Hooli", "items": [{"item": "Copper Wire", "quantity": "2"}]})
    number = posted["data"]["number"]
    link_id = plant_link(engine, "stripe", number, "Hooli", posted["data"]["total"], state="made")
    url = f"https://pay.example/{link_id[:8]}"
    with engine.connect() as conn:
        invoice_id = conn.execute(select(invoice.c.id).where(invoice.c.number == number)).scalar_one()

    card, _ = _approve(engine, owner, "email_invoice", {"invoice": number})
    rows = {row["label"]: row["value"] for row in card["rows"]}
    assert url in rows["Pay link"]
    with engine.connect() as conn:
        body = conn.execute(select(models.outbox.c.body).where(
            models.outbox.c.subject.like(f"%{number}%"))).scalar_one()
    assert body.endswith(f"\nPay online: {url}"), body
    document = door.act(engine, "get_invoice_document", {"invoice": number, "format": "html"}, owner)
    assert document["data"]["pay_link"] == {"provider": "stripe", "url": url}
    assert url in document["data"]["html"]

    with engine.connect() as conn:
        assert link_for(company_ctx(conn), new_id()) is None

    with engine.begin() as conn:
        plugins.disable_plugin(conn, "payments")
    document = door.act(engine, "get_invoice_document", {"invoice": number}, owner)
    assert "pay_link" not in document["data"]
    assert url not in document["text"]

    with engine.connect() as conn:
        own_company = company_ctx(conn).company_id
    setup.create_company(engine, "Other Books")
    with engine.begin() as conn:
        plugins.enable_plugin(conn, "payments")
    with engine.connect() as conn:
        assert link_for(company_ctx(conn, company_id=own_company), invoice_id)["url"] == url
        assert link_for(company_ctx(conn, company_name="Other Books"), invoice_id) is None


def test_near_customer_refusal_keeps_its_words_at_preview_and_commit(engine):
    owner = door.person(engine)
    _approve(engine, owner, "add_customer", {"name": "Brown & Co"})
    fields = {"file": "near.csv", "column_map": {
        "Cust": "customer", "Old": "old_number", "Orig": "original_date",
        "Due": "due_date", "Amt": "open_amount"}}
    with engine.begin() as conn:
        uploads.hold(company_ctx(conn, actor=owner["name"]), owner["name"], "near.csv",
                     b"Cust,Old,Orig,Due,Amt\nBrowne Ltd,OLD-1,2025-12-10,2026-01-09,120.00\n")
    preview = door.act(engine, "import_movein_open_invoices", fields, owner)
    words = ("Row 2: Browne Ltd is not a customer's name, but it is near Brown & Co. "
             "Is it Brown & Co, or a new customer?")
    assert (preview["kind"], preview["code"], preview["text"]) == ("refusal", "party_near_match", words)
    with pytest.raises(Refusal) as caught:
        with engine.begin() as conn:
            commit_import_open_invoices(
                company_ctx(conn, actor=owner["name"]), ImportOpenInvoices(**fields), new_id())
    assert (caught.value.code, caught.value.message) == ("party_near_match", words)


def test_foreign_payment_card_and_fee_agree_with_currency_service(stage, monkeypatch):
    engine, owner = stage
    card = _gbp_card(engine, owner, monkeypatch)
    posted = door.approve(engine, card["card_id"], card["digest"], owner)
    assert posted["kind"] == "posted", posted
    fee = next(line for line in _fee_entries(engine) if line["number"] == "6310")
    with engine.connect() as conn:
        ctx = company_ctx(conn)
        stored_card = conn.execute(select(models.approval.c.card_json).where(
            models.approval.c.id == card["card_id"])).scalar_one()
        rate = format(fee["rate"], "f")
        total, fee_books = (
            plugins.call_service(ctx, "sales", "currency.convert", {
                "amount": {"value": amount, "currency": fee["currency"]},
                "rate": rate, "currency": ctx.currency,
            })["value"]["value"]
            for amount in ("1000.00", "30.00")
        )
    assert rate.rstrip("0") == "1.25"
    assert json.loads(stored_card)["needs"]["amount"] == total == "1250.00"
    assert fee["functional_debit"] == Decimal(fee_books) == Decimal("37.50")


# The reads left in place: two payments reads of the sales payment table.
_TABLE_READS = Counter({
    ("posting_undone.py", "table 'sales_payment' is outside the core and this app's tables"): 1,
    ("results.py", "table 'sales_payment' is outside the core and this app's tables"): 1,
})


@pytest.mark.parametrize("name", ["move_in", "payments"])
def test_import_and_payment_sources_use_published_helpers(name):
    plugins.load_plugins()
    package = Path(__file__).resolve().parents[2] / "plugins" / f"erpclaw-{name.replace('_', '-')}"
    package = package / "src" / f"erpclaw_{name}"
    found = Counter()
    for line in check_imports.run(Target(plugins.REGISTRY.plugins[name], package=package), None):
        path, _, problem = line.split(":", 2)
        found[path, problem.strip()] += 1
    copies = {"_token", "_hash", "_to_books"} if name == "payments" else {"_token"}
    for source in sorted(package.rglob("*.py")):
        for node in ast.walk(ast.parse(source.read_text(encoding="utf-8"))):
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name in copies:
                found[source.name, f"local {node.name}"] += 1
    allowed = _TABLE_READS if name == "payments" else Counter()
    assert not found - allowed, sorted((found - allowed).elements())


_MANUFACTURING = (Path(__file__).resolve().parents[2] / "plugins" / "erpclaw-manufacturing" / "src"
                  / "erpclaw_manufacturing")
_MANUFACTURING_READ = ("numbers.py", "contracts/bom.py", "contracts/work_order.py", "contracts/kit.py")
# A local copy that is right where it is, with the reason.
_MANUFACTURING_COPIES = {
    ("contracts/kit.py", "_token"):
        "the one token builder of the kit and work order cards: it fixes the JSON text of a card and its sorted "
        "rows, which core's state_token takes as given parts and does not build; work_order.py imports it",
}


def test_manufacturing_sources_hold_no_unnamed_local_copy():
    found = set()
    for name in _MANUFACTURING_READ:
        for node in ast.walk(ast.parse((_MANUFACTURING / name).read_text(encoding="utf-8"))):
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name == "_token":
                found.add((name, node.name))
    assert found == set(_MANUFACTURING_COPIES), sorted(found ^ set(_MANUFACTURING_COPIES))


# contracts/bom.py is not read here: it matches a warehouse through core's private masters._match.
@pytest.mark.parametrize("name", ["numbers.py", "contracts/work_order.py", "contracts/kit.py"])
def test_manufacturing_sources_use_no_private_core_name(name):
    tree = ast.parse((_MANUFACTURING / name).read_text(encoding="utf-8"))
    findings = []
    core_names = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom) and (node.module or "").startswith("erpclaw_core"):
            for alias in node.names:
                core_names.add(alias.asname or alias.name)
                if alias.name.startswith("_"):
                    findings.append(f"{name}:{node.lineno}: private core name {alias.name}")
        elif isinstance(node, ast.Import):
            for alias in node.names:
                if alias.name.startswith("erpclaw_core"):
                    core_names.add(alias.asname or alias.name.split(".")[0])
    for node in ast.walk(tree):  # after every import is known, also the ones inside a function
        if isinstance(node, ast.Attribute) and node.attr.startswith("_"):
            root = node
            while isinstance(root.value, ast.Attribute):
                root = root.value
            if isinstance(root.value, ast.Name) and root.value.id in core_names:
                findings.append(f"{name}:{node.lineno}: private core name .{node.attr}")
    assert not findings, "\n".join(findings)


def test_manufacturing_numbers_use_the_shared_models():
    tree = ast.parse((_MANUFACTURING / "numbers.py").read_text(encoding="utf-8"))
    shared = {
        alias.name
        for node in ast.walk(tree)
        if isinstance(node, ast.ImportFrom) and (node.module or "").endswith("voucher_numbers")
        for alias in node.names
    }
    assert {"VoucherPair", "VoucherNumbersIn", "VoucherNumber", "VoucherPosting",
            "VoucherNumbersOut"} <= shared, shared
