"""General ledger report: openings, period lines, closings, paging."""
from __future__ import annotations

from datetime import date
from decimal import Decimal

import pytest
from sqlalchemy import select

from erpclaw_core import door, ledger
from erpclaw_core import models as m
from erpclaw_core.common import company_ctx, new_id
from erpclaw_core.masters import create_party


@pytest.fixture
def fresh():
    from conftest import drop_everything, empty_books
    from erpclaw_core.db import mark_demo
    from erpclaw_core.setup import create_company

    eng = empty_books()
    create_company(eng, "Test Co")
    mark_demo(eng)
    yield eng
    drop_everything(eng)
    eng.dispose()


def _owner(engine):
    return door.person(engine)


def _acc(ctx, number):
    return ledger.account_by_number(ctx, number)["id"]


def _post(engine, posting_date, voucher_type, lines, memo=None, voucher_id=None):
    with engine.begin() as conn:
        ctx = company_ctx(conn)
        resolved = []
        for number, debit, credit, party_name, party_kind in lines:
            pid = None
            if party_name is not None:
                pid = ctx.conn.execute(select(m.party.c.id).where(
                    m.party.c.company_id == ctx.company_id, m.party.c.kind == party_kind,
                    m.party.c.name == party_name)).scalar_one_or_none()
                if pid is None:
                    pid = create_party(ctx, party_kind, party_name)
            resolved.append(ledger.Line(_acc(ctx, number), debit=Decimal(debit),
                                        credit=Decimal(credit), party_id=pid))
        ledger.post(ctx, posting_date, voucher_type, voucher_id or new_id(), resolved, memo=memo)


def _gl(engine, **fields):
    base = {"report": "general_ledger"}
    base.update(fields)
    return door.act(engine, "get_report", base, _owner(engine))


def test_1_worked_example(fresh):
    _post(fresh, date(2026, 3, 5), "journal", [("1100", "270.00", "0.00", None, None),
                                               ("4100", "0.00", "270.00", None, None)])
    _post(fresh, date(2026, 3, 9), "journal", [("6300", "45.00", "0.00", None, None),
                                               ("1100", "0.00", "45.00", None, None)])
    res = _gl(fresh, period={"kind": "from_to", "start": "2026-03-01", "end": "2026-03-31"},
              account="1100")
    assert res["kind"] == "read"
    acc = res["data"]["accounts"]
    assert len(acc) == 1
    assert acc[0]["number"] == "1100"
    assert acc[0]["opening"] == "0.00"
    assert acc[0]["total_debit"] == "270.00"
    assert acc[0]["total_credit"] == "45.00"
    assert acc[0]["closing"] == "225.00"
    lines = res["data"]["lines"]
    assert len(lines) == 2
    assert lines[0]["date"] == "2026-03-05"
    assert lines[0]["debit"] == "270.00"
    assert lines[0]["balance"] == "270.00"
    assert lines[1]["date"] == "2026-03-09"
    assert lines[1]["credit"] == "45.00"
    assert lines[1]["balance"] == "225.00"
    assert res["data"]["line_count"] == 2
    assert res["data"]["pages"] == 1
    assert all(a["what"] in ("total", "row") for a in res["amounts"])


def test_2_opening_and_closing_on_balance_sheet(fresh):
    _post(fresh, date(2026, 2, 15), "journal", [("1100", "1000.00", "0.00", None, None),
                                                ("3900", "0.00", "1000.00", None, None)])
    _post(fresh, date(2026, 3, 10), "journal", [("1100", "200.00", "0.00", None, None),
                                                ("3900", "0.00", "200.00", None, None)])
    res = _gl(fresh, period={"kind": "from_to", "start": "2026-03-01", "end": "2026-03-31"},
              account="1100")
    assert res["kind"] == "read"
    acc = res["data"]["accounts"][0]
    assert acc["opening"] == "1000.00"
    assert acc["total_debit"] == "200.00"
    assert acc["total_credit"] == "0.00"
    assert acc["closing"] == "1200.00"
    lines = res["data"]["lines"]
    assert len(lines) == 1
    assert lines[0]["balance"] == "1200.00"


