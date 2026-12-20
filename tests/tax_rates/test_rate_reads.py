"""Tax service callers, tax check labels and US setup across the app boundary."""
from __future__ import annotations

import re
from dataclasses import replace
from decimal import Decimal
from pathlib import Path

import pytest
from sqlalchemy import event, select

from conftest import IS_SQLITE_RUN, drop_everything, empty_books
from erpclaw_core import approvals, db, door, models, setup
from erpclaw_core.approval_scope import running_app
from erpclaw_core.common import Refusal, company_ctx
from erpclaw_core.contracts import Card, Input, Preview, Result, WriteContract
from erpclaw_core.plugins import REGISTRY, call_service, disable_plugin
from erpclaw_plugin_kit.check_imports import run as check_surface
from erpclaw_plugin_kit.target import Target
from erpclaw_purchases.tables import purchase_bill, purchase_bill_line
from erpclaw_sales.tables import invoice, invoice_line
from erpclaw_tax.tables_lines import tax_line, tax_line_tax
from erpclaw_tax.tables_rates import tax_rate
from erpclaw_usa import seed as usa_seed
from service_plugins import install
from test_plugins import plug
from test_usa_seed import _seed

TODAY = "2026-11-15"
CALLER = "tax_caller"


def _approve(engine, action, **fields):
    owner = door.person(engine)
    card = door.act(engine, action, fields, owner)
    assert card["kind"] == "card", card
    result = door.approve(engine, card["card_id"], card["digest"], owner)
    assert result["kind"] == "posted", result
    return result["data"]


class TaxWriteInput(Input):
    fields: dict


def _tax_writer(engine, monkeypatch, service, *, company=None):
    def preview(ctx, inp):
        return Preview(Card("Write tax data", [], []), "draft")

    def commit(ctx, inp, key):
        return Result("Wrote tax data.", call_service(ctx, CALLER, service, inp.fields))

    contract = WriteContract("write_tax_data", CALLER, "write", "Write tax data.", TaxWriteInput,
                             preview=preview, commit=commit, find_by_operation_key=lambda ctx, key: None,
                             read_set=lambda ctx, inp: [], moves_money=False)
    install(monkeypatch, engine, plug(CALLER, contracts=[contract], depends={"tax": ">=0.0.1"}, uses=[service]))

    def write(fields, *, refusal=None):
        card = approvals.propose(engine, REGISTRY.contracts[contract.name], {"fields": fields}, company_id=company)
        out = approvals.approve(engine, card.approval_id, card.digest)
        if refusal is not None:
            assert out.status == "refused", out
            assert out.data["code"] == refusal
            return out.text
        assert out.status == "committed", out
        return out.data

    return write


def _id(engine, table, **fields):
    with engine.connect() as conn:
        return conn.execute(select(table.c.id).where(
            table.c.company_id == company_ctx(conn).company_id,
            *(table.c[name] == value for name, value in fields.items()))).scalar_one()


def _tax_rows(engine, voucher_id, line_id):
    with engine.connect() as conn:
        return (
            conn.execute(select(tax_line.c.id).where(tax_line.c.voucher_id == voucher_id)).scalars().all(),
            conn.execute(select(tax_line_tax.c.id).where(
                tax_line_tax.c.owner_line_id == line_id)).scalars().all(),
        )


def _documents(engine, *, foreign=False):
    _approve(engine, "add_tax_rate", name="Trade Tax", kind="both", rate="20")
    _approve(engine, "add_supplier", name="City Power")
    fields = {"currency": "EUR", "rate": "1.1"} if foreign else {"submit": False}
    sold = _approve(engine, "create_invoice", customer="Hooli", **fields,
                    items=[{"item": "Copper Wire", "quantity": "1", "rate": "270.00", "taxes": ["Trade Tax"]}])
    bought = _approve(engine, "record_bill", supplier="City Power", **fields,
                      date="2026-11-10", due_date="2026-12-10",
                      lines=[{"account": "Electricity", "amount": "100.00", "taxes": ["Trade Tax"]}])
    return sold["number"], bought["number"]


