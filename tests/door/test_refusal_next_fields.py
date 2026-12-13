"""A refusal answer carries the fields of its next action.

Three refusals name both the next action and the fields it takes: installing a
plugin the books hold switched off (switch_on_plugin with the plugin), closing a
year with an unlocked period (lock_periods through the year's last day), and a
rate with no reference while the exchange rates plugin is off (switch_on_plugin
with exchange_rates). The door's answer carries those fields as next_fields,
in the shape of the switch-on answer, so the next call can take them at once.
A refusal that names no fields answers without the key.
"""
from __future__ import annotations

from datetime import date

import pytest
from sqlalchemy import select

from conftest import drop_everything, empty_books
from erpclaw_core import db, door, ledger, plugins
from erpclaw_core import models as m
from erpclaw_core.common import Refusal, company_ctx
from erpclaw_core.setup import create_company

COMPANY = "Next Fields Co"


@pytest.fixture
def year_books():
    eng = empty_books()
    try:
        create_company(eng, COMPANY)  # fiscal years 2025 to 2027, plugins on
        db.mark_demo(eng, db.EVAL_MARK)
        yield eng
    finally:
        drop_everything(eng)
        eng.dispose()


def _ctx(conn):
    return company_ctx(conn, actor="owner", company_name=COMPANY)


def _close_2025(books) -> None:
    """Lock and close 2025, so 2026's close reaches its own period checks."""
    with books.begin() as conn:
        ctx = _ctx(conn)
        ledger.lock_through(ctx, date(2025, 12, 31))
        fy = conn.execute(select(m.fiscal_year.c.id).where(
            m.fiscal_year.c.company_id == ctx.company_id, m.fiscal_year.c.label == 2025)).scalar_one()
        ledger.close_year(ctx, fy)


def _drop_year(books, label: int) -> None:
    with books.begin() as conn:
        ctx = _ctx(conn)
        fy = conn.execute(select(m.fiscal_year.c.id).where(
            m.fiscal_year.c.company_id == ctx.company_id, m.fiscal_year.c.label == label)).scalar_one()
        conn.execute(m.fiscal_period.delete().where(m.fiscal_period.c.fiscal_year_id == fy))
        conn.execute(m.fiscal_year.delete().where(m.fiscal_year.c.id == fy))


def test_restore_then_install_carries_the_plugin(engine):
    # A restore records a plugin the books never had as switched off; the same
    # install row is set here directly, so the test needs no backup.
    with engine.begin() as conn:
        plugins.disable_plugin(conn, "manufacturing")
    with pytest.raises(Refusal) as caught:
        plugins.install_plugin(engine, "manufacturing")
    out = door._refusal_from_raised(engine, None, caught.value, door.person(engine))
    assert (out["kind"], out["code"]) == ("refusal", "plugin_installed"), out
    assert out["text"] == "Manufacturing is not switched on in these books. A card can switch it on."
    assert out["next_action"] == "switch_on_plugin"
    assert out["next_fields"] == {"plugin": "manufacturing"}


def test_year_end_carries_through(year_books):
    _close_2025(year_books)
    out = door.act(year_books, "close_year", {"year": 2026}, door.person(year_books))
    assert (out["kind"], out["code"]) == ("refusal", "periods_not_locked"), out
    assert out["text"] == "Lock every period of the year first: the period starting 01 Jan 2026 is open."
    assert out["next_action"] == "lock_periods"
    assert out["next_fields"] == {"through": "2026-12-31"}


def test_currency_carries_the_plugin(engine, tmp_path, monkeypatch):
    monkeypatch.setenv("ERPCLAW_TODAY", "2026-11-06")
    monkeypatch.setenv("ERPCLAW_OUTSIDE_REPLAY_DIR", str(tmp_path / "replay"))
    with engine.begin() as conn:
        plugins.disable_plugin(conn, "exchange_rates")
    out = door.act(engine, "set_exchange_rate", {"currency": "EUR"}, door.person(engine))
    assert (out["kind"], out["code"]) == ("refusal", "no_reference_rate"), out
    assert out["field"] == "rate"
    assert out["next_action"] == "switch_on_plugin"
    assert out["next_fields"] == {"plugin": "exchange_rates"}


def test_a_refusal_without_next_fields_answers_as_today(year_books):
    _drop_year(year_books, 2027)
    _close_2025(year_books)
    with year_books.begin() as conn:
        ledger.lock_through(_ctx(conn), date(2026, 12, 31))
    out = door.act(year_books, "close_year", {"year": 2026}, door.person(year_books))
    assert (out["kind"], out["code"]) == ("refusal", "no_next_year"), out
    assert out["next_action"] == "open_fiscal_year"
    assert "next_fields" not in out
    assert set(out) == {"kind", "action", "code", "field", "text", "choices", "next_action"}