def test_3_pl_skips_last_fy_bs_keeps_it(fresh):
    _post(fresh, date(2025, 12, 15), "journal", [("5100", "1000.00", "0.00", None, None),
                                                 ("1100", "0.00", "1000.00", None, None)])
    _post(fresh, date(2026, 3, 10), "journal", [("5100", "300.00", "0.00", None, None),
                                                ("1100", "0.00", "300.00", None, None)])
    _post(fresh, date(2026, 6, 10), "journal", [("5100", "200.00", "0.00", None, None),
                                                ("1100", "0.00", "200.00", None, None)])
    period = {"kind": "from_to", "start": "2026-06-01", "end": "2026-06-30"}
    pl = _gl(fresh, period=period, account="5100")
    assert pl["kind"] == "read"
    acc = pl["data"]["accounts"][0]
    assert acc["opening"] == "300.00"
    assert acc["total_debit"] == "200.00"
    assert acc["closing"] == "500.00"
    bs = _gl(fresh, period=period, account="1100")
    assert bs["kind"] == "read"
    assert bs["data"]["accounts"][0]["opening"] == "-1300.00"


def test_4_unknown_account_and_party(fresh):
    res = _gl(fresh, account="Nope Account Xyz")
    assert res["kind"] == "refusal"
    assert res["code"] == "account_unknown"
    assert res["choices"]
    with fresh.begin() as conn:
        ctx = company_ctx(conn)
        create_party(ctx, "customer", "Test Customer")
    res = _gl(fresh, party="Nope Party Xyz")
    assert res["kind"] == "refusal"
    assert res["code"] == "party_unknown"
    assert res["choices"]


def test_5_paging_over_500_lines(fresh):
    with fresh.begin() as conn:
        ctx = company_ctx(conn)
        bank = _acc(ctx, "1100")
        sales = _acc(ctx, "4100")
        for _ in range(510):
            ledger.post(ctx, date(2026, 3, 10), "journal", new_id(), [
                ledger.Line(bank, debit=Decimal("10.00")),
                ledger.Line(sales, credit=Decimal("10.00")),
            ])
    period = {"kind": "from_to", "start": "2026-03-01", "end": "2026-03-31"}
    first = _gl(fresh, period=period, account="1100")
    assert first["kind"] == "read"
    assert first["data"]["line_count"] == 510
    assert first["data"]["pages"] == 2
    assert first["data"]["page"] == 1
    assert len(first["data"]["lines"]) == 500
    assert "plus 502 more rows." in first["text"]
    second = _gl(fresh, period=period, account="1100", page=2)
    assert second["kind"] == "read"
    assert second["data"]["page"] == 2
    assert second["data"]["pages"] == 2
    assert second["data"]["line_count"] == 510
    assert len(second["data"]["lines"]) == 10
    assert second["data"]["lines"][0]["balance"] == "5010.00"
    assert second["data"]["lines"][-1]["balance"] == "5100.00"


def test_6_party_filter_and_shared_name(fresh):
    with fresh.begin() as conn:
        ctx = company_ctx(conn)
        create_party(ctx, "customer", "Acme")
        create_party(ctx, "supplier", "Acme")
        create_party(ctx, "customer", "Beta Customer")
    _post(fresh, date(2026, 3, 5), "sales_invoice", [("1200", "100.00", "0.00", "Acme", "customer"),
                                                          ("4100", "0.00", "100.00", None, None)])
    _post(fresh, date(2026, 3, 6), "supplier_bill", [("6300", "50.00", "0.00", None, None),
                                                     ("2100", "0.00", "50.00", "Acme", "supplier")])
    _post(fresh, date(2026, 3, 7), "sales_invoice", [("1200", "30.00", "0.00", "Beta Customer", "customer"),
                                                          ("4100", "0.00", "30.00", None, None)])
    period = {"kind": "from_to", "start": "2026-03-01", "end": "2026-03-31"}
    both = _gl(fresh, period=period, party="Acme")
    assert both["kind"] == "read"
    assert both["data"]["line_count"] == 2
    assert {ln["party"] for ln in both["data"]["lines"]} == {"Acme"}
    one = _gl(fresh, period=period, account="1200", party="Beta Customer")
    assert one["kind"] == "read"
    assert one["data"]["line_count"] == 1
    assert one["data"]["lines"][0]["party"] == "Beta Customer"


