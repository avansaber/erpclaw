"""Move-in rows back up and restore with the books, at their recorded revision."""
from __future__ import annotations

import sys
from datetime import date
from pathlib import Path
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "backup"))

from sqlalchemy import select  # noqa: E402

from backup_support import open_target, pg_new, snapshot  # noqa: E402  (a fixture)

import erpclaw_move_in.tables as t  # noqa: E402
from erpclaw_core import backup_reflect, restore_upgrade  # noqa: E402
from erpclaw_core import models as m  # noqa: E402
from erpclaw_core.common import new_id, now  # noqa: E402
from erpclaw_core.migrate import applied_revisions  # noqa: E402
from erpclaw_core.plugins import check_installed  # noqa: E402

TABLES = ("movein_batch", "movein_row", "movein_signoff")


@pytest.mark.postgres_only("created databases")
def test_movein_rows_restore_with_the_books(engine, tmp_path, pg_new):
    with engine.begin() as conn:
        cid = conn.execute(select(m.company.c.id).order_by(m.company.c.id).limit(1)).scalar_one()
        bid = new_id()
        conn.execute(t.batch.insert().values(
            id=bid, company_id=cid, number=1, kind="balances", file_name="trial.csv",
            file_sha256="d" * 64, source="spreadsheet", row_count=4, object_count=0,
            debit="23950.50", credit="23950.50", plug="-2869.75",
            batch_date=date(2026, 1, 1), created_by="owner", created_at=now()))
        conn.execute(t.batch_row.insert().values(
            id=new_id(), company_id=cid, batch_id=bid, row_no=2, label="1010",
            debit="23950.50", row_role="posted"))
        conn.execute(t.signoff.insert().values(
            id=new_id(), company_id=cid, signed_on=date(2026, 1, 1), moved="-2869.75",
            created_by="owner", created_at=now()))
    before = snapshot(engine)
    backup_reflect.backup(engine, tmp_path / "backup")
    target = pg_new()
    restore_upgrade.restore(tmp_path / "backup", target)
    restored = open_target(target)
    try:
        after = snapshot(restored)
        for name in TABLES:
            assert after[name] == before[name], name
            assert after[name] != []
        with restored.connect() as conn:
            assert "move_in_0001" in applied_revisions(conn)
        check_installed(restored)
    finally:
        restored.dispose()
