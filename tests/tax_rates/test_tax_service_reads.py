"""Tax facts read across the service boundary after the owner approves the documents and rates."""
from __future__ import annotations

from dataclasses import replace
from unittest.mock import Mock

import pytest
from sqlalchemy import String, cast, select

from conftest import IS_SQLITE_RUN, drop_everything, empty_books
from erpclaw_core import approvals, connector_call, door, models
from erpclaw_core.common import Refusal, company_ctx
from erpclaw_core.plugins import REGISTRY, call_service
from erpclaw_core.setup import create_company, create_own_books
from erpclaw_purchases.tables import purchase_bill
from erpclaw_sales.tables import credit_note, invoice
from erpclaw_tax.tables_lines import tax_line
from erpclaw_tax.tables_rates import tax_exempt_party, tax_rate
from test_plugins import plug

TODAY = "2026-11-15"
CALLER = "tax_reader"
CUSTOMER = "Hooli"
SUPPLIER = "City Power"


class TaxBooks:
    def __init__(self, engine):
        self.engine = engine
        self.owner = door.person(engine)
        with engine.connect() as conn:
            self.company = company_ctx(conn).company_id

    def play(self, action, *, company=None, **fields):
        if company is None:
            card = door.act(self.engine, action, fields, self.owner)
            assert card["kind"] == "card", card
            posted = door.approve(self.engine, card["card_id"], card["digest"], self.owner)
            assert posted["kind"] == "posted", posted
            return posted["data"]
        card = approvals.propose(self.engine, REGISTRY.contracts[action], fields, company_id=company)
        posted = approvals.approve(self.engine, card.approval_id, card.digest)
        assert posted.status == "committed", posted.text
        return posted.data

    def read(self, service, **fields):
        with self.engine.connect() as conn:
            result = call_service(company_ctx(conn, company_id=self.company), CALLER, f"tax.{service}", fields)
        assert REGISTRY.services[f"tax.{service}"].effect == "read"
        assert [row.effect for row in REGISTRY.plugins["tax"].manifest.services if row.name == service] == ["read"]
        return result

    def refuse(self, service, code, *, caller=CALLER, **fields):
        with self.engine.connect() as conn, pytest.raises(Refusal) as refused:
            call_service(company_ctx(conn, company_id=self.company), caller, f"tax.{service}", fields)
        assert refused.value.code == code

    def row(self, table, *, company=None, **match):
        with self.engine.connect() as conn:
            return conn.execute(select(table).where(
                table.c.company_id == (company or self.company),
                *(table.c[column] == value for column, value in match.items()))).mappings().one()


@pytest.fixture
def books(base_books, monkeypatch):
    monkeypatch.setenv("ERPCLAW_TODAY", TODAY)
    caller = plug(CALLER, declare={"uses": [
        "tax.rates_by_id?", "tax.stored_lines?", "tax.exempt_row?", "tax.choices_on?",
        "tax.stored_lines_batch?", "tax.remove_unposted?",
    ]})
    monkeypatch.setitem(REGISTRY.plugins, CALLER, caller)
    return TaxBooks(base_books)


def test_rates_by_id_reads_the_stored_versions(books, monkeypatch):
    books.play("add_tax_rate", name="Dated sale", kind="sale", rate="6.125",
               start="2026-01-01", price_included=True)
    old = books.row(tax_rate, name="Dated sale")
    books.play("change_tax_rate", tax="Dated sale", rate="7.25", start="2026-11-16")
    books.play("add_tax_rate", name="Fixed duty", kind="purchase", fixed="1.20")
    fixed = books.row(tax_rate, name="Fixed duty")
    foreign_id = None
    if not IS_SQLITE_RUN:  # file books hold one company; no foreign rate exists
        other = create_company(books.engine, "Outside rates")
        books.play("add_tax_rate", company=other, name="Outside sale", kind="sale", rate="11")
        foreign_id = books.row(tax_rate, company=other, name="Outside sale").id
    monkeypatch.setenv("ERPCLAW_TODAY", "2026-11-17")

    ids = [old.id, fixed.id, old.id, "missing"] + ([foreign_id] if foreign_id else [])
    rows = books.read("rates_by_id", rate_ids=ids)["rows"]
    assert sorted(rows, key=lambda row: row["id"]) == sorted([
        {"id": old.id, "name": "Dated sale", "price_included": True, "rate": "6.125",
         "liability_account_id": old.liability_account_id},
        {"id": fixed.id, "name": "Fixed duty", "price_included": False, "rate": None,
         "liability_account_id": fixed.liability_account_id},
    ], key=lambda row: row["id"])
    missing_ids = [f"missing-{i}" for i in range(65_535)]
    assert books.read("rates_by_id", rate_ids=[fixed.id, *missing_ids, old.id, fixed.id]) == {"rows": rows}
    assert books.read("rates_by_id", rate_ids=[old.id + "\0", fixed.id + "\ud800", *ids]) == {"rows": rows}
    assert books.read("rates_by_id", rate_ids=[]) == {"rows": []}
    monkeypatch.setitem(REGISTRY.plugins, "no_uses", plug("no_uses", declare={"uses": []}))
    books.refuse("rates_by_id", "undeclared_service", caller="no_uses", rate_ids=ids)
    if not IS_SQLITE_RUN:
        books.refuse("rates_by_id", "service_input", rate_ids=ids, company_id=other)


