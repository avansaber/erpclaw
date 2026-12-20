"""Reversals and returns that follow the bin.

Each stock entry that puts goods into a bin or takes them out of one gets its entry-bin rows, one for each bin and
its quantity, written by the bin move in the entry's own commit. A reversal undoes the entry's own move in its own
bin: goods a reversal gives back go into the bin they left, and goods it takes out leave the bin they went into,
under a per-bin holds check at the card and at the commit; a put-back into a bin no longer active is refused; the
bins guard holds for every reversal move. A supplier return of a lot that names no bin leaves the bin its own receipt
entry put the goods into, and is refused when that bin now holds too little. An entry with no rows (put away outside
bins, or in a warehouse with no bins) reverses as it always did.

The worked example: Main Warehouse, the default, empty, with bins A-01 and B-02; East Store with no bins; Widget at
12.00 under moving average."""
from __future__ import annotations

import sys
from decimal import Decimal
from pathlib import Path

import importlib.util
import re

import pytest
from sqlalchemy import select, text
from sqlalchemy.dialects import postgresql
from sqlalchemy.exc import DBAPIError
from sqlalchemy.schema import CreateTable

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "warehouse_bins"))

from bin_books import Books, approved, card, ledger_lines, lines, refused  # noqa: E402

from conftest import IS_SQLITE_RUN  # noqa: E402
from erpclaw_core import approvals  # noqa: E402
from erpclaw_core.common import Refusal  # noqa: E402
from erpclaw_core.plugins import call_service  # noqa: E402
from erpclaw_purchases.order_tables import purchase_receipt  # noqa: E402
from erpclaw_sales import tables as st  # noqa: E402
from erpclaw_stock import service as s  # noqa: E402
from erpclaw_stock import tables as t  # noqa: E402
from erpclaw_stock.bins import bin_quantities  # noqa: E402

D = Decimal
SUPPLIER = "Elm Bearing Foundry"
CUSTOMER = "Acme Corporation"
MAIN = "Main Warehouse"
LEAVE = "The goods leave stock outside bins; the bins keep what they hold."
BACK = "The goods go back to stock outside bins."


# ---------------------------------------------------------------- the books and their readers

def books(engine, name: str) -> Books:
    """Main Warehouse, the default, empty, with bins A-01 and B-02; East Store with no bins; Widget; the customer
    and the supplier."""
    b = Books(engine, name)
    b.warehouse(MAIN, b.stock_account("1131", "Raw Materials"), default=True)
    b.warehouse("East Store", b.stock_account("1132", "East Stock"))
    b.item("Widget", "20.00")
    b.customer(CUSTOMER)
    approved(b, "add_supplier", name=SUPPLIER)
    for code in ("A-01", "B-02"):
        approved(b, "add_bin", warehouse=MAIN, code=code)
    return b


def received(b: Books, item: str, quantity: str, rate: str, *, warehouse: str | None = None, **line) -> str:
    """A purchase order for the quantity at the rate, received whole on one line with the line's other fields; the
    receipt's number."""
    _, po = approved(b, "create_purchase_order", supplier=SUPPLIER, delivery_date="2026-11-20",
                     lines=[{"item": item, "quantity": quantity, "rate": rate}])
    where = {"warehouse": warehouse} if warehouse else {}
    _, out = approved(b, "receive_purchase_order", order=po.data["number"],
                      lines=[{"item": item, "received": quantity, **line}], **where)
    return out.data["number"]


def moved(b: Books, item: str, quantity: str, *, from_bin: str | None = None, to_bin: str | None = None) -> None:
    """A move between two places of Main Warehouse, by its card."""
    places = {k: v for k, v in (("from_bin", from_bin), ("to_bin", to_bin)) if v}
    approved(b, "move_between_bins", warehouse=MAIN, item=item, quantity=quantity, **places)


def places(b: Books, item: str = "Widget", warehouse: str = MAIN) -> dict[str, Decimal]:
    """What each bin of the warehouse holds of the item, and the stock outside bins, by code."""
    with b.engine.connect() as conn:
        found = bin_quantities(b.ctx(conn), b.ids[item], b.ids[warehouse])
    return {**{p["code"]: p["qty"] for p in found["bins"]}, "unassigned": found["unassigned"]["qty"]}


