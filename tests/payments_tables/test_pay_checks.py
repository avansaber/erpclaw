"""Each payments table: its checks refuse, and a failed link leaves room for a live one."""
from __future__ import annotations

from datetime import date, datetime, timezone
from decimal import Decimal

import pytest
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError

from conftest import drop_everything, empty_books

MOMENT = datetime(2026, 11, 3, 12, 0, tzinfo=timezone.utc)


@pytest.fixture(scope="module", autouse=True)
def _tables():
    from pay_support import drop_tables, ensure_tables

    ensure_tables()
    yield
    drop_tables()


@pytest.fixture
def books():
    from erpclaw_core import setup
    from pay_support import upgrade_payments

    engine = empty_books()
    try:
        company_id = setup.create_company(engine, "Checked Co")
        with engine.begin() as conn:
            upgrade_payments(conn)
        yield engine, company_id
    finally:
        drop_everything(engine)
        engine.dispose()


def _company_rows(engine, company_id):
    from erpclaw_core import models as m

    with engine.connect() as conn:
        account = conn.execute(select(m.account.c.id).where(
            m.account.c.company_id == company_id, m.account.c.number == "1100")).scalar_one()
        payout = conn.execute(select(m.account.c.id).where(
            m.account.c.company_id == company_id, m.account.c.number == "1200")).scalar_one()
        party = conn.execute(select(m.party.c.id).where(
            m.party.c.company_id == company_id)).scalar_one_or_none()
        if party is None:
            with engine.begin() as writable:
                party = "party-checked-1"
                writable.execute(m.party.insert().values(
                    id=party, company_id=company_id, kind="customer", name="Checked Customer"))
    return account, payout, party


def test_setting_provider_and_unique_account_rows(books):
    engine, company_id = books
    account, payout, _ = _company_rows(engine, company_id)
    from erpclaw_payments import tables as t

    with engine.begin() as conn:
        conn.execute(t.setting.insert().values(
            id="setting-1", company_id=company_id, provider="stripe",
            clearing_account_id=account, payout_account_id=None, sandbox=False, set_at=MOMENT))
        conn.execute(t.setting.insert().values(
            id="setting-2", company_id=company_id, provider="paypal",
            clearing_account_id=account, payout_account_id=payout, sandbox=True, set_at=MOMENT))
    with engine.begin() as conn:
        with pytest.raises(IntegrityError):
            conn.execute(t.setting.insert().values(
                id="setting-3", company_id=company_id, provider="square",
                clearing_account_id=account, payout_account_id=None, sandbox=False, set_at=MOMENT))
    with engine.begin() as conn:
        with pytest.raises(IntegrityError):
            conn.execute(t.setting.insert().values(
                id="setting-4", company_id=company_id, provider="stripe",
                clearing_account_id=account, payout_account_id=None, sandbox=False, set_at=MOMENT))
    with engine.begin() as conn:
        with pytest.raises(IntegrityError):
            conn.execute(t.setting.insert().values(
                id="setting-5", company_id=company_id, provider="stripe",
                clearing_account_id="missing-account", payout_account_id=None, sandbox=False, set_at=MOMENT))
    with engine.connect() as conn:
        assert conn.execute(select(t.setting.c.provider).where(
            t.setting.c.company_id == company_id).order_by(t.setting.c.provider)).scalars().all() == [
            "paypal", "stripe"]


def test_link_checks_refuse_bad_values(books):
    engine, company_id = books
    _, _, party = _company_rows(engine, company_id)
    from erpclaw_payments import tables as t

    def row(**over):
        base = dict(id="link-1", company_id=company_id, provider="stripe", invoice_number="INV-2026-00001",
                    customer_id=party, currency="USD", amount="10.00", idempotency_key="key-1",
                    provider_link_id=None, url=None, state="unknown", off_confirmed=None,
                    created_at=MOMENT, changed_at=MOMENT)
        base.update(over)
        return base

    with engine.begin() as conn:
        conn.execute(t.link.insert().values(**row()))
    bad = [
        dict(id="link-2", provider="square", idempotency_key="key-2"),
        dict(id="link-3", state="ready", idempotency_key="key-3"),
        dict(id="link-4", amount="ten", idempotency_key="key-4"),
        dict(id="link-5", amount="-10.00", idempotency_key="key-5"),
        dict(id="link-6", amount="10.000", idempotency_key="key-6"),
        dict(id="link-7", url="http://example.test/pay", idempotency_key="key-7"),
        dict(id="link-8", state="made", off_confirmed=False, idempotency_key="key-8"),
        dict(id="link-9", state="off", off_confirmed=None, invoice_number="INV-2026-00002",
             idempotency_key="key-9"),
        dict(id="link-10", idempotency_key="key-1", invoice_number="INV-2026-00003"),
    ]
    for values in bad:
        with engine.begin() as conn:
            with pytest.raises(IntegrityError):
                conn.execute(t.link.insert().values(**row(**values)))
    with engine.begin() as conn:
        conn.execute(t.link.insert().values(**row(
            id="link-11", invoice_number="INV-2026-00004", idempotency_key="key-11",
            provider_link_id="plink-1", url="https://pay.stripe.test/link-1", state="made")))
        with pytest.raises(IntegrityError):
            conn.execute(t.link.insert().values(**row(
                id="link-12", invoice_number="INV-2026-00005", idempotency_key="key-12",
                provider_link_id="plink-1")))
    with engine.connect() as conn:
        assert conn.execute(select(t.link.c.id).where(t.link.c.company_id == company_id)).all() is not None