def test_exempt_row_returns_the_company_row_or_none(books):
    books.play("set_customer_tax_exempt", customer=CUSTOMER, exempt=True)
    customer = books.row(models.party, name=CUSTOMER)
    mark = books.row(tax_exempt_party, customer_id=customer.id)
    assert mark.exempt is True
    assert books.read("exempt_row", customer_id=customer.id) == {"id": mark.id}

    books.play("set_customer_tax_exempt", customer=CUSTOMER, exempt=False)
    assert books.row(tax_exempt_party, customer_id=customer.id).exempt is False
    foreign_id = None
    if not IS_SQLITE_RUN:  # file books hold one company; no foreign customer exists
        other = create_company(books.engine, "Outside customers")
        books.play("add_customer", company=other, name=CUSTOMER)
        books.play("set_customer_tax_exempt", company=other, customer=CUSTOMER, exempt=True)
        foreign_id = books.row(models.party, company=other, name=CUSTOMER).id
    assert books.read("exempt_row", customer_id=customer.id) == {"id": mark.id}
    candidates = (books.row(models.party, name="Initech").id, customer.id + "\0", "\ud800")
    for customer_id in candidates + ((foreign_id,) if foreign_id else ()):
        assert books.read("exempt_row", customer_id=customer_id) == {"id": None}


def test_choices_on_filters_side_and_day(books):
    for fields in (
        {"name": "Sale", "kind": "sale", "start": TODAY},
        {"name": "Purchase", "kind": "purchase", "end": TODAY},
        {"name": "Both", "kind": "both", "start": "2026-11-01"},
        {"name": "Inactive", "kind": "both"},
        {"name": "Future", "kind": "both", "start": "2026-11-20"},
        {"name": "Expired", "kind": "both", "start": "2026-11-01", "end": "2026-11-14"},
    ):
        books.play("add_tax_rate", rate="6", **fields)
    books.play("change_tax_rate", tax="Both", rate="7", start="2026-11-16")
    books.play("change_tax_rate", tax="Inactive", active=False)
    if not IS_SQLITE_RUN:  # file books hold one company; no outside choice exists
        other = create_company(books.engine, "Outside choices")
        books.play("add_tax_rate", company=other, name="Outside", kind="both", rate="11")

    for side, names in (("sale", ["Both", "Sale"]), ("purchase", ["Both", "Purchase"]), ("both", ["Both"])):
        assert books.read("choices_on", date=TODAY, side=side) == {"names": names}
    assert books.read("choices_on", date="2026-11-14", side="sale") == {"names": ["Both", "Expired"]}
    assert books.read("choices_on", date="2026-11-16", side="purchase") == {"names": ["Both"]}
    assert books.read("choices_on", date="2026-11-20", side="both") == {"names": ["Both", "Future"]}
    assert books.read("choices_on", date="2026-01-01", side="both") == {"names": []}
    assert books.read("choices_on", date="2026-12-01", side="purchase") == {"names": ["Both", "Future"]}
    books.refuse("choices_on", "service_input", date="2026-02-30", side="sale")
    books.refuse("choices_on", "service_input", date=TODAY, side="invoice")


def _voucher(voucher_type, row):
    return {"voucher_type": voucher_type, "voucher_id": row.id}


