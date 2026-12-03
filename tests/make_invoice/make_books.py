"""Books for the make-invoice tests: a fresh company on a 2026 start, its customers and items, the temporary
opening account, and the planted maker plugin installed. Cards play through the door or the approvals; masters and
the opening account are written directly, as the other test books do.
"""
from __future__ import annotations

from datetime import date
from decimal import Decimal

import pytest
from sqlalchemy import select

from erpclaw_core import approvals, db, door, setup
from erpclaw_core import models as m
from erpclaw_core.common import company_ctx, new_id
from erpclaw_core.masters import create_item, create_party
from erpclaw_core.plugins import REGISTRY
from erpclaw_stock import service as stock
from erpclaw_stock.service import Trusted
from tests.conftest import drop_everything, empty_books

import maker_plugin

D = Decimal


def play(eng, owner, action, fields, day=None, monkeypatch=None):
    if day is not None:
        monkeypatch.setenv("ERPCLAW_TODAY", day)
    card = door.act(eng, action, dict(fields), owner)
    assert card["kind"] == "card", card
    posted = door.approve(eng, card["card_id"], card["digest"], owner)
    assert posted["kind"] == "posted", posted
    if day is not None:
        monkeypatch.setenv("ERPCLAW_TODAY", "2026-10-26")
    return card, posted


class Books:
    """One company's books, with names mapped to ids."""

    def __init__(self, engine, owner, monkeypatch, name: str = "Harborlight Trading"):
        self.engine = engine
        self.owner = owner
        self.monkeypatch = monkeypatch
        play(engine, owner, "set_up_company",
             {"name": name, "currency": "USD", "fiscal_year_start_month": 1, "date_order": "MDY",
              "time_zone": "UTC", "books_start": "2026-01-01"}, None, monkeypatch)
        with engine.connect() as conn:
            self.company = conn.execute(select(m.company.c.id)).scalar_one()
        self.ids: dict[str, str] = {}

    def ctx(self, conn):
        return company_ctx(conn, company_id=self.company)

    def customer(self, name: str, email: str | None = None) -> str:
        with self.engine.begin() as conn:
            pid = create_party(self.ctx(conn), "customer", name, email or f"{new_id()[:8]}@example.com")
        self.ids[name] = pid
        return pid

    def item(self, name: str, rate: str) -> str:
        with self.engine.begin() as conn:
            iid = create_item(self.ctx(conn), name, D(rate))
        self.ids[name] = iid
        return iid

    def warehouse(self, name: str, default: bool = False) -> str:
        with self.engine.begin() as conn:
            self.ids[name] = stock.create_warehouse(self.ctx(conn), name, None, default=default)
        return self.ids[name]

    def stock_item(self, name: str, rate: str, warehouse: str | None = None) -> str:
        with self.engine.begin() as conn:
            ctx = self.ctx(conn)
            iid = create_item(ctx, name, D(rate))
            stock.make_stock_item(ctx, iid, "moving_average",
                                  self.ids[warehouse] if warehouse else None)
        self.ids[name] = iid
        return iid

    def receive(self, item: str, warehouse: str, qty: str, rate: str, when: date) -> None:
        trusted = Trusted("the make-invoice tests' starting stock")
        with self.engine.begin() as conn:
            ctx = self.ctx(conn)
            stock.receive(ctx, f"pr-{new_id()[:8]}", self.ids[item], self.ids[warehouse], qty, rate, when,
                          trusted=trusted)
            trusted.verify(ctx)

    def opening_account(self) -> str:
        """The company's temporary opening account, 1910 with the clearing role (new books already carry it)."""
        with self.engine.begin() as conn:
            found = conn.execute(select(m.account.c.id).where(
                m.account.c.company_id == self.company, m.account.c.number == "1910")).scalar_one_or_none()
            if found is not None:
                aid = found
            else:
                parent = conn.execute(select(m.account.c.id).where(
                    m.account.c.company_id == self.company, m.account.c.number == "1000")).scalar_one()
                aid = new_id()
                conn.execute(m.account.insert().values(
                    id=aid, company_id=self.company, number="1910", name="Temporary Opening",
                    root_type="asset", account_type="opening_clearing", is_group=False, parent_id=parent,
                    normal_side="debit"))
        self.ids["1910 Temporary Opening"] = aid
        return aid

    def income_account(self, number: str, name: str) -> str:
        with self.engine.begin() as conn:
            parent = conn.execute(select(m.account.c.id).where(
                m.account.c.company_id == self.company, m.account.c.number == "4000")).scalar_one()
            aid = new_id()
            conn.execute(m.account.insert().values(
                id=aid, company_id=self.company, number=number, name=name, root_type="income",
                account_type=None, is_group=False, parent_id=parent, normal_side="credit"))
        self.ids[f"{number} {name}"] = aid
        return aid

    def account_id(self, number: str) -> str:
        with self.engine.connect() as conn:
            return conn.execute(select(m.account.c.id).where(
                m.account.c.company_id == self.company, m.account.c.number == number)).scalar_one()

    def plant(self, monkeypatch, with_check: bool = True):
        from service_plugins import install

        install(monkeypatch, self.engine, maker_plugin.maker(with_check=with_check))
        maker_plugin.ANSWER.update(allow=True, text="")

    def run(self, contract: str, **args) -> approvals.Outcome:
        card = approvals.propose(self.engine, REGISTRY.contracts[contract], args, company_id=self.company)
        return card, approvals.approve(self.engine, card.approval_id, card.digest)

    def make(self, invoices: list[dict]):
        return self.run(maker_plugin.CARD, invoices=invoices)

    def preview(self, invoices: list[dict]):
        card = approvals.propose(self.engine, REGISTRY.contracts[maker_plugin.CARD], {"invoices": invoices},
                                 company_id=self.company)
        assert card.status == "card", (card.status, card.text)
        return card

    def invoice(self, number: str) -> dict:
        from erpclaw_sales import tables as t

        with self.engine.connect() as conn:
            return dict(conn.execute(select(t.invoice).where(
                t.invoice.c.company_id == self.company, t.invoice.c.number == number)).mappings().one())

    def posting(self, voucher_type: str, voucher_id: str) -> list[tuple]:
        """(account number, party name, debit, credit) for a voucher's posting, by account number then side."""
        le, p, a, party = m.ledger_entry, m.posting, m.account, m.party
        with self.engine.connect() as conn:
            rows = conn.execute(select(a.c.number, party.c.name, le.c.debit, le.c.credit)
                                .join(p, p.c.id == le.c.posting_id).join(a, a.c.id == le.c.account_id)
                                .outerjoin(party, party.c.id == le.c.party_id)
                                .where(p.c.company_id == self.company, p.c.voucher_type == voucher_type,
                                       p.c.voucher_id == voucher_id)).all()
        return sorted((r.number, r.name, r.debit, r.credit) for r in rows)


@pytest.fixture
def books(monkeypatch):
    """Fresh books for each make-invoice test (a fixture the tests import by name)."""
    eng = empty_books()
    try:
        setup.create_own_books(eng)
        db.mark_demo(eng, db.EVAL_MARK)
        owner = door.person(eng)
        yield Books(eng, owner, monkeypatch)
    finally:
        drop_everything(eng)
        eng.dispose()
