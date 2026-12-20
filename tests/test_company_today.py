from datetime import date, datetime, timezone

import pytest

from erpclaw_core import common


def test_validate_time_zone_accepts_region_city_and_utc():
    for value in ('America/Chicago', 'Pacific/Auckland', 'UTC'):
        assert common.validate_time_zone(value) == value
    assert common.validate_time_zone('Etc/UTC') == 'UTC'


def test_validate_time_zone_rejects_abbreviations_offsets_and_etc_family():
    for value in ('UTC-6', 'GMT+2', 'CST', 'EST', 'CET', 'Etc/GMT+2', 'Etc/Universal',
                  'Etc/Greenwich', 'Etc/Zulu', 'Etc/UCT', '', ' ', 'Mars/Olympus',
                  'right/Europe/Paris', 'posix/America/Chicago', 'US/Central', 'Asia/Calcutta'):
        with pytest.raises(common.Refusal):
            common.validate_time_zone(value)


def test_invalid_stored_zone_blocks_even_with_pin(monkeypatch):
    monkeypatch.setenv('ERPCLAW_TODAY', '2026-11-03')
    for fn in (common.company_today, common.company_now):
        with pytest.raises(common.Refusal):
            fn('Mars/Olympus')
    assert common.company_today(None) == date(2026, 11, 3)


def test_pin_wins_over_valid_zone_but_not_over_invalid_block(monkeypatch):
    monkeypatch.setenv('ERPCLAW_TODAY', '2026-11-03')
    assert common.company_today('America/Chicago') == date(2026, 11, 3)
    assert common.company_now('America/Chicago').date() == date(2026, 11, 3)
    with pytest.raises(common.Refusal):
        common.company_today('US/Central')


def _freeze(monkeypatch, instant):
    monkeypatch.delenv('ERPCLAW_TODAY', raising=False)
    class Frozen(datetime):
        @classmethod
        def now(cls, tz=None):
            return instant.astimezone(tz) if tz else instant.replace(tzinfo=None)
    monkeypatch.setattr(common, 'datetime', Frozen)


def test_evening_central_is_still_13_nov(monkeypatch):
    _freeze(monkeypatch, datetime(2026, 11, 14, 5, 30, tzinfo=timezone.utc))
    assert common.company_today('America/Chicago') == date(2026, 11, 13)


def test_dst_spring_forward_central_date(monkeypatch):
    _freeze(monkeypatch, datetime(2026, 3, 8, 5, 30, tzinfo=timezone.utc))
    assert common.company_today('America/Chicago') == date(2026, 3, 7)


def test_dst_fall_back_central_date(monkeypatch):
    _freeze(monkeypatch, datetime(2026, 11, 1, 4, 30, tzinfo=timezone.utc))
    assert common.company_today('America/Chicago') == date(2026, 10, 31)


def test_ahead_of_utc_auckland_is_next_day(monkeypatch):
    _freeze(monkeypatch, datetime(2026, 1, 15, 11, 30, tzinfo=timezone.utc))
    assert common.company_today('Pacific/Auckland') == date(2026, 1, 16)


def test_migration_adds_nullable_time_zone_without_touching_ready_check(engine):
    from sqlalchemy import inspect
    from erpclaw_core import models
    assert 'time_zone' in {c['name'] for c in inspect(engine).get_columns('company')}
    assert models.company.c.time_zone.nullable


@pytest.mark.postgres_only("migration history")
def test_ready_check_sql_unchanged_after_upgrade(engine):
    from conftest import drop_everything
    from sqlalchemy import text
    from erpclaw_core.migrate import upgrade
    drop_everything(engine)
    with engine.begin() as conn:
        upgrade(conn, '0021')
        query = text("SELECT pg_get_constraintdef(oid) FROM pg_constraint WHERE conname = 'ck_company_ready'")
        before = conn.execute(query).scalar_one()
        upgrade(conn, 'core@head')
        assert conn.execute(query).scalar_one() == before
        assert 'time_zone' in {c['name'] for c in __import__('sqlalchemy').inspect(conn).get_columns('company')}


def test_zone_validation_fallback_when_zone_lists_are_unavailable(monkeypatch):
    monkeypatch.setattr(common, '_zone_source_paths', lambda: ())
    common._canonical_zones.cache_clear()
    try:
        assert common.validate_time_zone('America/Chicago') == 'America/Chicago'
        for value in ('right/Europe/Paris', 'posix/America/Chicago', 'US/Central',
                      'SystemV/CST6CDT', 'Etc/Universal', 'Mars/Olympus'):
            with pytest.raises(common.Refusal):
                common.validate_time_zone(value)
        assert common.validate_time_zone('UTC') == 'UTC'
    finally:
        common._canonical_zones.cache_clear()


def test_company_ctx_today_is_the_company_date(engine, monkeypatch):
    from sqlalchemy import update
    from erpclaw_core import models as m
    _freeze(monkeypatch, datetime(2026, 11, 14, 5, 30, tzinfo=timezone.utc))
    with engine.begin() as conn:
        conn.execute(update(m.company).values(time_zone='America/Chicago'))
        assert common.company_ctx(conn).today == date(2026, 11, 13)
        monkeypatch.setenv('ERPCLAW_TODAY', '2026-11-03')
        assert common.company_ctx(conn).today == date(2026, 11, 3)
        monkeypatch.delenv('ERPCLAW_TODAY')
        conn.execute(update(m.company).values(time_zone=None))
        assert common.company_ctx(conn).today == date.today()
        monkeypatch.setattr(common, 'company_today', lambda zone: pytest.fail('unexpected clock read'))
        assert common.company_ctx(conn, business_date=date(2026, 10, 1)).today == date(2026, 10, 1)
