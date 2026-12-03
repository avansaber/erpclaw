"""CSV uploads are held only while the move-in plugin is on."""
from __future__ import annotations

import pytest

from erpclaw_core import uploads
from erpclaw_core.common import Refusal, company_ctx
from erpclaw_core.plugins import disable_plugin, enable_plugin

CSV = b"Customer,Open Balance\nHarborlight,1200.00\n"


def test_hold_takes_csv_only_while_move_in_is_on(engine):
    with engine.begin() as conn:
        row = uploads.hold(company_ctx(conn), "owner", "customers.csv", CSV)
        assert row["media_type"] == "text/csv"
        assert row["size"] == len(CSV)
    with engine.begin() as conn:
        disable_plugin(conn, "move_in")
    try:
        with engine.begin() as conn, pytest.raises(Refusal):
            uploads.hold(company_ctx(conn), "owner", "customers.csv", CSV)
    finally:
        with engine.begin() as conn:
            try:
                enable_plugin(conn, "move_in")
            except Refusal:
                pass
