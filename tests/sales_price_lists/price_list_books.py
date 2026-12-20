"""Books for the price list tests: a fresh company with customers and service items, and cards run."""
from __future__ import annotations

from conftest import IS_SQLITE_RUN, empty_books, holds_a_company

from erpclaw_core import approvals
from erpclaw_core import models as m
from erpclaw_core.common import company_ctx, new_id
from erpclaw_core.plugins import REGISTRY
from erpclaw_core.setup import create_company


class Books:
    def __init__(self, engine, name: str = "Price List Co"):
        if IS_SQLITE_RUN and holds_a_company(engine):
            engine = empty_books()
        self.engine = engine
        self.company = create_company(engine, f"{name} {new_id()[:8]}")
        self.ids: dict[str, str] = {}

    def ctx(self, conn):
        return company_ctx(conn, company_id=self.company)

    def customer(self, name: str) -> str:
        with self.engine.begin() as conn:
            self.ids[name] = new_id()
            conn.execute(m.party.insert().values(id=self.ids[name], company_id=self.company,
                                                 kind="customer", name=name))
        return self.ids[name]

    def item(self, name: str, rate: str) -> str:
        with self.engine.begin() as conn:
            iid = new_id()
            conn.execute(m.item.insert().values(id=iid, company_id=self.company, name=name,
                                                unit="each", standard_rate=rate))
        self.ids[name] = iid
        return iid

    def run(self, contract: str, **args):
        card = approvals.propose(self.engine, REGISTRY.contracts[contract], args, company_id=self.company)
        if card.status != "card":
            return card, card
        return card, approvals.approve(self.engine, card.approval_id, card.digest)

    def propose(self, contract: str, **args):
        return approvals.propose(self.engine, REGISTRY.contracts[contract], args, company_id=self.company)
