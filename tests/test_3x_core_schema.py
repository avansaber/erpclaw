"""The 3.x core schema on the books: the role table, units, the record columns, the logo, the hold marks.

Schema and models only: each new table and column with its checks, the removed attachment
check, the hold mark on the payable item. The migration's own up, down and upgrade case live in
tests/backup/test_3x_core_schema_upgrade.py.
"""
from __future__ import annotations

import re
from datetime import date, datetime, timezone
from decimal import Decimal

NOW = datetime(2026, 10, 26, 12, 0, tzinfo=timezone.utc)

import pytest
from sqlalchemy import inspect, select, text
from sqlalchemy.exc import DBAPIError, IntegrityError

from erpclaw_core import models as m


def _checks(conn, table: str) -> dict[str, str]:
    if conn.dialect.name == "sqlite":
        sql = conn.execute(text("SELECT sql FROM sqlite_master WHERE type = 'table' AND name = :t"),
                           {"t": table}).scalar_one()
        return {name: name for name in re.findall(r"CONSTRAINT\s+(\w+)", sql or "", flags=re.IGNORECASE)}
    rows = conn.execute(text("SELECT conname, pg_get_constraintdef(oid) FROM pg_constraint "
                             "WHERE conrelid = :t ::regclass AND contype = 'c'"), {"t": table}).all()
    return {name: definition for name, definition in rows}


def _columns(engine, table: str) -> list[str]:
    return [c["name"] for c in inspect(engine).get_columns(table)]


def _company(engine) -> str:
    with engine.connect() as conn:
        return conn.execute(select(m.company.c.id)).scalar_one()


# --- the role table ----------------------------------------------------------------------------------------------

ROLES = {
    # the six older roles take any root and side
    "receivable": (None, None), "payable": (None, None), "bank": (None, None),
    "rounding": (None, None), "retained_earnings": (None, None), "income": (None, None),
    **{role: (root, side) for role, (root, side) in m.ROLE_SIDES.items()},
}
NEW_ROLES = ("purchase_price_variance", "standard_cost_variance", "credit_card", "opening_clearing",
             "suspense", "provider_clearing", "provider_fees", "provider_chargebacks")

# the till app declares its own roles, recorded beside core's with the app as owner
PLUGIN_ROLES = {"pos_rounding_gain": ("income", "credit", "pos"),
                "pos_rounding_loss": ("expense", "debit", "pos"),
                "pos_over_short": ("expense", "debit", "pos")}


def test_each_role_has_one_owner_and_its_root_and_side(engine):
    with engine.connect() as conn:
        rows = {r["name"]: r for r in conn.execute(select(m.account_role)).mappings()}
    assert set(rows) == set(ROLES) | set(PLUGIN_ROLES)
    assert set(ROLES) == set(m.ACCOUNT_TYPES)
    assert len(rows) == 30
    for name, (root, side) in ROLES.items():
        assert rows[name]["owner"] == "core", name
        assert rows[name]["root_type"] == root, name
        assert rows[name]["normal_side"] == side, name
    for name, (root, side, owner) in PLUGIN_ROLES.items():
        assert rows[name]["owner"] == owner, name
        assert rows[name]["root_type"] == root, name
        assert rows[name]["normal_side"] == side, name


def test_the_new_roles_are_account_types_with_a_fixed_root_and_side():
    assert set(NEW_ROLES) <= set(m.ACCOUNT_TYPES)
    assert m.ROLE_SIDES["purchase_price_variance"] == ("expense", "debit")
    assert m.ROLE_SIDES["standard_cost_variance"] == ("expense", "debit")
    assert m.ROLE_SIDES["credit_card"] == ("liability", "credit")
    assert m.ROLE_SIDES["opening_clearing"] == ("asset", "debit")
    assert m.ROLE_SIDES["suspense"] == ("asset", "debit")
    assert m.ROLE_SIDES["provider_clearing"] == ("asset", "debit")
    assert m.ROLE_SIDES["provider_fees"] == ("expense", "debit")
    assert m.ROLE_SIDES["provider_chargebacks"] == ("expense", "debit")


