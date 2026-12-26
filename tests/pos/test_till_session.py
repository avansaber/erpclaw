"""Counted cash, counter receipts and the session register."""
from datetime import datetime
from zoneinfo import ZoneInfo

import pytest

from erpclaw_core import models
from erpclaw_core.common import company_ctx
from erpclaw_core.documents.registry import resolve
from tests.pos.scenarios import Counter, TILL


@pytest.mark.parametrize(("counted", "difference"), [("158.00", "-0.35"), ("158.35", "0.00"), ("158.50", "0.15")])
def test_close_counts_against_expected(engine, counted, difference):
    """8 and 11. Closing compares the drawer alone and the report keeps the count."""
    c = Counter(engine).start()
    for rate, card in (("32.40", "0"), ("12.96", "0"), ("14.98", "2.00")):
        c.approve(c.sale(lines=[dict(item="Gift Wrap", quantity="1", rate=rate, taxes=[])], card_amount=card))
    result = c.approve(c.act("close_till_session", session=c.session, counted_cash=counted))
    data = result["data"]
    assert (data["float_counted"], data["cash_sales"], data["cash_refunds"]) == ("100.00", "58.35", "0.00")
    assert (data["expected"], data["counted"], data["difference"], data["card_total"]) == (
        "158.35", counted, difference, "2.00")
    if difference == "0.00":
        assert result["ledger"] == []
    else:
        posting, = result["ledger"]
        assert posting["voucher_type"] == "pos_session_close"
        accounts = ["6512", "1010"] if difference.startswith("-") else ["1010", "6512"]
        assert [(r["account"], r["side"], r["amount"]) for r in posting["lines"]] == [
            (accounts[0], "debit", difference.lstrip("-")), (accounts[1], "credit", difference.lstrip("-"))]
        assert c.session in str(c.read("list_transactions"))
    assert data["tender_totals"] == {"cash": "58.35", "card": "2.00"}
    row = c.read("get_report", report="pos_session_report")["sessions"][0]
    assert row["sale_count"] == 3
    assert {field: row[field] for field in data} == data


def test_one_open_session_per_till(engine):
    """9. Only an open till can sell and a closed count is final."""
    c = Counter(engine).start()
    assert c.act("open_till_session", till="Front", float_counted="0")["code"] == "pos_session_open"
    assert c.act("change_till", **TILL)["code"] == "pos_session_open"
    c.play("close_till_session", session=c.session, counted_cash="100")
    assert c.sale()["code"] == "pos_no_session"
    assert c.act("close_till_session", session=c.session, counted_cash="100")["code"] == "pos_session_closed"
    assert c.read("list_till_sessions")["sessions"][0]["status"] == "closed"
    c.play("change_warehouse", warehouse="Shop Front", name="Ground Floor")
    till, = c.read("list_tills")["tills"]
    assert till["open"] is False and till["warehouse"] == "Ground Floor"


def test_counter_receipt_document(engine):
    """10. The receipt and its paid invoice resolve through the documents hub."""
    c = Counter(engine).start()
    s = c.approve(c.sale(lines=[dict(item="Gift Wrap", quantity="2")], discount_percent="10"))["data"]
    invoice = c.play("create_invoice", customer="Counter Customer", discount_percent="10",
                     items=[dict(item="Gift Wrap", quantity="2", taxes=["Sales Tax"])])
    assert invoice["total"] == s["total"] == "3.89"
    link = c.read("get_counter_receipt", sale=s["number"])["pdf_url"]
    assert link.endswith(f"/documents/{s['number']}.pdf")
    with engine.connect() as conn:
        ctx = company_ctx(conn)
        receipt = resolve(ctx, s["number"])
        assert receipt.kind == "counter_receipt" and resolve(ctx, s["invoice"]).number == s["invoice"]
        body = receipt.model_dump_json()
        sold = datetime.fromisoformat(s["time"])
        zone = ctx.extra["time_zone"]
        sold = sold.astimezone(ZoneInfo(zone or "UTC"))
        for value in ("Gift Wrap", "Front", "Sales Tax", "Discount", "3.89", "3.90", "36.10", s["invoice"],
                      f"{sold:%d %b %Y %H:%M}", "0.01", "Cash"):
            assert value in body
        assert s["time"] not in body