def test_remove_unposted_accepts_line_ids_and_removes_the_links(base_books, monkeypatch):
    """Test 4: the owning apps validate supplied IDs. Omission still supports existing callers."""
    monkeypatch.setenv("ERPCLAW_TODAY", TODAY)
    sold, bought = _documents(base_books)
    sid = _id(base_books, invoice, number=sold)
    bid = _id(base_books, purchase_bill, number=bought)
    sl = _id(base_books, invoice_line, invoice_id=sid)
    bl = _id(base_books, purchase_bill_line, bill_id=bid)
    other = _approve(base_books, "create_invoice", customer="Hooli", submit=False,
                     items=[{"item": "Copper Wire", "quantity": "1", "rate": "270.00", "taxes": ["Trade Tax"]}])
    other_id = _id(base_books, invoice, number=other["number"])
    other_line = _id(base_books, invoice_line, invoice_id=other_id)
    sold_tax = _tax_rows(base_books, sid, sl)
    other_tax = _tax_rows(base_books, other_id, other_line)
    bill_tax = _tax_rows(base_books, bid, bl)
    for rows in (sold_tax, other_tax, bill_tax):
        assert tuple(map(len, rows)) == (2, 1)

    remove = _tax_writer(base_books, monkeypatch, "tax.remove_unposted")
    voucher = {"voucher_type": "sales_invoice", "voucher_id": sid}
    bill = {"voucher_type": "supplier_bill", "voucher_id": bid}
    partner_reads = []

    def record_tax_read(conn, cursor, statement, parameters, context, executemany):
        if running_app() == "tax" and re.match(r"\s*SELECT\b", statement, re.IGNORECASE):
            partner_reads.extend(re.findall(
                r"\b(?:sales_invoice_line|sales_credit_note_line|purchase_bill_line)\b", statement))

    event.listen(base_books, "before_cursor_execute", record_tax_read)
    try:
        for wrong_ids in ([other_line], [sl, other_line], []):
            remove({**voucher, "voucher_line_ids": wrong_ids}, refusal="voucher_lines_mismatch")
            assert _tax_rows(base_books, sid, sl) == sold_tax
            assert _tax_rows(base_books, other_id, other_line) == other_tax
        assert remove({**voucher, "voucher_line_ids": [sl]}) == {"removed": 3}
        assert _tax_rows(base_books, sid, sl) == ([], [])
        assert _tax_rows(base_books, bid, bl) == bill_tax
        remove({**bill, "voucher_line_ids": [sl]}, refusal="voucher_lines_mismatch")
        assert _tax_rows(base_books, bid, bl) == bill_tax
        assert remove({**bill, "voucher_line_ids": [bl]}) == {"removed": 3}
        assert _tax_rows(base_books, bid, bl) == ([], [])
    finally:
        event.remove(base_books, "before_cursor_execute", record_tax_read)
    assert partner_reads == []
    assert _tax_rows(base_books, other_id, other_line) == other_tax

    _approve(base_books, "cancel_invoice", invoice=other["number"])
    assert _tax_rows(base_books, other_id, other_line) == ([], [])
    _approve(base_books, "delete_draft_bill", bill=bought)
    assert _tax_rows(base_books, bid, bl) == ([], [])
    assert remove({**bill, "voucher_line_ids": []}) == {"removed": 0}


