"""A database error is logged without its parameters.

The server logs every failed tool call with the full exception
(`server/tools.py: failure_result`). The log must hold the SQL but not the
books data carried in the statement's parameters, so the engine opens the
database with `hide_parameters=True`.
"""
from __future__ import annotations

import logging

import pytest
from sqlalchemy import text

SECRET = "t410-secret-customer-value-7f3a9c"


def test_database_error_log_hides_statement_parameters(engine, caplog):
    """A database error in a statement with a parameter is logged without the parameter's value."""
    with caplog.at_level(logging.ERROR, logger="hide"):
        with pytest.raises(Exception):
            try:
                with engine.connect() as conn:
                    conn.execute(
                        text("SELECT * FROM erpclaw_missing_table_hide WHERE code = :code"),
                        {"code": SECRET},
                    )
            except Exception:
                logging.getLogger("hide").exception("tool test_action failed")
                raise
    assert SECRET not in caplog.text  # fails on main: SQLAlchemy renders [parameters: {...}]
    assert "erpclaw_missing_table_hide" in caplog.text  # premise: the SQL itself is still logged
