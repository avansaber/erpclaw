"""The runtime login on the payments tables: insert and the named updates only."""
from __future__ import annotations

from datetime import date, datetime, timezone
from decimal import Decimal

import pytest
from sqlalchemy import create_engine, select
from sqlalchemy.exc import DBAPIError
from sqlalchemy.pool import NullPool

from conftest import drop_everything, empty_books

MOMENT = datetime(2026, 11, 3, 12, 0, tzinfo=timezone.utc)


@pytest.fixture(scope="module", autouse=True)
def _tables():
    from pay_support import drop_tables, ensure_tables

    ensure_tables()
    yield
    drop_tables()


@pytest.fixture
def granted():
    import secrets

    from sqlalchemy.engine import make_url

    from erpclaw_core import grants, setup
    from pay_support import upgrade_payments

    engine = empty_books()
    try:
        company_id = setup.create_company(engine, "Granted Co")
        with engine.begin() as conn:
            upgrade_payments(conn)
        role = f"pay_rt_{secrets.token_hex(4)}"
        with engine.begin() as conn:
            conn.exec_driver_sql(f'DROP ROLE IF EXISTS "{role}"')
            conn.exec_driver_sql(f'CREATE ROLE "{role}" LOGIN PASSWORD \'pay-secret-{role}\'')
            grants.apply_grants(conn, role)
        url = make_url(engine.url.render_as_string(hide_password=False)).set(
            username=role, password=f"pay-secret-{role}").render_as_string(hide_password=False)
        runtime = create_engine(url, poolclass=NullPool)
        try:
            yield engine, runtime, company_id, role
        finally:
            runtime.dispose()
            with engine.begin() as conn:
                conn.exec_driver_sql(
                    f"SELECT pg_terminate_backend(pid) FROM pg_stat_activity WHERE usename = '{role}'")
                conn.exec_driver_sql(f"DROP OWNED BY {role}")
                conn.exec_driver_sql(f"DROP ROLE {role}")
                conn.exec_driver_sql("GRANT USAGE ON SCHEMA public TO PUBLIC")
    finally:
        drop_everything(engine)
        engine.dispose()


def _ids(engine, company_id):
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
                party = "party-granted-1"
                writable.execute(m.party.insert().values(
                    id=party, company_id=company_id, kind="customer", name="Granted Customer"))
    return account, payout, party


def _refused(fn):
    with pytest.raises(DBAPIError) as caught:
        fn()
    assert caught.value.orig.sqlstate == "42501"


@pytest.mark.postgres_only("roles and grants")
def test_runtime_inserts_and_named_updates_only(granted):
    engine, runtime, company_id, _ = granted
    account, payout, party = _ids(engine, company_id)
    from erpclaw_payments import tables as t

    with runtime.begin() as conn:
        conn.execute(t.setting.insert().values(
            id="rt-setting-1", company_id=company_id, provider="stripe",
            clearing_account_id=account, payout_account_id=None, sandbox=False, set_at=MOMENT))
        conn.execute(t.setting.update().where(t.setting.c.id == "rt-setting-1").values(
            payout_account_id=payout, sandbox=True, set_at=MOMENT))

        def change_provider():
            with runtime.begin() as inner:
                inner.execute(t.setting.update().where(
                    t.setting.c.id == "rt-setting-1").values(provider="paypal"))

        _refused(change_provider)

        def drop_setting():
            with runtime.begin() as inner:
                inner.execute(t.setting.delete().where(t.setting.c.id == "rt-setting-1"))

        _refused(drop_setting)
    with runtime.begin() as conn:
        conn.execute(t.link.insert().values(
            id="rt-link-1", company_id=company_id, provider="stripe", invoice_number="INV-2026-00031",
            customer_id=party, currency="USD", amount="12.00", idempotency_key="rt-key-1",
            provider_link_id=None, url=None, state="unknown", off_confirmed=None,
            created_at=MOMENT, changed_at=MOMENT))
        conn.execute(t.link.update().where(t.link.c.id == "rt-link-1").values(
            provider_link_id="plink-rt-1", url="https://pay.stripe.test/rt-1",
            state="made", changed_at=MOMENT))

        def change_amount():
            with runtime.begin() as inner:
                inner.execute(t.link.update().where(t.link.c.id == "rt-link-1").values(amount="13.00"))

        _refused(change_amount)

        def drop_link():
            with runtime.begin() as inner:
                inner.execute(t.link.delete().where(t.link.c.id == "rt-link-1"))

        _refused(drop_link)
    with runtime.begin() as conn:
        conn.execute(t.provider_state.insert().values(
            id="rt-state-1", company_id=company_id, provider="stripe", resource="sessions",
            cursor=None, complete_at=None, balance_json=None))
        conn.execute(t.provider_state.update().where(t.provider_state.c.id == "rt-state-1").values(
            cursor="cursor-rt-1", balance_json='{"USD": "0.00"}'))

        def change_resource():
            with runtime.begin() as inner:
                inner.execute(t.provider_state.update().where(
                    t.provider_state.c.id == "rt-state-1").values(resource="refunds"))

        _refused(change_resource)
    with runtime.begin() as conn:
        conn.execute(t.finding.insert().values(
            id="rt-finding-1", company_id=company_id, provider="stripe", kind="paid", object_id="sess-rt-1",
            charge_id=None, link_id="rt-link-1", invoice_number="INV-2026-00031", currency="USD",
            amount=Decimal("12.00"), fee=None, occurred_on=date(2026, 11, 2),
            arrival_on=None, state="staged", posted_ref=None, staged_at=MOMENT, posted_at=None))
        conn.execute(t.finding.update().where(t.finding.c.id == "rt-finding-1").values(
            state="posted", posted_ref="PAY-1", posted_at=MOMENT))

        def change_provider():
            with runtime.begin() as inner:
                inner.execute(t.finding.update().where(
                    t.finding.c.id == "rt-finding-1").values(provider="paypal"))

        _refused(change_provider)
    with engine.connect() as conn:
        assert conn.execute(select(t.setting.c.sandbox).where(
            t.setting.c.id == "rt-setting-1")).scalar_one() is True
        assert conn.execute(select(t.link.c.state).where(
            t.link.c.id == "rt-link-1")).scalar_one() == "made"
