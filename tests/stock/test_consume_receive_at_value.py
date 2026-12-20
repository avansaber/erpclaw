"""Stock's consume and receive-at-value pair and their reversal, called through `call_service` as another plugin's
card calls them: the consume returns its inventory credit alone, the receipt keeps its exact total, the reversal
brings stock and the ledger back with no cost of goods sold, and each preview twin checks and writes nothing."""
from __future__ import annotations

from datetime import date
from decimal import Decimal

import pytest
from sqlalchemy import select

from erpclaw_core import approvals
from erpclaw_core import models as m
from erpclaw_core.common import Refusal, company_ctx
from erpclaw_core.plugins import REGISTRY, call_service
from erpclaw_stock import service as stock
from erpclaw_stock import tables as t
from erpclaw_stock.service import Trusted

import kit_consumer as maker
from service_plugins import install  # tests/ is on the path
from conftest import empty_books


D = Decimal
DAY = date(2026, 10, 20)


@pytest.fixture
def books(engine, monkeypatch):
    """The demo books with Main Warehouse, 10 Copper Wire at 2.50 (25.00) and Circuit Board kept in stock, both by
    FIFO, and the planted consumer installed."""
    install(monkeypatch, engine, maker.plugin())
    ids = {}
    with engine.begin() as conn:
        ctx = company_ctx(conn)
        ids["main"] = stock.create_warehouse(ctx, "Main Warehouse", default=True)
        for name in ("Copper Wire", "Circuit Board"):
            ids[name] = conn.execute(select(m.item.c.id).where(m.item.c.company_id == ctx.company_id,
                                                               m.item.c.name == name)).scalar_one()
            stock.make_stock_item(ctx, ids[name], "fifo")
        trusted = Trusted("the consume tests' starting stock")
        stock.receive(ctx, "starting-stock", ids["Copper Wire"], ids["main"], "10", "2.50", date(2026, 10, 1),
                      trusted=trusted)
        trusted.verify(ctx)
    return engine, ids


def picture(engine) -> dict:
    with engine.connect() as conn:
        return {tbl.name: sorted(conn.execute(select(tbl)).all(), key=repr)
                for tbl in (*t.TABLES, m.posting, m.ledger_entry)}


def nets(engine) -> dict[str, Decimal]:
    """Each account type's net debit over the whole ledger."""
    le, a = m.ledger_entry, m.account
    out: dict[str, Decimal] = {}
    with engine.connect() as conn:
        for kind, debit, credit in conn.execute(select(a.c.account_type, le.c.debit, le.c.credit).join(
                a, a.c.id == le.c.account_id)):
            out[kind] = out.get(kind, D(0)) + D(debit) - D(credit)
    return out


def held(engine, ids, name) -> tuple[str, Decimal]:
    with engine.connect() as conn:
        qty, value = stock.on_hand(company_ctx(conn), ids[name], ids["main"])
    return stock.qty_text(qty), value


def make_args(ids, voucher="kit-one", qty="3", value="14.29"):
    return {"voucher": voucher, "posting_date": DAY.isoformat(),
            "consume": [{"item": ids["Copper Wire"], "warehouse": ids["main"], "qty": qty}],
            "receive": {"item": ids["Circuit Board"], "warehouse": ids["main"], "qty": "1000", "value": value}}


def play(engine, contract, args):
    card = approvals.propose(engine, REGISTRY.contracts[contract], args)
    assert card.status == "card", (card.status, card.text)
    out = approvals.approve(engine, card.approval_id, card.digest)
    assert out.status == "committed", (out.status, out.text, out.data)
    return out


