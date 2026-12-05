"""The serial suites' books: the stock fixture books with one item marked as tracked by serial number, and a card
driver for each planted contract."""
from __future__ import annotations

import dataclasses
import sys
from datetime import date
from pathlib import Path

_TESTS = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(_TESTS / "stock"))

from sqlalchemy import func, select  # noqa: E402

from erpclaw_core import approvals, ledger  # noqa: E402
from erpclaw_core import models as m  # noqa: E402
from erpclaw_core.plugins import REGISTRY  # noqa: E402
from erpclaw_stock import service as stock  # noqa: E402
from erpclaw_stock import tables as t  # noqa: E402
from service_plugins import install  # noqa: E402
from stock_fixtures import Books  # noqa: E402

import serial_consumer as trade  # noqa: E402

DAY = date(2026, 11, 15)

def install_serial(monkeypatch, engine, numbers: bool = True) -> None:
    """The planted consumer of the serial seams, for one test. With `numbers` the stock plugin declares the
    consumer's number lookup as an optional use, so a serial's refusal names the consumer's document by its
    number; without it, by its kind."""
    install(monkeypatch, engine, trade.plugin())
    if numbers:
        stock_plugin = REGISTRY.plugins["stock"]
        manifest = stock_plugin.manifest.model_copy(update={
            "uses": [*stock_plugin.manifest.uses, f"{trade.NAME}.{trade.NUMBERS.name}?"]})
        monkeypatch.setitem(REGISTRY.plugins, "stock", dataclasses.replace(stock_plugin, manifest=manifest))
        monkeypatch.setattr(REGISTRY, "order", [*REGISTRY.order, trade.NAME])  # the lookup asks in plugin order


def case(name="serials", currency="USD", method="fifo", warehouses=None, items=None):
    books = {"currency": currency,
             "warehouses": warehouses or {"@wh:main": {"name": "Main Warehouse", "account": "@acct:inv"}},
             "items": items or {"@item:pump": {"method": method}}}
    return {"name": name, "books": books, "before": []}


def mark_tracked(books: Books, item: str = "@item:pump", **marks) -> None:
    """Mark the item as tracked by serial number (and any other marks given) through the item card, as its owner
    does."""
    with books.engine.connect() as conn:
        name = conn.execute(select(m.item.c.name).where(m.item.c.company_id == books.company,
                                                        m.item.c.id == books.sym(item))).scalar_one()
    card = approvals.propose(books.engine, REGISTRY.contracts["change_item"],
                             {"item": name, "serial_tracked": True, **marks}, company_id=books.company)
    assert card.status == "card", card
    assert approvals.approve(books.engine, card.approval_id, card.digest).status == "committed"


def make_books(engine, seed_case=None, marked: bool = True) -> Books:
    books = Books(engine, seed_case or case())
    if marked:
        mark_tracked(books)
    return books


def _play(books: Books, contract: str, args: dict) -> dict:
    real = books.resolve(args)
    card = approvals.propose(books.engine, REGISTRY.contracts[contract], real, company_id=books.company)
    assert card.status == "card", card
    out = approvals.approve(books.engine, card.approval_id, card.digest)
    assert out.status == "committed", (out.status, out.text, out.data)
    return out.data


def receive(books: Books, voucher: str, lines: list[dict], when: date = DAY) -> dict:
    return _play(books, "receive_serial_goods",
                 {"voucher": voucher, "posting_date": when.isoformat(), "lines": lines})["out"]


def sell(books: Books, voucher: str, lines: list[dict], price: str = "250.00", when: date = DAY) -> dict:
    return _play(books, "sell_serial_goods",
                 {"voucher": voucher, "posting_date": when.isoformat(), "lines": lines,
                  "price": price})["out"]


def credit(books: Books, voucher: str, original: str, line: int, qty: str, serial: str | None = None,
           when: date = DAY) -> dict:
    args = {"voucher": voucher, "posting_date": when.isoformat(), "original_voucher": original,
            "original_line": line, "qty": qty}
    if serial is not None:
        args["serial"] = serial
    return _play(books, "credit_serial_goods", args)["out"]


def sendback(books: Books, voucher: str, original: str, line: int, qty: str, serial: str | None = None,
             when: date = DAY) -> dict:
    args = {"voucher": voucher, "posting_date": when.isoformat(), "original_voucher": original,
            "original_line": line, "qty": qty}
    if serial is not None:
        args["serial"] = serial
    return _play(books, "send_serial_goods_back", args)["out"]


def cancel_sale(books: Books, voucher: str, when: date = DAY) -> dict:
    return _play(books, "cancel_serial_sale", {"voucher": voucher, "reversal_date": when.isoformat()})


def heads_of(books: Books, item: str, warehouse: str) -> dict:
    with books.engine.connect() as conn:
        return dict(conn.execute(select(t.head).where(
            t.head.c.company_id == books.company, t.head.c.item_id == books.sym(item),
            t.head.c.warehouse_id == books.sym(warehouse))).mappings().one())


def entries_of(books: Books, voucher: str) -> list[dict]:
    with books.engine.connect() as conn:
        return [dict(r) for r in conn.execute(select(t.entry).where(
            t.entry.c.company_id == books.company, t.entry.c.voucher_id == voucher).order_by(
            t.entry.c.seq)).mappings()]


def serial_ids_of(books: Books, voucher: str) -> list:
    return [r["serial_id"] for r in entries_of(books, voucher)]


def serial_numbers_of(books: Books) -> list[str]:
    with books.engine.connect() as conn:
        return list(conn.execute(select(t.serial.c.number).where(t.serial.c.company_id == books.company)
                                 .order_by(t.serial.c.number)).scalars())


def snapshot(books: Books) -> tuple:
    with books.engine.connect() as conn:
        counts = tuple(conn.execute(select(func.count()).select_from(tbl)).scalar() for tbl in t.TABLES)
        heads = tuple(conn.execute(select(t.head.c.id, t.head.c.last_seq, t.head.c.qty, t.head.c.value).where(
            t.head.c.company_id == books.company).order_by(t.head.c.id)).all())
        postings = conn.execute(select(func.count()).select_from(m.posting).where(
            m.posting.c.company_id == books.company)).scalar()
    return counts, heads, postings


def verify(books: Books) -> None:
    with books.engine.connect() as conn:
        ctx = books.ctx(conn)
        assert conn.execute(select(func.count()).select_from(t.entry).where(
            t.entry.c.company_id == books.company)).scalar() > 0  # an empty company is not a pass
        assert stock.verify_stock(ctx) == []


def postings_of(books: Books, voucher_type: str, voucher: str) -> list:
    with books.engine.connect() as conn:
        ctx = books.ctx(conn)
        posting = ledger.posting_for_voucher(ctx, voucher_type, voucher)
        le = m.ledger_entry
        return [(r.account_id, r.debit, r.credit) for r in conn.execute(
            select(le.c.account_id, le.c.debit, le.c.credit).where(
                le.c.posting_id == posting["id"]).order_by(le.c.line_no)).mappings()]