def test_add_rates_inserts_once_in_the_caller_commit(base_books, monkeypatch):
    """Test 5: exact seed spelling and source, company scope, and duplicate handling inside approval."""
    monkeypatch.setenv("ERPCLAW_TODAY", TODAY)
    _approve(base_books, "add_account", number="2210", name="Tax payable — State Tax", parent="2000")
    _approve(base_books, "add_account", number="2211", name="Other Liability", parent="2000")
    account = _id(base_books, models.account, number="2210")
    wrong_accounts = [_id(base_books, models.account, number=number) for number in ("4100", "2100", "2000", "2211")]
    row = {"name": "State Tax", "rate": "6.250", "liability_account_id": account,
           "source": "State tax office", "checked_on": "2026-11-14"}
    payload = {"rates": [row, {**row, "name": "STATE TAX", "rate": "5"}]}
    service = "tax.add_rates"
    with base_books.connect() as conn:
        company = company_ctx(conn).company_id
    if IS_SQLITE_RUN:  # file books hold one company: it is its own scope
        other = company
    else:
        other = setup.create_company(base_books, "Other Books")
        card = approvals.propose(base_books, REGISTRY.contracts["add_tax_rate"],
                                 {"name": "state tax", "rate": "7"}, company_id=other)
        assert approvals.approve(base_books, card.approval_id, card.digest).status == "committed"
    with monkeypatch.context() as patch:
        patch.setitem(REGISTRY.plugins, CALLER, plug(CALLER, uses=[service]))
        with base_books.connect() as conn, pytest.raises(Refusal) as refused:
            call_service(company_ctx(conn, company_id=company), CALLER, service, payload)
        assert refused.value.code == "service_outside_commit"

    add_rates = _tax_writer(base_books, monkeypatch, service, company=company)
    for wrong_account in wrong_accounts:
        add_rates({"rates": [{**row, "liability_account_id": wrong_account}]}, refusal="tax_account_invalid")
    with base_books.connect() as conn:
        assert conn.execute(select(tax_rate.c.id).where(tax_rate.c.company_id == company)).first() is None
    assert add_rates(payload) == {"rates": ["State Tax"]}
    with base_books.connect() as conn:
        ctx = company_ctx(conn, company_id=company)
        saved = conn.execute(select(tax_rate).where(tax_rate.c.company_id == ctx.company_id)).mappings().one()
        assert {key: saved[key] for key in ("name", "rate", "liability_account_id", "source")} == {
            key: row[key] for key in ("name", "rate", "liability_account_id", "source")}
        assert saved["checked_on"].isoformat() == row["checked_on"]
        assert (saved["kind"], saved["type"], saved["price_included"], saved["active"]) == (
            "sale", "percent", False, True)
        assert (saved["fixed_amount"], saved["start_date"], saved["end_date"]) == (None, None, None)
        facts = call_service(ctx, "usa", "tax.seed_rate_facts", {})
        assert facts == {"rows": [{"name": "State Tax", "liability_account_id": account}]}
        if not IS_SQLITE_RUN:
            assert conn.execute(select(tax_rate.c.rate).where(tax_rate.c.company_id == other)).scalar_one() == "7"
    assert add_rates(payload) == {"rates": []}

    calls = []
    boundary = usa_seed.call_service

    def record(ctx, caller, name, fields):
        calls.append(name)
        return boundary(ctx, caller, name, fields)

    monkeypatch.setattr(usa_seed, "call_service", record)
    monkeypatch.setattr(usa_seed, "_rates_rows", lambda: [
        {"name": "STATE TAX", "rate": "9", "source": "Existing"},
        {"name": "Local", "rate": "1.500", "source": "Local office", "checked_on": TODAY},
        {"name": "LOCAL", "rate": "2", "source": "Duplicate"},
    ])
    with base_books.connect() as conn:
        before = set(conn.execute(select(models.account.c.id).where(
            models.account.c.company_id == other)).scalars())
    assert _seed(base_books, other, checked_only=True) == {"rates": ["Local"]}
    assert calls == ["tax.seed_rate_facts", "tax.add_rates"]
    assert _seed(base_books, other, checked_only=True) == {"rates": []}
    with base_books.connect() as conn:
        after = set(conn.execute(select(models.account.c.id).where(
            models.account.c.company_id == other)).scalars())
        assert before <= after and len(after) == len(before) + 1
        assert conn.execute(select(tax_rate.c.rate).where(
            tax_rate.c.company_id == other, tax_rate.c.name == "Local")).scalar_one() == "1.500"

    card = approvals.propose(base_books, REGISTRY.contracts["create_invoice"], {
        "customer": "Hooli", "no_tax": True,
        "items": [{"item": "Copper Wire", "quantity": "1", "rate": "12.00"}],
    }, company_id=company)
    assert approvals.approve(base_books, card.approval_id, card.digest).status == "committed"
    assert "Rates cannot be seeded once postings exist." in add_rates(
        {"rates": [{**row, "name": "Later"}]}, refusal="postings_exist")