def test_a_second_owner_for_a_role_is_refused_and_a_root_needs_its_side(engine):
    with engine.begin() as conn:
        with pytest.raises(IntegrityError), conn.begin_nested():
            conn.execute(m.account_role.insert().values(name="cash", owner="stock"))
        with pytest.raises(IntegrityError), conn.begin_nested():
            conn.execute(m.account_role.insert().values(name="wip", root_type="asset", owner="stock"))
        with pytest.raises(IntegrityError), conn.begin_nested():
            conn.execute(m.account_role.insert().values(name="wip", root_type="asset", normal_side="debitx",
                                                        owner="stock"))


def test_an_account_with_a_new_role_posts_on_its_root_and_side_only(engine):
    cid = _company(engine)
    with engine.begin() as conn:
        aid = conn.execute(m.account.insert().values(
            id="new-role-ok", company_id=cid, number="8000", name="Price Variance", root_type="expense",
            account_type="purchase_price_variance", is_group=False, parent_id=None, frozen=False,
            normal_side="debit")).inserted_primary_key[0]
        assert aid == "new-role-ok"
        with pytest.raises(IntegrityError), conn.begin_nested():
            conn.execute(m.account.insert().values(
                id="new-role-bad", company_id=cid, number="8001", name="Misplaced", root_type="asset",
                account_type="suspense", is_group=False, parent_id=None, frozen=False, normal_side="credit"))


# --- units ----------------------------------------------------------------------------------------------------------------

def test_uom_rows_carry_a_name_category_factor_and_rounding(engine):
    cid = _company(engine)
    with engine.begin() as conn:
        conn.execute(m.uom.insert().values(id="u-base", company_id=cid, name="each", category="count",
                                           factor="1", rounding=2))
        conn.execute(m.uom.insert().values(id="u-box", company_id=cid, name="box", category="count",
                                           factor="1000", rounding=0))
        got = {r["name"]: r for r in conn.execute(select(m.uom)).mappings()}
    assert set(got) >= {"each", "box"}
    assert got["box"]["factor"] == "1000"


def test_a_unit_name_is_unique_in_its_company_and_a_factor_is_positive(engine):
    cid = _company(engine)
    with engine.begin() as conn:
        conn.execute(m.uom.insert().values(id="u-1", company_id=cid, name="each", category="count",
                                           factor="1", rounding=2))
        with pytest.raises(IntegrityError), conn.begin_nested():
            conn.execute(m.uom.insert().values(id="u-2", company_id=cid, name="each", category="weight",
                                              factor="1", rounding=2))
        for n, bad in enumerate(("0", "0.00", "-2", "1.1234567", "dozen")):
            with pytest.raises(IntegrityError), conn.begin_nested():
                conn.execute(m.uom.insert().values(id=f"u-bad-{n}", company_id=cid, name=f"n-{n}",
                                                   category="count", factor=bad, rounding=2))


# --- the item record ------------------------------------------------------------------------------------------------------

ITEM_COLUMNS = ("id", "company_id", "name", "unit", "standard_rate", "kind", "purchase_unit", "sales_unit",
                "catch_weight", "code", "status", "replaced_by", "lot_tracked", "lot_required_on",
                "serial_tracked", "shelf_life_days", "min_shelf_life_days")


def test_item_carries_the_eleven_new_columns_in_model_order(engine):
    assert _columns(engine, "item") == list(ITEM_COLUMNS)
    assert [c.name for c in m.item.columns] == list(ITEM_COLUMNS)


def test_a_new_item_defaults_to_active_untracked_and_null_units(engine):
    cid = _company(engine)
    with engine.begin() as conn:
        conn.execute(m.item.insert().values(id="i-new", company_id=cid, name="Bolt", unit="each",
                                            standard_rate=Decimal("2.50")))
        row = dict(conn.execute(select(m.item).where(m.item.c.id == "i-new")).mappings().one())
    assert row["purchase_unit"] is None and row["sales_unit"] is None and row["catch_weight"] is False
    assert row["code"] is None and row["status"] == "active" and row["replaced_by"] is None
    assert row["lot_tracked"] is False and row["lot_required_on"] == "none"
    assert row["serial_tracked"] is False
    assert row["shelf_life_days"] is None and row["min_shelf_life_days"] is None