def bin_rows(b: Books, voucher_id: str) -> list[tuple[str, str, Decimal]]:
    """The entry-bin rows of a voucher's entries and of their mirrors, in sequence: (the entry's direction, with
    "mirror" before it for a reversal's entry, the bin's code, the row's quantity)."""
    e, eb, bn = t.entry, t.entry_bin, t.bin
    with b.engine.connect() as conn:
        rows = conn.execute(select(e.c.direction, e.c.reverses_entry_id, bn.c.code, eb.c.qty).join(
            eb, eb.c.entry_id == e.c.id).join(bn, bn.c.id == eb.c.bin_id).where(
            e.c.company_id == b.company, e.c.voucher_id == voucher_id).order_by(e.c.seq, bn.c.code)).all()
    return [(("mirror " if r.reverses_entry_id else "") + r.direction, r.code, D(r.qty)) for r in rows]


def entries(b: Books, voucher_id: str) -> int:
    with b.engine.connect() as conn:
        return len(conn.execute(select(t.entry.c.id).where(t.entry.c.company_id == b.company,
                                                           t.entry.c.voucher_id == voucher_id)).all())


def _id(b: Books, table, number: str) -> str:
    with b.engine.connect() as conn:
        return conn.execute(select(table.c.id).where(table.c.company_id == b.company,
                                                     table.c.number == number)).scalar_one()


def receipt_id(b: Books, number: str) -> str:
    return _id(b, purchase_receipt, number)


def voucher_id(b: Books, number: str) -> str:
    return _id(b, t.voucher, number)


def not_committed(b: Books, shown) -> approvals.Outcome:
    out = approvals.approve(b.engine, shown.approval_id, shown.digest)
    assert out.status != "committed", (out.status, out.text)
    return out


def preview_reverse(b: Books, voucher_type: str, voucher: str) -> dict:
    with b.engine.connect() as conn:
        ctx = b.ctx(conn)
        return call_service(ctx, "purchases", "stock.preview_reverse", {
            "original": {"voucher_type": voucher_type, "voucher": voucher},
            "reversal_date": ctx.today.isoformat()})


def trusted_reverse(b: Books, voucher_type: str, voucher: str) -> None:
    """The stock reversal written with no card, as an internal caller would, under the head lock."""
    with b.engine.begin() as conn:
        ctx = b.ctx(conn)
        trusted = s.Trusted("the reversal's commit check, with no card before it")
        s.reverse_movements(ctx, voucher_type, voucher, ctx.today, f"{voucher_type}:reversal", voucher,
                            trusted=trusted)
        trusted.verify(ctx)


# ---------------------------------------------------------------- the receipt cancel, with a bin and without


