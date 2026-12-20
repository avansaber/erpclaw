import pytest


@pytest.mark.postgres_only(reason="migration history")
def test_upgrade_keeps_every_amount_and_date_null_zone(engine):
    from backup.backup_support import snapshot, upgradeable_books
    from erpclaw_core.migrate import upgrade
    upgradeable_books(engine, '0021', 'sales_0004')
    before = snapshot(engine)
    assert before['posting'] and before['ledger_entry'] and before['sales_invoice']
    with engine.begin() as conn:
        upgrade(conn, 'core@head')
    after = snapshot(engine)
    assert all(row['time_zone'] is None for row in after['company'])
    for name, rows in before.items():
        if name == 'alembic_version':
            continue
        if name == 'currency':
            # Migration 0028 seeds the full ISO list on the way to head; the seed order
            # changes, so match by code: every old row survives byte for byte.
            after_by_code = {row['code']: row for row in after[name]}
            assert len(after[name]) >= len(rows), name
            for row in rows:
                assert after_by_code.get(row['code']) == row, name
            continue
        assert [{k: row[k] for k in old} for old, row in zip(rows, after[name])] == rows, name


def test_ready_company_with_a_zone_keeps_its_posted_dates(engine):
    from bookdiff import snapshot
    from sqlalchemy import text
    with engine.begin() as conn:
        conn.execute(text('UPDATE company SET time_zone = NULL'))
    before = snapshot(engine)
    with engine.begin() as conn:
        conn.execute(text("UPDATE company SET time_zone = 'America/Chicago'"))
    after = snapshot(engine)
    for table in set(before) - {'company'}:
        assert after[table] == before[table], table