def test_7_party_ambiguous_on_two_names(fresh):
    with fresh.begin() as conn:
        ctx = company_ctx(conn)
        create_party(ctx, "customer", "Acme Corporation")
        create_party(ctx, "customer", "Acme Labs")
    res = _gl(fresh, party="Acme")
    assert res["kind"] == "refusal"
    assert res["code"] == "party_ambiguous"


def test_8_voucher_fallback_never_bare_id(fresh):
    vid = new_id()
    _post(fresh, date(2026, 3, 10), "journal", [("1100", "10.00", "0.00", None, None),
                                                ("4100", "0.00", "10.00", None, None)], voucher_id=vid)
    res = _gl(fresh, period={"kind": "from_to", "start": "2026-03-01", "end": "2026-03-31"},
              account="1100")
    assert res["kind"] == "read"
    voucher = res["data"]["lines"][0]["voucher"]
    assert voucher != vid
    assert "journal" in voucher
    assert vid[:8] in voucher


def test_9_missing_bill_row_falls_back(fresh):
    with fresh.begin() as conn:
        ctx = company_ctx(conn)
        create_party(ctx, "supplier", "Paper Supplier")
    missing = new_id()
    _post(fresh, date(2026, 3, 12), "supplier_bill",
          [("6300", "100.00", "0.00", None, None),
           ("2100", "0.00", "100.00", "Paper Supplier", "supplier")], voucher_id=missing)
    res = _gl(fresh, period={"kind": "from_to", "start": "2026-03-01", "end": "2026-03-31"},
              account="6300")
    assert res["kind"] == "read"
    assert res["data"]["line_count"] == 1
    voucher = res["data"]["lines"][0]["voucher"]
    assert voucher != missing
    assert "supplier_bill" in voucher
    assert missing[:8] in voucher


def _approve(engine, action, fields):
    owner = _owner(engine)
    card = door.act(engine, action, fields, owner)
    assert card["kind"] == "card", card
    done = door.approve(engine, card["card_id"], card["digest"], owner)
    assert done["kind"] == "posted", done
    return done


def test_11_submitted_bill_shows_its_number_sales_falls_back(fresh):
    _approve(fresh, "add_supplier", {"name": "Voucher Supplier"})
    done = _approve(fresh, "record_bill", {"supplier": "Voucher Supplier",
                                           "lines": [{"account": "Electricity", "amount": "70.00"}],
                                           "date": "2026-03-13"})
    number = done["data"]["number"]
    assert number.startswith("BILL-")
    inv_id = new_id()
    _post(fresh, date(2026, 3, 10), "sales_invoice",
          [("1200", "100.00", "0.00", "Voucher Customer", "customer"),
           ("4100", "0.00", "100.00", None, None)], voucher_id=inv_id)
    period = {"kind": "from_to", "start": "2026-03-01", "end": "2026-03-31"}
    res = _gl(fresh, period=period, account="2100")
    assert res["kind"] == "read"
    assert [ln["voucher"] for ln in res["data"]["lines"]] == [number]
    res2 = _gl(fresh, period=period, account="1200")
    assert res2["kind"] == "read"
    vouchers = [ln["voucher"] for ln in res2["data"]["lines"]]
    assert vouchers == [f"sales_invoice {inv_id[:8]}"]
    for voucher in vouchers:
        assert voucher != inv_id


def test_10_same_date_chain_order_and_date_first(fresh):
    _post(fresh, date(2026, 3, 10), "journal", [("1100", "10.00", "0.00", None, None),
                                                ("4100", "0.00", "10.00", None, None)])
    _post(fresh, date(2026, 3, 5), "journal", [("1100", "20.00", "0.00", None, None),
                                               ("4100", "0.00", "20.00", None, None)])
    res = _gl(fresh, period={"kind": "from_to", "start": "2026-03-01", "end": "2026-03-31"},
              account="1100")
    assert res["kind"] == "read"
    dates = [ln["date"] for ln in res["data"]["lines"]]
    assert dates == ["2026-03-05", "2026-03-10"]
    assert [ln["balance"] for ln in res["data"]["lines"]] == ["20.00", "30.00"]