def test_item_codes_are_unique_and_statuses_and_lot_rules_come_from_fixed_lists(engine):
    cid = _company(engine)
    with engine.begin() as conn:
        conn.execute(m.item.insert().values(id="i-1", company_id=cid, name="Bolt", unit="each",
                                            standard_rate=Decimal("2.50"), code="BLT-M8-030"))
        conn.execute(m.item.insert().values(id="i-2", company_id=cid, name="Nut", unit="each",
                                            standard_rate=Decimal("1.00")))
        with pytest.raises(IntegrityError), conn.begin_nested():
            conn.execute(m.item.insert().values(id="i-3", company_id=cid, name="Washer", unit="each",
                                                standard_rate=Decimal("0.50"), code="BLT-M8-030"))
        with pytest.raises(IntegrityError), conn.begin_nested():
            conn.execute(m.item.update().where(m.item.c.id == "i-2").values(status="archived"))
        with pytest.raises(IntegrityError), conn.begin_nested():
            conn.execute(m.item.update().where(m.item.c.id == "i-2").values(lot_required_on="often"))
        with pytest.raises(IntegrityError), conn.begin_nested():
            conn.execute(m.item.update().where(m.item.c.id == "i-2").values(replaced_by="missing"))
        conn.execute(m.item.update().where(m.item.c.id == "i-2").values(
            status="discontinued", replaced_by="i-1", lot_tracked=True, lot_required_on="both",
            shelf_life_days=365, min_shelf_life_days=10, purchase_unit="box", sales_unit="each",
            catch_weight=True))
        row = dict(conn.execute(select(m.item).where(m.item.c.id == "i-2")).mappings().one())
    assert (row["status"], row["replaced_by"], row["lot_required_on"]) == ("discontinued", "i-1", "both")
    assert (row["shelf_life_days"], row["min_shelf_life_days"]) == (365, 10)


def test_the_serial_mark_sits_on_the_core_item_next_to_the_lot_marks(engine):
    """One place for the tracking marks: serial tracking needs no further change to the core."""
    cid = _company(engine)
    names = [c.name for c in m.item.columns]
    assert names.index("serial_tracked") == names.index("lot_required_on") + 1
    with engine.begin() as conn:
        conn.execute(m.item.insert().values(id="i-s", company_id=cid, name="Pump", unit="each",
                                            standard_rate=Decimal("9.00"), lot_tracked=True,
                                            lot_required_on="issue", serial_tracked=True))
        row = dict(conn.execute(select(m.item).where(m.item.c.id == "i-s")).mappings().one())
    assert (row["lot_tracked"], row["lot_required_on"], row["serial_tracked"]) == (True, "issue", True)


# --- the party record -----------------------------------------------------------------------------------------------------

PARTY_COLUMNS = ("id", "company_id", "kind", "name", "email", "city", "city_key", "code", "phone",
                 "tax_number", "currency", "payment_days", "on_hold", "hold_until")


def test_party_carries_the_seven_new_columns_in_model_order(engine):
    assert _columns(engine, "party") == list(PARTY_COLUMNS)
    assert [c.name for c in m.party.columns] == list(PARTY_COLUMNS)


def test_payment_days_run_0_to_365_on_suppliers_and_customers(engine):
    cid = _company(engine)
    with engine.begin() as conn:
        conn.execute(m.party.insert().values(id="p-sup", company_id=cid, kind="supplier", name="Sup 0040 A",
                                             code="SUP-0007", phone="+1", tax_number="DE-123", currency="EUR",
                                             payment_days=30))
        conn.execute(m.party.insert().values(id="p-cus", company_id=cid, kind="customer", name="Cus 0040 A",
                                             payment_days=45))
        assert conn.execute(select(m.party.c.payment_days).where(m.party.c.id == "p-cus")).scalar_one() == 45
        for bad in (-1, 366):
            with pytest.raises(IntegrityError), conn.begin_nested():
                conn.execute(m.party.update().where(m.party.c.id == "p-sup").values(payment_days=bad))
        with pytest.raises(IntegrityError), conn.begin_nested():
            conn.execute(m.party.insert().values(id="p-dup", company_id=cid, kind="supplier",
                                                 name="Sup 0040 B", code="SUP-0007"))
        conn.execute(m.party.insert().values(id="p-ok", company_id=cid, kind="customer",
                                             name="Cus 0040 B", code="SUP-0007"))
        with pytest.raises(IntegrityError), conn.begin_nested():
            conn.execute(m.party.update().where(m.party.c.id == "p-sup").values(currency="XX"))
        assert conn.execute(select(m.party.c.on_hold).where(m.party.c.id == "p-sup")).scalar_one() is False