@pytest.fixture
def new_counter(other_database):
    from erpclaw_core.db import make_engine, mark_demo
    from erpclaw_core.setup import create_own_books

    engine = make_engine(other_database)
    try:
        create_own_books(engine)
        mark_demo(engine)
        c = Counter(engine)
        c.play("set_up_company", name="Counter Books", currency="USD", fiscal_year_start_month=1,
               date_order="MDY", time_zone="UTC")
        yield c
    finally:
        engine.dispose()


def test_till_card_refusals(new_counter):
    """12. A till needs a supported step and both rounding accounts."""
    c = new_counter
    listed, = [r for r in c.read("list_plugins")["rows"] if r["name"] == "pos"]
    assert (listed["title"], listed["status"], listed["connects_to"]) == ("Point of sale app", "off", [])
    c.start(setup=False, opened=False)
    for fields, code in [({"cash_step": "0.03"}, "pos_bad_step"), ({"rounding_gain_account": None}, "pos_rounding_accounts")]:
        assert c.act("set_up_till", **(TILL | fields))["code"] == code
    c.play("set_up_till", **TILL)
    assert c.act("set_up_till", **TILL)["code"] == "pos_till_exists"
    for app in ("pos", "warehouse", "sales_documents", "payments"):
        if any(row["name"] == app and row["status"] == "on" for row in c.read("list_plugins")["rows"]):
            c.play("switch_off_plugin", plugin=app)
    c.play("switch_off_plugin", plugin="sales")
    refused = c.act("switch_on_plugin", plugin="pos")
    assert refused["kind"] == "refusal" and refused["code"] == "plugin_dependency"


def test_open_cards_race_and_close_rechecks_new_sales(engine):
    """8 and 9. Two open cards share one drawer and the close binds every sale counted."""
    from concurrent.futures import ThreadPoolExecutor
    from threading import Barrier
    from erpclaw_core import door

    c = Counter(engine).start(opened=False)
    cards = [c.act("open_till_session", till="Front", float_counted=amount) for amount in ("99", "100")]
    barrier = Barrier(2)

    def approve(card):
        barrier.wait(timeout=10)
        return door.approve(engine, card["card_id"], card["digest"], c.owner)

    with ThreadPoolExecutor(max_workers=2) as pool:
        outcomes = list(pool.map(approve, cards))
    assert sum(out["kind"] == "posted" for out in outcomes) == 1
    row, = c.read("list_till_sessions")["sessions"]
    card = c.act("close_till_session", session=row["number"], counted_cash=row["float_counted"])
    c.approve(c.sale(lines=[dict(item="Gift Wrap", quantity="1")]))
    stale = door.approve(engine, card["card_id"], card["digest"], c.owner)
    assert stale["kind"] != "posted"
    assert c.read("list_till_sessions")["sessions"][0]["status"] == "open"


def test_downgrade_protects_drawer_history(engine):
    """12. Empty books can drop and restore the till schema. Drawer history is protected."""
    from alembic.migration import MigrationContext
    from alembic.operations import Operations
    from sqlalchemy import inspect
    from erpclaw_pos.migrations.versions import pos_0001_tills as migration

    from erpclaw_pos.migrations.versions import pos_0002_returns as returns, pos_0003_return_session as paying

    with engine.begin() as conn, Operations.context(MigrationContext.configure(conn)):
        paying.downgrade()
        returns.downgrade()
        migration.downgrade()
        assert not inspect(conn).has_table("pos_till")
        migration.upgrade()
        returns.upgrade()
        paying.upgrade()
        assert set(migration.creates) <= set(inspect(conn).get_table_names())
    c = Counter(engine).start(opened=False)

    def assert_protected():
        with engine.begin() as conn, Operations.context(MigrationContext.configure(conn)):
            with pytest.raises(RuntimeError, match="downgrade would lose"):
                migration.downgrade()

    assert_protected()
    c.play("open_till_session", till="Front", float_counted="100")
    assert_protected()
    c.approve(c.sale(lines=[dict(item="Gift Wrap", quantity="1")]))
    assert_protected()


def card_rows(card):
    assert card["kind"] == "card", card
    return {row["label"]: row["value"] for row in card["rows"]}