def test_receipt_cancel_returns_goods_to_its_bin(engine):
    """50 Widget received into A-01: the receipt's entry gets its row for A-01, and the cancel
    takes the 50 out of A-01, leaving A-01 and the warehouse at 0; the mirror entry has its own row. The card and the
    reverse preview name the bin. A receipt with no bin, in a warehouse with no bins, cancels exactly as today: no
    rows, no bin words, today's read set."""
    b = books(engine, "Bin Follow Receipt Co")
    number = received(b, "Widget", "50", "12.00", bin="A-01")
    rid = receipt_id(b, number)
    assert b.head("Widget", MAIN) == (D(50), D("600.00"))
    assert places(b) == {"A-01": D(50), "B-02": D(0), "unassigned": D(0)}
    assert bin_rows(b, rid) == [("in", "A-01", D(50))]

    out = preview_reverse(b, "purchase_receipt", rid)
    assert out["card_rows"] == [{"label": "Bins", "value": "50 unit of Widget leave bin A-01 of Main Warehouse."}]
    assert [(x["code"], x["qty"], x["direction"]) for x in out["bins"]] == [("A-01", "50", "out")]
    with b.engine.connect() as conn:
        held = bin_quantities(b.ctx(conn), b.ids["Widget"], b.ids[MAIN])
    assert {tuple(r) for r in held["read_set"]} <= {tuple(r) for r in out["read_set"]}

    shown = card(b, "cancel_purchase_receipt", receipt=number)
    assert lines(shown, "Bins") == [["Bins", "50 unit of Widget leave bin A-01 of Main Warehouse."]]
    approved(b, "cancel_purchase_receipt", receipt=number)
    assert b.head("Widget", MAIN) == (D(0), D("0.00"))
    assert places(b) == {"A-01": D(0), "B-02": D(0), "unassigned": D(0)}
    assert bin_rows(b, rid) == [("in", "A-01", D(50)), ("mirror out", "A-01", D(50))]
    b.verify()
    if not IS_SQLITE_RUN:  # file books carry no trigger; the rows above are the behaviour
        for statement in ("UPDATE stock_entry_bin SET qty = '1'", "DELETE FROM stock_entry_bin"):
            with pytest.raises(DBAPIError, match="stock_entry_bin: (UPDATE|DELETE) refused"):
                with b.engine.begin() as conn:
                    conn.execute(text(statement))
    assert bin_rows(b, rid) == [("in", "A-01", D(50)), ("mirror out", "A-01", D(50))]

    # test 5, a guard: no bin, no bins in the warehouse
    number = received(b, "Widget", "20", "12.00", warehouse="East Store")
    rid = receipt_id(b, number)
    assert b.head("Widget", "East Store") == (D(20), D("240.00"))
    out = preview_reverse(b, "purchase_receipt", rid)
    with b.engine.connect() as conn:
        head = s.head(b.ctx(conn), b.ids["Widget"], b.ids["East Store"])
    assert set(out) == {"mirror_entries", "contribution", "read_set"}
    assert out["read_set"] == [["stock_head", head["id"]]]
    shown = card(b, "cancel_purchase_receipt", receipt=number)
    assert lines(shown, "Bins") == []
    approved(b, "cancel_purchase_receipt", receipt=number)
    assert b.head("Widget", "East Store") == (D(0), D("0.00"))
    assert bin_rows(b, rid) == []
    assert entries(b, rid) == 2
    b.verify()


# ---------------------------------------------------------------- the per-bin holds check and the bins guard

SHORT = ("This reversal takes 50 unit of Widget out of bin A-01 of Main Warehouse, where they went in; the bin now "
         "holds 30 unit. Move them back into bin A-01 first, then reverse.")