@pytest.fixture
def documents(books):
    books.play("add_supplier", name=SUPPLIER)
    books.play("add_tax_rate", name="Local", kind="both", rate="12.5")
    books.play("add_tax_rate", name="Zero", kind="both", rate="0")
    sold = books.play("create_invoice", customer=CUSTOMER, items=[
        {"item": "Copper Wire", "quantity": "2", "taxes": ["Local", "Zero"]},
        {"item": "Circuit Board", "quantity": "1", "taxes": ["Zero"]},
    ])
    credited = books.play("create_credit_note", invoice=sold["number"], items=[
        {"item": "Copper Wire", "quantity": "1"},
    ])
    bill = books.play("record_bill", supplier=SUPPLIER, submit=False, lines=[
        {"account": "Electricity", "amount": "80.00", "taxes": ["Local"]},
        {"account": "Electricity", "amount": "32.00", "taxes": ["Local"]},
    ])
    return (
        _voucher("sales_invoice", books.row(invoice, number=sold["number"])),
        _voucher("sales_credit_note", books.row(credit_note, number=credited["number"])),
        _voucher("supplier_bill", books.row(purchase_bill, number=bill["number"])),
    )


def _check_rows(books, voucher, expected):
    rows = books.read("stored_lines", **voucher)["rows"]
    with books.engine.connect() as conn:
        filed = conn.execute(select(tax_line.c.id, cast(tax_line.c.base, String),
                                    cast(tax_line.c.amount, String)).where(
            tax_line.c.company_id == books.company,
            tax_line.c.voucher_type == voucher["voucher_type"],
            tax_line.c.voucher_id == voucher["voucher_id"]).order_by(
                tax_line.c.line_no, tax_line.c.tax_rate_id, tax_line.c.kind)).all()
    assert [(r["id"], r["base"], r["amount"]) for r in rows] == filed
    versions = {name: books.row(tax_rate, name=name) for name in ("Local", "Zero")}
    amounts = []
    for row in rows:
        version = versions[row["name"]]
        assert (row["tax_rate_id"], row["price_included"], row["rate"], row["liability_account_id"]) == (
            version.id, False, version.rate, version.liability_account_id)
        assert row["currency"] == "USD"
        amounts.append((row["line_no"], row["name"], row["kind"], row["base"], row["amount"]))
    assert sorted(amounts) == sorted(expected)
    return rows


def test_stored_lines_keep_the_stored_rows(books, documents, monkeypatch):
    sold, credit, bill = documents
    _check_rows(books, sold, [
        (1, "Local", "base", "56.00", "56.00"), (1, "Local", "tax", "56.00", "7.00"),
        (1, "Zero", "base", "56.00", "56.00"), (1, "Zero", "tax", "56.00", "0.00"),
        (2, "Zero", "base", "45.00", "45.00"), (2, "Zero", "tax", "45.00", "0.00"),
    ])
    bill_rows = _check_rows(books, bill, [
        (1, "Local", "base", "80.00", "80.00"), (1, "Local", "tax", "80.00", "10.00"),
        (2, "Local", "base", "32.00", "32.00"), (2, "Local", "tax", "32.00", "4.00"),
    ])
    credit_rows = _check_rows(books, credit, [
        (1, "Local", "base", "-28.00", "-28.00"), (1, "Local", "tax", "-28.00", "-3.50"),
        (1, "Zero", "base", "-28.00", "-28.00"), (1, "Zero", "tax", "-28.00", "0.00"),
    ])
    plain = books.play("record_bill", supplier=SUPPLIER, submit=False,
                       lines=[{"account": "Electricity", "amount": "9.00"}])
    untaxed = _voucher("supplier_bill", books.row(purchase_bill, number=plain["number"]))
    assert books.read("stored_lines", **untaxed) == {"rows": []}
    books.play("change_tax_rate", tax="Local", rate="9", start="2026-11-16")
    monkeypatch.setenv("ERPCLAW_TODAY", "2026-11-17")
    assert books.read("stored_lines", **bill) == {"rows": bill_rows}
    assert books.read("stored_lines", **credit) == {"rows": credit_rows}


