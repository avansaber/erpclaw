"""Warehouse ownership is enforced at insertion and when restoring books."""
import json
from datetime import datetime, timezone

import pytest
from sqlalchemy import select, text
from sqlalchemy.exc import DBAPIError

from conftest import PG_URL
from erpclaw_core import backup as bk, models as m
from erpclaw_core.common import company_ctx, new_id
from erpclaw_core.db import make_engine
from erpclaw_core.plugins import REGISTRY
from erpclaw_core.setup import create_company
from erpclaw_manufacturing.tables import revision
from erpclaw_stock import service as stock
from test_backup import _rewrite, _target, _nothing_left, _drop_made


@pytest.fixture(autouse=True)
def cleanup_restores():
    yield
    _drop_made()


@pytest.fixture
def references(engine):
    with engine.connect() as conn:
        owner = company_ctx(conn).company_id
    other = create_company(engine, 'Other company')
    with engine.begin() as conn:
        ctx = company_ctx(conn, company_id=owner)
        own = stock.create_warehouse(ctx, 'Own warehouse')
        other_wh = stock.create_warehouse(company_ctx(conn, company_id=other), 'Other warehouse')
        item = new_id()
        conn.execute(m.item.insert().values(id=item, company_id=ctx.company_id, name='Product', unit='unit', standard_rate='1'))
        return ctx.company_id, item, own, other_wh


def row(references, warehouse):
    company, item, _, _ = references
    return dict(id=new_id(), company_id=company, finished_item_id=item, warehouse_id=warehouse,
                rev_no=1, created_at=datetime.now(timezone.utc))


@pytest.mark.parametrize('kind', ['missing', 'other', 'own'])
@pytest.mark.postgres_only("more than one company in one books file")
def test_runtime_insert_checks_warehouse(engine, runtime_login, references, kind):
    warehouse = {'missing': new_id(), 'other': references[3], 'own': references[2]}[kind]
    rt = make_engine(runtime_login)
    try:
        if kind == 'own':
            with rt.begin() as conn:
                conn.execute(revision.insert().values(**row(references, warehouse)))
            with engine.connect() as conn:
                assert conn.execute(select(revision.c.warehouse_id)).scalar_one() == warehouse
        else:
            with pytest.raises(DBAPIError):
                with rt.begin() as conn:
                    conn.execute(revision.insert().values(**row(references, warehouse)))
    finally:
        rt.dispose()


@pytest.mark.parametrize('kind', ['missing', 'other'])
@pytest.mark.postgres_only("more than one company in one books file")
def test_restore_and_verify_reject_invalid_warehouse(engine, references, tmp_path, kind):
    invalid = new_id() if kind == 'missing' else references[3]
    with engine.begin() as conn:
        conn.execute(revision.insert().values(**row(references, references[2])))
    path = tmp_path / 'backup'
    bk.backup(engine, path)
    def tamper(lines):
        data = [json.loads(line) for line in lines]
        data[0]['warehouse_id'] = invalid
        return [json.dumps(r, separators=(',', ':'), ensure_ascii=False) for r in data]
    _rewrite(path, 'mfg_bom_rev', tamper)
    target = _target()
    with pytest.raises(bk.BackupRefused, match='warehouse'):
        bk.restore(path, target)
    _nothing_left(target)
    # Verify only performs integrity checks after the backup matches the target.
    with engine.begin() as conn:
        conn.execute(text('ALTER TABLE mfg_bom_rev DISABLE TRIGGER USER'))
        conn.execute(text('UPDATE mfg_bom_rev SET warehouse_id = :warehouse'), {'warehouse': invalid})
        conn.execute(text('ALTER TABLE mfg_bom_rev ENABLE TRIGGER USER'))
        name = conn.execute(text('SELECT current_database()')).scalar_one()
    assert any('warehouse' in message for message in bk.verify(path, bk.NewPostgresDatabase(PG_URL, name)))


@pytest.mark.postgres_only("created databases")
def test_restore_without_manufacturing(engine, monkeypatch, tmp_path):
    from conftest import drop_everything
    drop_everything(engine)
    monkeypatch.setattr(REGISTRY, 'order', [name for name in REGISTRY.order if name != 'manufacturing'])
    create_company(engine, 'Without manufacturing')
    path = tmp_path / 'backup'
    manifest = bk.backup(engine, path)
    assert 'mfg_bom_rev' not in manifest['tables']
    target = _target()
    assert bk.restore(path, target).location == target.name
    assert bk.verify(path, target) == []


def _downgrade_manufacturing(conn):
    from alembic import command
    from erpclaw_core.migrate import config
    command.downgrade(config(conn), 'mfg_0001_bom')


def _warehouse_guard(conn):
    trigger = conn.execute(text("SELECT count(*) FROM pg_trigger WHERE tgname = 'mfg_bom_rev_warehouse' "
                                "AND tgrelid = 'mfg_bom_rev'::regclass AND NOT tgisinternal")).scalar_one()
    function = conn.execute(text("SELECT count(*) FROM pg_proc WHERE proname = 'erpclaw_mfg_bom_warehouse' "
                                 "AND pronamespace = current_schema()::regnamespace")).scalar_one()
    return trigger, function


@pytest.mark.postgres_only("migration history")
def test_manufacturing_warehouse_guard_downgrade_and_upgrade(engine):
    from erpclaw_core.migrate import upgrade
    with engine.begin() as conn:
        assert _warehouse_guard(conn) == (1, 1)
        _downgrade_manufacturing(conn)
        assert _warehouse_guard(conn) == (0, 0)
        upgrade(conn, 'manufacturing@head')
        assert _warehouse_guard(conn) == (1, 1)


@pytest.fixture
def older_manufacturing_backup(engine, references, tmp_path):
    from erpclaw_core import backup_reflect
    with engine.begin() as conn:
        _downgrade_manufacturing(conn)
        conn.execute(revision.insert().values(**row(references, references[2])))
    path = tmp_path / 'older'
    backup_reflect.backup(engine, path)  # the older books lack the kit tables, so they back up from their own schema
    return path


@pytest.mark.postgres_only("migration history")
def test_plain_restore_refuses_older_manufacturing(older_manufacturing_backup):
    target = _target()
    with pytest.raises(bk.BackupRefused, match="not this engine's tables"):  # older books lack the kit tables
        bk.restore(older_manufacturing_backup, target)
    _nothing_left(target)


@pytest.mark.postgres_only("migration history")
def test_restore_with_upgrade_adds_warehouse_guard(older_manufacturing_backup, references):
    from erpclaw_core import restore_upgrade
    from test_backup import _open
    target = _target()
    assert restore_upgrade.restore(older_manufacturing_backup, target).location == target.name
    restored = _open(target)
    try:
        with restored.connect() as conn:
            assert _warehouse_guard(conn) == (1, 1)
        with pytest.raises(DBAPIError):
            with restored.begin() as conn:
                conn.execute(revision.insert().values(**row(references, new_id())))
    finally:
        restored.dispose()