def test_bin_guard_holds_on_reversal(engine, monkeypatch):
    """A reversal that would take a bin below zero is refused cleanly as `bin_short`, naming the
    entry's bin, at the card and at the commit (a write with no card, under the head lock); nothing is written. Its
    card binds the bin rows, so a bin move after the card ends it. A put-back into a bin that is no longer active is
    refused in today's `bin_inactive` words, and once the bin is active again the cancelled write-off puts its goods
    back into it. A reversal that would leave the bins above the warehouse is refused `bins_above_stock` by the bins
    guard, which holds for every reversal move: shown with the outside-bins check taken away."""
    b = books(engine, "Bin Follow Guard Co")
    number = received(b, "Widget", "50", "12.00", bin="A-01")
    rid = receipt_id(b, number)
    moved(b, "Widget", "20", from_bin="A-01", to_bin="B-02")
    assert places(b) == {"A-01": D(30), "B-02": D(20), "unassigned": D(0)}
    before = ledger_lines(b)
    no = refused(b, "cancel_purchase_receipt", {"receipt": number})
    assert (no.code, str(no)) == ("bin_short", SHORT)
    assert no.data == {"item": "Widget", "warehouse": MAIN, "bin": "A-01", "asked": "50", "have": "30"}
    with pytest.raises(Refusal) as caught:
        trusted_reverse(b, "purchase_receipt", rid)
    assert (caught.value.code, str(caught.value)) == ("bin_short", SHORT)
    assert ledger_lines(b) == before
    assert entries(b, rid) == 1
    assert b.head("Widget", MAIN) == (D(50), D("600.00"))
    assert places(b) == {"A-01": D(30), "B-02": D(20), "unassigned": D(0)}

    moved(b, "Widget", "20", from_bin="B-02", to_bin="A-01")
    shown = card(b, "cancel_purchase_receipt", receipt=number)
    moved(b, "Widget", "5", from_bin="A-01", to_bin="B-02")
    out = not_committed(b, shown)
    assert out.status == "superseded"
    assert ledger_lines(b) == before
    assert places(b) == {"A-01": D(45), "B-02": D(5), "unassigned": D(0)}

    _, off = approved(b, "write_off_stock", item="Widget", quantity="5", warehouse=MAIN, bin="A-01")
    off_id = voucher_id(b, off.data["number"])
    assert bin_rows(b, off_id) == [("out", "A-01", D(5))]
    moved(b, "Widget", "40", from_bin="A-01", to_bin="B-02")
    approved(b, "rename_bin", warehouse=MAIN, bin="A-01", active=False)
    no = refused(b, "cancel_stock_movement", {"document": off.data["number"]})
    assert (no.code, str(no)) == ("bin_inactive", "Bin A-01 is not active, so goods cannot go into it.")
    approved(b, "rename_bin", warehouse=MAIN, bin="A-01", active=True)
    shown, _ = approved(b, "cancel_stock_movement", document=off.data["number"])
    assert lines(shown, "Bins") == [["Bins", "5 unit of Widget go back into bin A-01 of Main Warehouse."]]
    assert b.head("Widget", MAIN) == (D(50), D("600.00"))
    assert places(b) == {"A-01": D(5), "B-02": D(45), "unassigned": D(0)}
    assert bin_rows(b, off_id) == [("out", "A-01", D(5)), ("mirror in", "A-01", D(5))]
    b.verify()

    other = received(b, "Widget", "10", "12.00")
    moved(b, "Widget", "10", to_bin="A-01")
    assert places(b) == {"A-01": D(15), "B-02": D(45), "unassigned": D(0)}
    no = refused(b, "cancel_purchase_receipt", {"receipt": other})
    assert no.code == "bin_required" and str(no).endswith("Move it out of the bin first, then reverse.")
    monkeypatch.setattr(s, "check_outside_bins", lambda *args, **kwargs: None)
    shown = card(b, "cancel_purchase_receipt", receipt=other)
    before = ledger_lines(b)
    out = not_committed(b, shown)
    assert out.data["code"] == "bins_above_stock"
    assert ledger_lines(b) == before
    assert b.head("Widget", MAIN) == (D(60), D("720.00"))
    assert places(b) == {"A-01": D(15), "B-02": D(45), "unassigned": D(0)}


# ---------------------------------------------------------------- where the goods went