def test_a_supplier_hold_carries_an_optional_release_date(engine):
    cid = _company(engine)
    with engine.begin() as conn:
        conn.execute(m.party.insert().values(id="p-h", company_id=cid, kind="supplier", name="Held Co",
                                             on_hold=True, hold_until=date(2026, 11, 30)))
        row = dict(conn.execute(select(m.party).where(m.party.c.id == "p-h")).mappings().one())
    assert (row["on_hold"], row["hold_until"]) == (True, date(2026, 11, 30))


# --- the logo -----------------------------------------------------------------------------------------------------------------

LOGO_SHA = "e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855"


def test_company_carries_the_two_logo_columns_and_a_set_logo_needs_both(engine):
    assert _columns(engine, "company")[-2:] == ["logo_sha256", "logo_media_type"]
    cid = _company(engine)
    with engine.begin() as conn:
        assert conn.execute(select(m.company.c.logo_sha256).where(m.company.c.id == cid)).scalar_one() is None
        conn.execute(m.company.update().where(m.company.c.id == cid).values(
            logo_sha256=LOGO_SHA, logo_media_type="image/png"))
        with pytest.raises(IntegrityError), conn.begin_nested():
            conn.execute(m.company.update().where(m.company.c.id == cid).values(logo_sha256="not-a-hash"))
        with pytest.raises(IntegrityError), conn.begin_nested():
            conn.execute(m.company.update().where(m.company.c.id == cid).values(logo_media_type="image/gif"))
        with pytest.raises(IntegrityError), conn.begin_nested():
            conn.execute(m.company.update().where(m.company.c.id == cid).values(logo_media_type=None))


# --- the removed check and the hold mark --------------------------------------------------------------------------------------

def test_ck_attachment_voucher_is_gone_from_the_model_and_the_books(engine):
    assert "ck_attachment_voucher" not in {c.name for c in m.attachment.constraints}
    with engine.connect() as conn:
        assert "ck_attachment_voucher" not in _checks(conn, "attachment")


def test_an_attachment_may_name_any_voucher_type_at_the_database_level(engine):
    cid = _company(engine)
    with engine.begin() as conn:
        conn.execute(m.file_object.insert().values(
            id="f-any", company_id=cid, sha256=LOGO_SHA, size=4, media_type="application/pdf",
            voucher_type="purchase_bill", voucher_id="b1", created_at=NOW))
        conn.execute(m.attachment.insert().values(
            id="a-any", company_id=cid, file_id="f-any", voucher_type="purchase_bill",
            voucher_id="b1", name="bill.pdf", added_by="owner", created_at=NOW))
        got = conn.execute(select(m.attachment.c.voucher_type).where(m.attachment.c.id == "a-any")).scalar_one()
    assert got == "purchase_bill"


def test_a_payable_item_carries_a_hold_mark_off_by_default(engine):
    assert "on_hold" in _columns(engine, "supplier_payable")
    assert [c.name for c in m.metadata.tables["supplier_payable"].columns][-2:] == ["on_hold", "hold_until"]
    cid = _company(engine)
    payable = m.metadata.tables["supplier_payable"]
    with engine.begin() as conn:
        conn.execute(m.party.insert().values(id="p-w", company_id=cid, kind="supplier", name="Held Supplier"))
        conn.execute(payable.insert().values(
            id="w-held", company_id=cid, supplier_id="p-w", source_type="supplier_bill", source_id="b1",
            source_number="B-1", posting_date=date(2026, 10, 1), currency="USD", amount=Decimal("100.00"),
            outstanding=Decimal("100.00"), status="open", created_at=NOW,
            functional_currency="USD", functional_amount=Decimal("100.00"),
            functional_outstanding=Decimal("100.00")))
        assert conn.execute(select(payable.c.on_hold).where(payable.c.id == "w-held")).scalar_one() is False
        conn.execute(payable.update().where(payable.c.id == "w-held").values(on_hold=True))
        assert conn.execute(select(payable.c.on_hold).where(payable.c.id == "w-held")).scalar_one() is True
        if conn.dialect.name == "postgresql":
            with pytest.raises(DBAPIError), conn.begin_nested():  # the row guard still refuses other columns
                conn.execute(payable.update().where(payable.c.id == "w-held").values(amount=Decimal("200.00")))