def test_till_cards_name_the_chosen_records_and_what_is_removed(engine):
    """A partial name shows the record it chose, and a field left out shows as removed."""
    c = Counter(engine).start(setup=False, opened=False)
    c.play("add_customer", name="Passing Trade Desk")
    rows = card_rows(c.act("set_up_till", **(TILL | {"walk_in_customer": "Trade", "cash_account": "Drawer",
                                                     "default_taxes": ["sales tax"]})))
    assert rows["Walk-in customer"] == "Passing Trade Desk"
    assert rows["Warehouse"] == "Shop Front"
    assert (rows["Cash account"], rows["Card account"]) == ("1010 Cash Drawer", "1015 Card Clearing")
    assert rows["Rounding gain account"] == "4210 Rounding Gain"
    assert rows["Rounding loss account"] == "6511 Rounding Loss"
    assert rows["Over and short account"] == "6512 Till Difference"
    assert rows["Default taxes"] == "Sales Tax"
    c.play("set_up_till", **TILL)
    kept = ("name", "warehouse", "cash_account", "over_short_account")
    rows = card_rows(c.act("change_till", walk_in_customer="Trade", **{key: TILL[key] for key in kept}))
    assert rows["Walk-in customer"] == "was Counter Customer, now Passing Trade Desk"
    assert rows["Card account"] == "was 1015 Card Clearing, now none"
    assert rows["Cash step"] == "was 0.05, now none"
    assert rows["Default taxes"] == "was Sales Tax, now none"
    assert rows["Rounding gain account"] == "was 4210 Rounding Gain, now none"
    assert rows["Rounding loss account"] == "was 6511 Rounding Loss, now none"
    assert rows["Cash account"] == "1010 Cash Drawer" and rows["Warehouse"] == "Shop Front"


def test_till_tax_names_are_checked_when_saved(engine):
    c = Counter(engine).start(setup=False, opened=False)
    out = c.act("set_up_till", **(TILL | {"default_taxes": ["Slaes Levy"]}))
    assert (out["kind"], out["code"]) == ("refusal", "tax_unknown"), out
    assert c.read("list_tills")["tills"] == []


def test_the_receipt_time_is_the_company_time(new_counter):
    """A sale in the evening keeps its own day on the receipt."""
    from datetime import timezone
    from erpclaw_pos import tables as pt

    c = new_counter
    with c.engine.begin() as conn:
        conn.execute(models.company.update().values(time_zone="America/New_York"))
    c.start()
    s = c.approve(c.sale(lines=[dict(item="Gift Wrap", quantity="1")]))["data"]
    with c.engine.begin() as conn:
        conn.execute(pt.sale.update().values(sold_at=datetime(2026, 11, 16, 1, 0, 0, 123456, tzinfo=timezone.utc)))
    with c.engine.connect() as conn:
        body = resolve(company_ctx(conn), s["number"]).model_dump_json()
    assert "15 Nov 2026 20:00" in body and "01:00:00" not in body


def _close_warnings(c, counted):
    card = c.act("close_till_session", session=c.session, counted_cash=counted)
    assert card["kind"] == "card", card
    return card["card"]["warnings"] if "card" in card else card["warnings"]


def test_a_close_far_from_the_expected_cash_warns(engine):
    """One tenth of the expected cash: a count far from it warns, a small slip does not, and nothing blocks."""
    c = Counter(engine).start()
    c.approve(c.sale(lines=[dict(item="Gift Wrap", quantity="5")], card_amount="0", cash_tendered="20.00"))
    # float 100.00 and cash sales 10.80: expected 110.80
    far = _close_warnings(c, "258.70")
    assert far == ["The count is 147.90 USD over the expected cash. 1 sale is in this session. "
                   "Are all sales in? After the close it takes no more."]
    assert _close_warnings(c, "50.00") == [
        "The count is 60.80 USD under the expected cash. Count again, or enter the money that left the drawer first."]
    assert _close_warnings(c, "110.80") == [] and _close_warnings(c, "100.00") == []
    assert _close_warnings(c, "121.88") == [] and _close_warnings(c, "99.72") == []
    assert len(_close_warnings(c, "121.89")) == 1
    c.approve(c.act("close_till_session", session=c.session, counted_cash="258.70"))


def test_a_small_slip_on_a_large_drawer_does_not_warn(engine):
    c = Counter(engine).start()
    for _ in range(3):
        c.approve(c.sale(lines=[dict(item="Gift Wrap", quantity="100")], card_amount="0", cash_tendered="300.00"))
    # float 100.00 and cash sales 3 x 216.00: expected 748.00
    assert _close_warnings(c, "742.00") == []
    assert _close_warnings(c, "673.20") == []
    assert len(_close_warnings(c, "673.19")) == 1
    result = c.approve(c.act("close_till_session", session=c.session, counted_cash="742.00"))
    assert result["data"]["difference"] == "-6.00"