def test_where_the_goods_went(engine):
    """A delivery picked from two bins
    writes one issue entry with two rows, one per bin, and posts its cost once. The cancel of the order's invoice
    writes no entry and moves no bin; the cancel of a direct invoice gives its goods back outside bins (both guards).
    A move into a bin of another warehouse gives its in-entry a row, and its cancel takes the goods out of that bin
    and back outside bins at the source."""
    b = books(engine, "Bin Follow Delivery Co")
    received(b, "Widget", "50", "12.00", bin="A-01")
    received(b, "Widget", "50", "12.00")
    moved(b, "Widget", "20", from_bin="A-01", to_bin="B-02")
    assert places(b) == {"A-01": D(30), "B-02": D(20), "unassigned": D(50)}

    _, so = approved(b, "create_sales_order", customer=CUSTOMER, delivery_date="2026-11-20",
                     items=[{"item": "Widget", "quantity": "50"}])
    order = so.data["number"]
    _, pk = approved(b, "make_pick_list", order=order)
    approved(b, "confirm_pick", pick=pk.data["number"])
    _, dn = approved(b, "deliver_order", order=order, pick=pk.data["number"],
                     items=[{"item": "Widget", "quantity": "50", "warehouse": MAIN}])
    did = _id(b, st.delivery, dn.data["number"])
    assert entries(b, did) == 1
    assert bin_rows(b, did) == [("out", "A-01", D(30)), ("out", "B-02", D(20))]
    assert b.posting("sales_delivery", did) == [("1131", None, D("0.00"), D("600.00")),
                                               ("5100", None, D("600.00"), D("0.00"))]
    assert b.head("Widget", MAIN) == (D(50), D("600.00"))
    assert places(b) == {"A-01": D(0), "B-02": D(0), "unassigned": D(50)}

    _, inv = approved(b, "create_invoice", customer=CUSTOMER, order=order)
    shown, _ = approved(b, "cancel_invoice", invoice=inv.data["number"])
    assert any(line.startswith("The stock left through the delivery and stays there;")
               for line in shown.card["books"])
    assert entries(b, _id(b, st.invoice, inv.data["number"])) == 0
    assert entries(b, did) == 1
    assert places(b) == {"A-01": D(0), "B-02": D(0), "unassigned": D(50)}

    _, inv = approved(b, "create_invoice", customer=CUSTOMER, items=[{"item": "Widget", "quantity": "10",
                                                                      "rate": "20.00"}])
    assert places(b) == {"A-01": D(0), "B-02": D(0), "unassigned": D(40)}
    shown, _ = approved(b, "cancel_invoice", invoice=inv.data["number"])
    assert lines(shown, "Bins") == []
    assert bin_rows(b, _id(b, st.invoice, inv.data["number"])) == []
    assert b.head("Widget", MAIN) == (D(50), D("600.00"))
    assert places(b) == {"A-01": D(0), "B-02": D(0), "unassigned": D(50)}

    approved(b, "add_bin", warehouse="East Store", code="E-01")
    _, mv = approved(b, "move_stock", source=MAIN, target="East Store",
                     lines=[{"item": "Widget", "quantity": "10", "to_bin": "E-01"}])
    vid = voucher_id(b, mv.data["number"])
    assert bin_rows(b, vid) == [("in", "E-01", D(10))]
    assert places(b, warehouse="East Store") == {"E-01": D(10), "unassigned": D(0)}
    shown, _ = approved(b, "cancel_stock_movement", document=mv.data["number"])
    assert lines(shown, "Bins") == [["Bins", "10 unit of Widget leave bin E-01 of East Store."]]
    assert bin_rows(b, vid) == [("in", "E-01", D(10)), ("mirror out", "E-01", D(10))]
    assert b.head("Widget", "East Store") == (D(0), D("0.00"))
    assert places(b, warehouse="East Store") == {"E-01": D(0), "unassigned": D(0)}
    assert b.head("Widget", MAIN) == (D(50), D("600.00"))
    assert places(b) == {"A-01": D(0), "B-02": D(0), "unassigned": D(50)}
    b.verify()


def test_where_the_goods_went_in_a_bin_that_still_holds_them(engine):
    """Scenario D's guard for an invoice made with goods in bins: a direct invoice's issue never leaves a bin, so its
    cancel gives the goods back outside bins with today's words, and the bins keep what they hold."""
    b = books(engine, "Bin Follow Invoice Co")
    received(b, "Widget", "50", "12.00", bin="A-01")
    received(b, "Widget", "50", "12.00")
    _, inv = approved(b, "create_invoice", customer=CUSTOMER, items=[{"item": "Widget", "quantity": "10",
                                                                      "rate": "20.00"}])
    shown, _ = approved(b, "cancel_invoice", invoice=inv.data["number"])
    assert lines(shown, "Bins") == [["Bins", BACK]]
    assert places(b) == {"A-01": D(50), "B-02": D(0), "unassigned": D(50)}
    b.verify()


# ---------------------------------------------------------------- the lot goes back from where it was put

TAKEN = ("The receipt put Bolt into bin B-02, which now holds 10 each; this return takes {qty}. Name the bin the "
         "goods leave from.")


