"""A pack and the slip run as the runtime login end to end: its grants cover the new package and its lines, and the
lock on the pick; and it still may not change a package or a packed line once written."""
from __future__ import annotations

import pytest
from sqlalchemy.exc import DBAPIError

from erpclaw_core import approvals
from erpclaw_core.common import company_ctx
from erpclaw_core.db import make_engine, metadata
from erpclaw_core.plugins import REGISTRY
from packing_books import fresh, packages, pick_row, picked


@pytest.fixture
def rt(engine, runtime_login):
    eng = make_engine(runtime_login)
    yield eng
    eng.dispose()


@pytest.mark.postgres_only("roles and grants")
def test_a_pack_and_its_slip_run_as_the_runtime_login(engine, rt):
    b = fresh(engine)
    number = picked(b, "Acme Corporation", ("Widget", "30"))
    card = approvals.propose(rt, REGISTRY.contracts["pack_pick"],
                             {"pick": number, "lines": [{"item": "Widget", "quantity": "30"}], "barcode": "BOX-1",
                              "close": True}, company_id=b.company)
    assert card.status == "card", card.text
    out = approvals.approve(rt, card.approval_id, card.digest)
    assert out.status == "committed", out.text
    assert out.data == {"number": "PKG-2026-00001"}
    [box] = packages(b)
    assert (box["status"], box["barcode"], [q for _, _, q in box["lines"]]) == ("closed", "BOX-1", ["30"])
    assert pick_row(b, number)["status"] == "picked"  # packing leaves the pick as it was

    contract = REGISTRY.contracts["get_packing_slip"]
    with rt.connect() as conn:
        got = contract.run(company_ctx(conn, company_id=b.company), contract.input_model.model_validate(
            {"pick": number}))
    assert got.data == {"pick": number, "count": 1}

    package, line = metadata.tables["warehouse_package"], metadata.tables["warehouse_package_line"]
    with rt.begin() as conn:
        for statement in (package.update().where(package.c.company_id == b.company).values(status="open"),
                          line.update().where(line.c.company_id == b.company).values(qty="1"),
                          line.delete().where(line.c.company_id == b.company)):
            with pytest.raises(DBAPIError, match="permission denied"):
                with conn.begin_nested():
                    conn.execute(statement)