def test_stored_lines_batch_keeps_vouchers_and_history(books, documents):
    sold, credit, bill = documents
    assert books.read("stored_lines_batch", vouchers=[]) == {"rows": []}
    other_bill = None
    if not IS_SQLITE_RUN:  # file books hold one company; no foreign voucher exists
        other = create_company(books.engine, "Outside vouchers")
        books.play("add_supplier", company=other, name=SUPPLIER)
        books.play("add_tax_rate", company=other, name="Foreign", kind="purchase", rate="9")
        foreign = books.play("record_bill", company=other, supplier=SUPPLIER,
                             lines=[{"account": "Electricity", "amount": "50.00", "taxes": ["Foreign"]}])
        other_bill = _voucher("supplier_bill", books.row(purchase_bill, company=other, number=foreign["number"]))

    expected = []
    for pair in documents:
        rows = books.read("stored_lines", **pair)["rows"]
        assert rows
        expected.extend({**pair, **row} for row in rows)
    expected.sort(key=lambda row: (row["voucher_type"], row["voucher_id"], row["line_no"],
                                   row["tax_rate_id"], row["kind"]))
    assert any(row["amount"] == "-3.50" for row in expected)
    assert any(row["amount"] == "0.00" for row in expected)
    crossed = [{**bill, "voucher_id": sold["voucher_id"]}, {**sold, "voucher_id": bill["voucher_id"]}]
    assert books.read("stored_lines_batch", vouchers=crossed) == {"rows": []}
    missing = [{**bill, "voucher_id": f"missing-{i}"} for i in range(32_768)]
    assert books.read("stored_lines_batch", vouchers=[bill, *missing, credit, sold, bill]) == {"rows": expected}
    pairs = [bill, credit, sold, sold] + ([other_bill] if other_bill else []) + [{**bill, "voucher_id": "missing"},
             {**bill, "voucher_id": bill["voucher_id"] + "\0"}, {**bill, "voucher_id": "\ud800"},
             {**sold, "voucher_type": "sales_invoice\0"}]
    assert books.read("stored_lines_batch", vouchers=pairs) == {"rows": expected}
    assert books.read("stored_lines", **pairs[-1]) == {"rows": []}
    if not IS_SQLITE_RUN:
        books.refuse("stored_lines_batch", "service_input", vouchers=[{**bill, "company_id": other}])

    rate_ids = sorted({row["tax_rate_id"] for row in expected})
    versions = books.read("rates_by_id", rate_ids=rate_ids)
    books.refuse("remove_unposted", "service_outside_commit", **bill)
    books.play("switch_off_plugin", company=books.company, plugin="tax")
    books.refuse("remove_unposted", "plugin_not_enabled", **bill)
    books.refuse("choices_on", "plugin_not_enabled", date=TODAY, side="sale")
    books.refuse("exempt_row", "plugin_not_enabled", customer_id="missing")
    draft = books.row(purchase_bill, id=bill["voucher_id"])
    books.play("submit_bill", company=books.company, bill=draft.number)
    assert books.row(purchase_bill, id=draft.id).status == "submitted"
    plain = books.play("record_bill", company=books.company, supplier=SUPPLIER,
                       lines=[{"account": "Electricity", "amount": "9.00"}])
    off_period = _voucher("supplier_bill", books.row(purchase_bill, number=plain["number"]))
    assert books.read("stored_lines", **off_period) == {"rows": []}
    assert books.read("stored_lines_batch", vouchers=[*pairs, off_period]) == {"rows": expected}
    assert books.read("rates_by_id", rate_ids=rate_ids) == versions
    for pair in documents:
        rows = [{k: v for k, v in row.items() if k not in pair}
                for row in expected if all(row[key] == value for key, value in pair.items())]
        assert books.read("stored_lines", **pair) == {"rows": rows}


def test_never_enabled_connector_read_stops_before_keys_and_transport(monkeypatch):
    engine = empty_books()
    try:
        create_own_books(engine)
        name = "payments.voucher_numbers"
        caller = plug(CALLER, declare={"uses": [f"{name}?"]})
        monkeypatch.setitem(REGISTRY.plugins, CALLER, caller)
        service = REGISTRY.services[name]
        handler = Mock(wraps=service.fn)
        monkeypatch.setitem(REGISTRY.services, name, replace(service, read_when_disabled=True, fn=handler))
        lookup = Mock(side_effect=AssertionError("Unexpected key lookup"))
        send = Mock(side_effect=AssertionError("Unexpected provider request"))
        monkeypatch.setattr(connector_call, "_key_value", lookup)
        monkeypatch.setattr(connector_call, "_send_keyed", send)
        with engine.connect() as conn:
            installs = models.plugin_install
            assert conn.scalar(select(installs.c.status).where(installs.c.name == "payments")) == "disabled"
            with pytest.raises(Refusal) as refused:
                call_service(company_ctx(conn), CALLER, name, {"number": "missing"})
        assert refused.value.code == "plugin_not_enabled"
        handler.assert_not_called()
        lookup.assert_not_called()
        send.assert_not_called()
    finally:
        drop_everything(engine)
        engine.dispose()