def test_lot_return_names_its_bin(engine):
    """Bolt (FIFO, lot-tracked): lot L1 received into B-02, lot L2
    with no bin, then 10 moved from B-02 to A-01. A return of lot L1 that names no bin leaves B-02, where its receipt
    put it, and the card says so; one that B-02 can no longer cover is refused `bin_required` naming B-02, even when
    two lines of one return add up to it; a named bin wins; a lot whose receipt had no bin leaves the stock outside
    bins, as today."""
    b = books(engine, "Bin Follow Lot Co")
    approved(b, "add_item", name="Bolt", price="8.00", kind="stock", valuation_method="fifo", lot_tracked=True,
             warehouse=MAIN)
    b.ids["Bolt"] = _id_by_name(b, "Bolt")
    first = received(b, "Bolt", "50", "5.00", lot="L1", bin="B-02")
    second = received(b, "Bolt", "30", "5.50", lot="L2")
    moved(b, "Bolt", "10", from_bin="B-02", to_bin="A-01")
    assert places(b, "Bolt") == {"A-01": D(10), "B-02": D(40), "unassigned": D(30)}
    assert bin_rows(b, receipt_id(b, first)) == [("in", "B-02", D(50))]

    fields = {"receipt": first, "lines": [{"item": "Bolt", "quantity": "30", "lot": "L1"}]}
    shown, out = approved(b, "return_to_supplier", **fields)
    assert lines(shown, "Bolt @ B-02") == [
        ["Bolt @ B-02", "30 out of bin B-02, where the receipt put them away; 10 each there after"]]
    assert out.data["total"] == "150.00"
    assert places(b, "Bolt") == {"A-01": D(10), "B-02": D(10), "unassigned": D(30)}

    before = ledger_lines(b)
    no = refused(b, "return_to_supplier", {"receipt": first, "lines": [{"item": "Bolt", "quantity": "15",
                                                                         "lot": "L1"}]})
    assert (no.code, str(no)) == ("bin_required", TAKEN.format(qty="15"))
    assert no.data["field"] == "lines.0.bin"
    no = refused(b, "return_to_supplier", {"receipt": first, "lines": [
        {"item": "Bolt", "quantity": "6", "lot": "L1"}, {"item": "Bolt", "quantity": "6", "lot": "L1"}]})
    assert (no.code, str(no)) == ("bin_required", TAKEN.format(qty="12"))
    assert no.data["field"] == "lines.1.bin"
    assert ledger_lines(b) == before
    assert places(b, "Bolt") == {"A-01": D(10), "B-02": D(10), "unassigned": D(30)}

    _, out = approved(b, "return_to_supplier", receipt=first,
                      lines=[{"item": "Bolt", "quantity": "10", "lot": "L1", "bin": "A-01"}])
    assert out.data["total"] == "50.00"
    assert places(b, "Bolt") == {"A-01": D(0), "B-02": D(10), "unassigned": D(30)}

    _, out = approved(b, "return_to_supplier", receipt=second, lines=[{"item": "Bolt", "quantity": "5", "lot": "L2"}])
    assert out.data["total"] == "27.50"
    assert places(b, "Bolt") == {"A-01": D(0), "B-02": D(10), "unassigned": D(25)}
    assert b.head("Bolt", MAIN) == (D(35), D("187.50"))
    b.verify()


def _id_by_name(b: Books, name: str) -> str:
    from erpclaw_core import models as m

    with b.engine.connect() as conn:
        return conn.execute(select(m.item.c.id).where(m.item.c.company_id == b.company,
                                                      m.item.c.name == name)).scalar_one()



def test_the_entry_bin_tables_migration_is_the_declared_table():
    """The stock revision that adds the entry-bin table: it follows the default-bin revision, creates the one table,
    and its frozen DDL is the declared table's; no row is backfilled."""
    path = Path(t.__file__).parent / "migrations" / "versions" / "stock_0011_entry_bins.py"
    spec = importlib.util.spec_from_file_location("reversal_bin_follow_stock_0011", path)
    rev = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(rev)
    assert (rev.revision, rev.down_revision, rev.creates, rev.NO_CHANGE) == (
        "stock_0011", "stock_0010", ("stock_entry_bin",), ("stock_entry_bin",))
    assert t.TABLES[-1] is t.entry_bin and t.entry_bin.info["owner"] == "stock"
    rendered = str(CreateTable(t.entry_bin).compile(dialect=postgresql.dialect()))
    assert [re.sub(r"\s+", " ", x.strip()) for x in rev.DDL] == [re.sub(r"\s+", " ", rendered.strip())]