def test_consume_and_receive_at_value_then_reverse_them(books):
    """Tests 8, 9 and 10: 3 Copper Wire consumed at their book cost of 7.50 come back as the inventory credit alone,
    with the stock rows written; 1,000 Circuit Board received at 14.29 hold exactly 14.29 in their layer; the two
    reversed through the reversal service, with the posting reversed in the same commit, leave stock and the ledger
    as they were, and no cost-of-goods-sold line is ever posted."""
    engine, ids = books
    with engine.connect() as conn:
        inventory = stock.warehouse(company_ctx(conn), ids["main"])["account_id"]
    before_nets, before = nets(engine), (held(engine, ids, "Copper Wire"), held(engine, ids, "Circuit Board"))
    out = play(engine, "make_planted_kit", make_args(ids))
    used, got = out.data["consumed"], out.data["received"]
    assert used["lines"] == [{"cost": "7.50", "currency": "USD"}]
    assert used["ledger_lines"] == [{"account": inventory, "debit": "0.00", "credit": "7.50", "currency": "USD"}]
    assert got["ledger_lines"] == [{"account": inventory, "debit": "14.29", "credit": "0.00", "currency": "USD"}]
    assert (got["line"]["value"], got["line_no"]) == ("14.29", 2)
    with engine.connect() as conn:
        rows = conn.execute(select(t.entry.c.item_id, t.entry.c.direction, t.entry.c.qty, t.entry.c.value,
                                   t.entry.c.line_no).where(t.entry.c.voucher_id == "kit-one")
                            .order_by(t.entry.c.line_no)).all()
        layer = conn.execute(select(t.layer.c.value).join(t.entry, t.entry.c.id == t.layer.c.entry_id).where(
            t.entry.c.voucher_id == "kit-one")).scalar_one()
    assert [tuple(r) for r in rows] == [(ids["Copper Wire"], "out", D("3"), D("7.50"), 1),
                                        (ids["Circuit Board"], "in", D("1000"), D("14.29"), 2)]
    assert layer == D("14.29")
    assert held(engine, ids, "Copper Wire") == ("7", D("17.50"))
    assert held(engine, ids, "Circuit Board") == ("1000", D("14.29"))
    assert nets(engine).get("cost_of_goods_sold") == before_nets.get("cost_of_goods_sold")

    back = play(engine, "unmake_planted_kit", {"voucher": "kit-one", "reversal_date": DAY.isoformat()})
    assert back.data["out"]["contribution"] == [{"account": inventory, "net": "-6.79", "currency": "USD"}]
    assert (held(engine, ids, "Copper Wire"), held(engine, ids, "Circuit Board")) == (before[0], ("0", D("0")))
    assert nets(engine) == before_nets
    with engine.connect() as conn:
        ctx = company_ctx(conn)
        assert stock.verify_stock(ctx) == []
        kinds = set(conn.execute(select(m.account.c.account_type).join(
            m.ledger_entry, m.ledger_entry.c.account_id == m.account.c.id).join(
            m.posting, m.posting.c.id == m.ledger_entry.c.posting_id).where(
            m.posting.c.voucher_type.in_((maker.VOUCHER, maker.REVERSAL)) | m.posting.c.reverses_posting_id.isnot(
                None))).scalars())
    assert "cost_of_goods_sold" not in kinds and "stock" in kinds


def test_previews_write_nothing(books):
    """Test 14: each preview twin runs every check, stock's own refusals included, and stock and the ledger are the
    same after each; a write service outside an approved card is refused."""
    engine, ids = books
    stamp = {"voucher_type": maker.VOUCHER, "voucher": "kit-two", "posting_date": DAY.isoformat()}
    consume = {**stamp, "lines": [{"item": ids["Copper Wire"], "warehouse": ids["main"], "qty": "4"}]}
    receive = {**stamp, "line": {"item": ids["Circuit Board"], "warehouse": ids["main"], "qty": "2", "value": "0.01"}}
    before = picture(engine)
    with engine.begin() as conn:
        ctx = company_ctx(conn)
        seen = call_service(ctx, maker.NAME, "stock.preview_consume", consume)
        assert seen["lines"] == [{"cost": "10.00", "currency": "USD"}] and seen["read_set"]
        assert call_service(ctx, maker.NAME, "stock.preview_receive_at_value", receive)["line"]["value"] == "0.01"
        for service, args, code in (
                ("stock.preview_consume", {**consume, "lines": [{**consume["lines"][0], "qty": "11"}]},
                 "insufficient_stock"),
                ("stock.preview_consume", {**consume, "lines": [{**consume["lines"][0], "qty": "1.23456"}]},
                 "bad_quantity"),
                ("stock.preview_receive_at_value", {**receive, "line": {**receive["line"], "value": "0.001"}},
                 "bad_amount"),
                ("stock.preview_receive_at_value", {**receive, "line": {**receive["line"], "lot": "L-1"}},
                 "lot_not_tracked"),
                ("stock.preview_reverse_consumed", {"original": {"voucher_type": maker.VOUCHER, "voucher": "none"},
                                                    "reversal_date": DAY.isoformat()}, "nothing_to_reverse"),
                ("stock.consume", consume, "service_outside_commit")):
            with pytest.raises(Refusal) as refused:
                call_service(ctx, maker.NAME, service, args)
            assert refused.value.code == code, (service, refused.value.code)
    assert picture(engine) == before

    play(engine, "make_planted_kit", make_args(ids, voucher="kit-two", qty="4", value="0.01"))
    made = picture(engine)
    with engine.begin() as conn:
        ctx = company_ctx(conn)
        seen = call_service(ctx, maker.NAME, "stock.preview_reverse_consumed",
                            {"original": {"voucher_type": maker.VOUCHER, "voucher": "kit-two"},
                             "reversal_date": DAY.isoformat()})
        assert sorted((e["direction"], e["value"]) for e in seen["mirror_entries"]) == [("in", "10.00"), ("out", "0.01")]
    assert picture(engine) == made
    play(engine, "make_planted_kit", make_args(ids, voucher="kit-three", qty="1", value="2.50"))
    with engine.begin() as conn:
        with pytest.raises(Refusal) as refused:
            call_service(company_ctx(conn), maker.NAME, "stock.preview_reverse_consumed",
                         {"original": {"voucher_type": maker.VOUCHER, "voucher": "kit-two"},
                          "reversal_date": DAY.isoformat()})
    assert (refused.value.code, refused.value.message) == (
        "not_latest", "Stock has moved since this document, so it cannot be reversed.")
