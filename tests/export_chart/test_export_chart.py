"""The chart read: its text equals the export's chart file, byte for byte, and it needs the view right only."""
from __future__ import annotations

import zipfile

from sqlalchemy import func, select

from conftest import file_books

from erpclaw_core import administration, door
from erpclaw_core import models as m
from erpclaw_core.common import company_ctx, new_id
from erpclaw_core.db import data_root
from erpclaw_core.plugins import REGISTRY
from erpclaw_core.setup import create_company

from erpclaw_export.areas import CHART_HEADER
import pytest


def _chart_csv(engine, cid):
    contract = REGISTRY.contracts["export_books"]
    with engine.begin() as conn:
        ctx = company_ctx(conn, company_id=cid, actor="owner")
        out = contract.run(ctx, contract.input_model.model_validate({}))
    path = data_root() / "exports" / out.data["path"]
    with zipfile.ZipFile(path) as archive:
        return archive.read("chart.csv").decode("utf-8")


def _read_chart(engine, cid):
    contract = REGISTRY.contracts["export_chart"]
    with engine.begin() as conn:
        ctx = company_ctx(conn, company_id=cid, actor="owner")
        return contract.run(ctx, contract.input_model.model_validate({}))


def _count(engine, cid):
    with engine.connect() as conn:
        return conn.execute(select(func.count()).select_from(m.account).where(
            m.account.c.company_id == cid)).scalar_one()


def test_chart_text_equals_the_export_file_on_new_books(engine):
    engine = file_books(engine)
    cid = create_company(engine, f"Export chart co {new_id()[:8]}")
    got = _read_chart(engine, cid)
    assert got.data["header"] == list(CHART_HEADER)
    assert got.data["count"] == _count(engine, cid)
    assert got.data["csv"] == _chart_csv(engine, cid)
    assert got.data["csv"].splitlines()[0] == ",".join(CHART_HEADER)
    assert got.text == f"The chart has {got.data['count']} accounts; the CSV follows."
    assert got.data["csv"].endswith("\n")


def test_chart_text_equals_the_export_file_after_an_add(engine):
    from erpclaw_core import approvals

    engine = file_books(engine)
    cid = create_company(engine, f"Export chart add co {new_id()[:8]}")
    proposed = approvals.propose(engine, REGISTRY.contracts["add_account"],
                                 {"name": "Lathe", "parent": "1000", "number": "1520"},
                                 company_id=cid)
    assert proposed.status == "card", (proposed.status, proposed.text)
    done = approvals.approve(engine, proposed.approval_id, proposed.digest)
    assert done.status == "committed", (done.status, done.text)
    got = _read_chart(engine, cid)
    assert got.data["csv"] == _chart_csv(engine, cid)
    assert got.data["count"] == _count(engine, cid)


@pytest.mark.postgres_only("roles and grants")
def test_a_viewer_without_export_reads_the_chart(engine):
    with engine.begin() as conn:
        cid = conn.execute(select(m.company.c.id)).scalar_one()
        administration.add_principal(conn, "Theo", ["view"], [cid])
    viewer = door.person(engine, "Theo")
    names = [entry["function"]["name"] for entry in door.tools(engine, viewer)]
    assert "export_chart" in names
    assert "export_books" not in names
    read = door.act(engine, "export_chart", {}, viewer)
    assert read["kind"] == "read", read
    assert read["data"]["header"] == list(CHART_HEADER)