def test_one_live_link_per_invoice_and_failed_leaves_room(books):
    engine, company_id = books
    _, _, party = _company_rows(engine, company_id)
    from erpclaw_payments import tables as t

    def row(link_id, number, key, state, confirmed=None):
        return dict(id=link_id, company_id=company_id, provider="stripe", invoice_number=number,
                    customer_id=party, currency="USD", amount="20.00", idempotency_key=key,
                    provider_link_id=None, url=None, state=state, off_confirmed=confirmed,
                    created_at=MOMENT, changed_at=MOMENT)

    with engine.begin() as conn:
        conn.execute(t.link.insert().values(**row("live-1", "INV-2026-00010", "live-key-1", "unknown")))
        with pytest.raises(IntegrityError):
            conn.execute(t.link.insert().values(**row("live-2", "INV-2026-00010", "live-key-2", "made")))
    with engine.begin() as conn:
        conn.execute(t.link.insert().values(**row("old-1", "INV-2026-00011", "old-key-1", "failed")))
        conn.execute(t.link.insert().values(**row("new-1", "INV-2026-00011", "new-key-1", "unknown")))
        conn.execute(t.link.insert().values(**row("old-2", "INV-2026-00012", "old-key-2", "paid")))
        conn.execute(t.link.insert().values(**row("new-2", "INV-2026-00012", "new-key-2", "made")))
        conn.execute(t.link.insert().values(**row("old-3", "INV-2026-00013", "old-key-3", "off", False)))
        conn.execute(t.link.insert().values(**row("new-3", "INV-2026-00013", "new-key-3", "unknown")))
    with engine.connect() as conn:
        numbers = conn.execute(select(t.link.c.invoice_number, t.link.c.state).where(
            t.link.c.company_id == company_id, t.link.c.invoice_number.in_(
                ["INV-2026-00011", "INV-2026-00012", "INV-2026-00013"])).order_by(
            t.link.c.invoice_number, t.link.c.id)).all()
        assert len(numbers) == 6


def test_provider_state_unique_resource_rows(books):
    engine, company_id = books
    from erpclaw_payments import tables as t

    with engine.begin() as conn:
        conn.execute(t.provider_state.insert().values(
            id="state-1", company_id=company_id, provider="stripe", resource="sessions",
            cursor="cursor-1", complete_at=None, balance_json=None))
    with engine.begin() as conn:
        with pytest.raises(IntegrityError):
            conn.execute(t.provider_state.insert().values(
                id="state-2", company_id=company_id, provider="stripe", resource="sessions",
                cursor="cursor-2", complete_at=None, balance_json=None))
    with engine.begin() as conn:
        with pytest.raises(IntegrityError):
            conn.execute(t.provider_state.insert().values(
                id="state-3", company_id=company_id, provider="square", resource="sessions",
                cursor=None, complete_at=None, balance_json=None))
    with engine.connect() as conn:
        assert conn.execute(select(t.provider_state.c.cursor).where(
            t.provider_state.c.company_id == company_id)).scalars().all() == ["cursor-1"]


def test_finding_kind_state_and_object_rows(books):
    engine, company_id = books
    _, _, party = _company_rows(engine, company_id)
    from erpclaw_payments import tables as t

    with engine.begin() as conn:
        conn.execute(t.link.insert().values(
            id="finding-link-1", company_id=company_id, provider="stripe", invoice_number="INV-2026-00020",
            customer_id=party, currency="USD", amount="30.00", idempotency_key="finding-key-1",
            provider_link_id=None, url=None, state="made", off_confirmed=None,
            created_at=MOMENT, changed_at=MOMENT))
        conn.execute(t.finding.insert().values(
            id="finding-1", company_id=company_id, provider="stripe", kind="paid", object_id="sess-1",
            charge_id="ch-1", link_id="finding-link-1", invoice_number="INV-2026-00020", currency="USD",
            amount=Decimal("30.00"), fee=Decimal("0.90"), occurred_on=date(2026, 11, 2),
            arrival_on=None, state="staged", posted_ref=None, staged_at=MOMENT, posted_at=None))
    bad = [
        dict(id="finding-2", kind="won", object_id="sess-2"),
        dict(id="finding-3", kind="paid", object_id="sess-1"),
        dict(id="finding-4", kind="paid", object_id="sess-3", state="open"),
        dict(id="finding-5", kind="paid", object_id="sess-4", amount=Decimal("30.000")),
        dict(id="finding-6", kind="paid", object_id="sess-5", link_id="missing-link"),
    ]
    for values in bad:
        row = dict(company_id=company_id, provider="stripe", charge_id=None, link_id=None, invoice_number=None,
                   currency="USD", amount=Decimal("30.00"), fee=None, occurred_on=date(2026, 11, 2),
                   arrival_on=None, state="staged", posted_ref=None, staged_at=MOMENT, posted_at=None)
        row.update(values)
        with engine.begin() as conn:
            with pytest.raises(IntegrityError):
                conn.execute(t.finding.insert().values(**row))
    with engine.connect() as conn:
        assert conn.execute(select(t.finding.c.object_id).where(
            t.finding.c.company_id == company_id)).scalars().all() == ["sess-1"]
