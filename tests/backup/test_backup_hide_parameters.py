"""The backup engines hide their parameters.

Every create_engine in core/backup.py uses hide_parameters=True, as the
runtime engine does, so a database error never logs books data (SQL parameters).
"""
from __future__ import annotations

import ast
import logging
import secrets
from pathlib import Path

import pytest
from sqlalchemy import text

SECRET = "hidden-password"


def test_backup_py_every_engine_hides_parameters():
    root = Path(__file__).resolve().parents[2]
    tree = ast.parse((root / "packages/erpclaw-core/src/erpclaw_core/backup.py").read_text())
    calls = [n for n in ast.walk(tree) if isinstance(n, ast.Call)
             and isinstance(n.func, ast.Name) and n.func.id == "create_engine"]
    assert len(calls) >= 7, f"expected at least the 7 backup engines, found {len(calls)}"
    missing = [n.lineno for n in calls
               if not any(k.arg == "hide_parameters" and isinstance(k.value, ast.Constant)
                          and k.value.value is True for k in n.keywords)]
    assert missing == [], f"create_engine without hide_parameters=True at lines {missing}"


@pytest.mark.postgres_only("created databases")
def test_backup_engine_error_hides_statement_parameters(caplog):
    from conftest import PG_URL

    from erpclaw_core.backup import NewPostgresDatabase, _PostgresStage

    target_name = f"erpclaw_hideparams_{secrets.token_hex(4)}_test"
    stage = _PostgresStage(NewPostgresDatabase(server_url=PG_URL, name=target_name),
                           digest="hide_a-test-digest")
    try:
        with caplog.at_level(logging.ERROR, logger="hide_a"):
            with pytest.raises(Exception):
                try:
                    with stage.admin.connect() as conn:
                        conn.execute(
                            text("SELECT * FROM erpclaw_missing_table_hide_a WHERE code = :code"),
                            {"code": SECRET},
                        )
                except Exception:
                    logging.getLogger("hide_a").exception("backup admin failed")
                    raise
        assert SECRET not in caplog.text
        assert "erpclaw_missing_table_hide_a" in caplog.text
        with caplog.at_level(logging.ERROR, logger="hide_b"):
            with pytest.raises(Exception):
                try:
                    eng = stage.engine()
                    try:
                        with eng.connect() as conn:
                            conn.execute(
                                text("SELECT * FROM erpclaw_missing_table_hide_b WHERE code = :code"),
                                {"code": SECRET},
                            )
                    finally:
                        eng.dispose()
                except Exception:
                    logging.getLogger("hide_b").exception("backup staging failed")
                    raise
        assert SECRET not in caplog.text
        assert "erpclaw_missing_table_hide_b" in caplog.text
    finally:
        try:
            left = stage.cleanup()
            assert left is None, f"staging left: {left}"
        finally:
            stage.close()
