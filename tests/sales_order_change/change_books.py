"""Books for the order change tests: a fresh company with service items.

Each test gets a fresh copy of the books, so the setup below touches only its
own copy.
"""
from __future__ import annotations

from sqlalchemy import text

from conftest import IS_SQLITE_RUN, empty_books, holds_a_company

from erpclaw_core import approvals
from erpclaw_core import models as m
from erpclaw_core.common import company_ctx, new_id
from erpclaw_core.plugins import REGISTRY
from erpclaw_core.setup import create_company


def ensure_registered(monkeypatch=None) -> None:
    """The change contract, in the registry for these tests only."""
    import sys

    from erpclaw_sales import order_change as oc

    if monkeypatch is not None:
        monkeypatch.setitem(REGISTRY.contracts, "change_sales_order", oc.CHANGE_SALES_ORDER)
        monkeypatch.setitem(REGISTRY.contract_plugin, "change_sales_order", "sales")
    elif "change_sales_order" not in REGISTRY.contracts:
        REGISTRY.contracts["change_sales_order"] = oc.CHANGE_SALES_ORDER
        REGISTRY.contract_plugin["change_sales_order"] = "sales"
    conftest = sys.modules.get("conftest")
    if conftest is not None:
        try:
            contracts = conftest.RELEASED[0]
            if "change_sales_order" not in contracts:
                if monkeypatch is not None:
                    monkeypatch.setitem(contracts, "change_sales_order", None)
                else:
                    contracts["change_sales_order"] = None
        except Exception:  # noqa: BLE001 - the suite without that list runs as before
            pass


def ensure_revision_schema(engine) -> None:
    """The books hold the order revision columns and table; refuse loudly when they do not."""
    from sqlalchemy import inspect

    with engine.connect() as conn:
        insp = inspect(conn)
        cols = ({c["name"] for c in insp.get_columns("sales_order")}
                if insp.has_table("sales_order") else set())
        has_table = insp.has_table("sales_order_revision")
    if "revision" not in cols or not has_table:
        raise RuntimeError("the books lack the order revision columns")


class Books:
    def __init__(self, engine, name: str = "Change Co"):
        if IS_SQLITE_RUN and holds_a_company(engine):
            engine = empty_books()
        self.engine = engine
        self.company = create_company(engine, f"{name} {new_id()[:8]}")
        ensure_revision_schema(engine)
        self.ids: dict[str, str] = {}

    def ctx(self, conn):
        return company_ctx(conn, company_id=self.company)

    def customer(self, name: str) -> str:
        with self.engine.begin() as conn:
            self.ids[name] = new_id()
            conn.execute(m.party.insert().values(id=self.ids[name], company_id=self.company, kind="customer",
                                                 name=name))
        return self.ids[name]

    def item(self, name: str, rate: str, status: str = "active") -> str:
        with self.engine.begin() as conn:
            iid = new_id()
            conn.execute(m.item.insert().values(id=iid, company_id=self.company, name=name, unit="unit",
                                                standard_rate=rate, status=status))
        self.ids[name] = iid
        return iid

    def run(self, contract: str, **args):
        card = approvals.propose(self.engine, REGISTRY.contracts[contract], args, company_id=self.company)
        if card.status != "card":
            return card, card
        return card, approvals.approve(self.engine, card.approval_id, card.digest)

    def propose(self, contract: str, **args):
        return approvals.propose(self.engine, REGISTRY.contracts[contract], args, company_id=self.company)