def test_tax_checks_name_vouchers_through_the_number_services(base_books, monkeypatch, tmp_path):
    """Test 6: foreign tax check labels and figures with currency off and with a missing or disabled lookup."""
    monkeypatch.setenv("ERPCLAW_TODAY", TODAY)
    monkeypatch.setenv("ERPCLAW_OUTSIDE_REPLAY_DIR", str(tmp_path))
    sold, bought = _documents(base_books, foreign=True)
    sid = _id(base_books, invoice, number=sold)
    bid = _id(base_books, purchase_bill, number=bought)
    # Reproduce the difference carried by some migrated documents, keeping the postings intact.
    with base_books.begin() as conn:
        if not IS_SQLITE_RUN:  # file books carry no trigger to disable
            conn.exec_driver_sql("ALTER TABLE tax_line DISABLE TRIGGER tax_line_no_change")
        for voucher_id, amount in ((sid, "53.99"), (bid, "19.99")):
            assert conn.execute(tax_line.update().where(
                tax_line.c.voucher_id == voucher_id, tax_line.c.kind == "tax").values(
                    amount=Decimal(amount))).rowcount == 1
        if not IS_SQLITE_RUN:
            conn.exec_driver_sql("ALTER TABLE tax_line ENABLE TRIGGER tax_line_no_change")
    seen = []

    def watch(service, missing=False):
        original = REGISTRY.services[service]

        def numbers(ctx, inp):
            seen.append((service, [(p.voucher_type, p.voucher_id) for p in inp.pairs]))
            return {"numbers": []} if missing else original.fn(ctx, inp)

        return replace(original, fn=numbers)

    sales, purchases = "sales.voucher_numbers", "purchases.voucher_numbers"
    for service in (sales, purchases):
        monkeypatch.setitem(REGISTRY.services, service, watch(service))
    with base_books.begin() as conn:
        disable_plugin(conn, "currency")
    owner = door.person(base_books)
    args = {"metric": "tax_owed"}
    out = door.act(base_books, "get_metric", args, owner)
    assert out["kind"] == "read", out
    for number, rows, posted in ((sold, "59.39", "59.40"), (bought, "21.99", "22.00")):
        assert f"check {number}: its tax rows give {rows}, its posting holds {posted}" in out["text"]
    assert sorted(seen) == [(purchases, [("supplier_bill", bid)]), (sales, [("sales_invoice", sid)])]

    monkeypatch.setitem(REGISTRY.services, sales, watch(sales, missing=True))
    with base_books.begin() as conn:
        disable_plugin(conn, "purchases")
    out = door.act(base_books, "get_metric", args, owner)
    assert out["kind"] == "read", out
    assert f"check {sid}: its tax rows give 59.39, its posting holds 59.40" in out["text"]
    assert f"check {bid}: its tax rows give 21.99, its posting holds 22.00" in out["text"]


def test_us_setup_keeps_only_checked_rates_and_skips_the_second_seed(monkeypatch):
    monkeypatch.setenv("ERPCLAW_TODAY", TODAY)
    monkeypatch.setattr(usa_seed, "_rates_rows", lambda: [
        {"name": "State 6.25%", "rate": "6.250", "source": "State tax office", "checked_on": TODAY},
        {"name": "Unchecked", "rate": "5", "source": None},
    ])
    eng = empty_books()
    try:
        setup.create_own_books(eng)
        db.mark_demo(eng, db.EVAL_MARK)
        _approve(eng, "set_up_company", name="US Books", currency="USD", country="US")
        listed = door.act(eng, "list_tax_rates", {}, door.person(eng))
        assert listed["kind"] == "read", listed
        assert [row["name"] for row in listed["data"]["rows"]] == ["State 6.25%"]
        account = _id(eng, models.account, number="2210", name="Tax payable — State 6.25%")
        with eng.connect() as conn:
            company = company_ctx(conn).company_id
            assert conn.execute(select(tax_rate.c.liability_account_id)).scalar_one() == account
            before = conn.execute(select(models.account.c.id).order_by(models.account.c.id)).scalars().all()

        assert _seed(eng, company, checked_only=True) == {"rates": []}
        with eng.connect() as conn:
            assert conn.execute(select(models.account.c.id).order_by(models.account.c.id)).scalars().all() == before
            assert conn.execute(select(tax_rate.c.name)).scalar_one() == "State 6.25%"
    finally:
        drop_everything(eng)
        eng.dispose()


def test_apps_use_the_published_contract():
    """Test 7: scan each app's imports and table reads, and check the shared helpers have one definition."""
    package_root = Path(__file__).resolve().parents[2] / "plugins"
    copies = {
        "tax": {"_token", "_to_books", "_voucher_number"},
        "currency": {"_upper", "_display", "_day", "_token"},
        "exchange_rates": {"_upper", "_display"},
        "usa": {"_tax_rate_table"},
    }
    existing_accesses = {
        ("usa", "seed.py", "table 'tax_rate' is outside the core and this app's tables",
         'rate_table = metadata.tables["tax_rate"]'),
    }
    findings = []
    for name in ("tax", "currency", "exchange_rates", "usa"):
        root = package_root / f"erpclaw-{name.replace('_', '-')}" / "src" / f"erpclaw_{name}"
        app = REGISTRY.plugins[name]
        for issue in check_surface(Target(plugin=app, package=root), None):
            file, line, problem = issue.split(":", 2)
            source = (root / file).read_text(encoding="utf-8").splitlines()[int(line) - 1].strip()
            if (name, file, problem.strip(), source) not in existing_accesses:
                findings.append(f"{name}/{issue}")
        for source in root.glob("*.py"):
            for copy in copies.get(name, ()):
                if f"def {copy}(" in source.read_text(encoding="utf-8"):
                    findings.append(f"{source.name} defines {copy}")
    assert findings == []
