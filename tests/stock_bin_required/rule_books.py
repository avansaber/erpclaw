"""Books for the bin rule tests, on the bin tests' books (Main Warehouse, the default, holding 100 Widget at 12.00),
and the readers the rule tests share: what a bin holds, the bin a voucher line names, and the refusal a card meets."""
from __future__ import annotations

import sys
from decimal import Decimal
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "warehouse_bins"))

from bin_books import DAY, Books, approved, card, figures, fresh, ledger_lines, lines, read, refused  # noqa: E402,F401
from sqlalchemy import select  # noqa: E402

from erpclaw_core import approvals  # noqa: E402
from erpclaw_core.plugins import REGISTRY  # noqa: E402
from erpclaw_stock import tables as t  # noqa: E402
from erpclaw_stock.bins import bin_quantities  # noqa: E402

D = Decimal
SUPPLIER = "Elm Bearing Foundry"


def binned(b: Books, *codes: str, warehouse: str = "Main Warehouse") -> None:
    """Add the bins to the warehouse, each by its approved card."""
    for code in codes:
        approved(b, "add_bin", warehouse=warehouse, code=code)


def put(b: Books, item: str, quantity: str, to_bin: str, warehouse: str = "Main Warehouse") -> None:
    """Move unassigned goods of the item into the bin by its approved card."""
    approved(b, "move_between_bins", warehouse=warehouse, item=item, quantity=quantity, to_bin=to_bin)


def places(b: Books, item: str, warehouse: str = "Main Warehouse") -> dict[str, Decimal]:
    """What each bin of the warehouse holds of the item, and the unassigned rest, by code."""
    with b.engine.connect() as conn:
        found = bin_quantities(b.ctx(conn), b.ids[item], b.ids[warehouse])
    return {**{p["code"]: p["qty"] for p in found["bins"]}, "unassigned": found["unassigned"]["qty"]}


def line_bins(b: Books, number: str) -> list[tuple[int, str | None]]:
    """(line number, bin code) of each stock voucher line of the voucher with this number."""
    v, vl, bn = t.voucher, t.voucher_line, t.bin
    with b.engine.connect() as conn:
        rows = conn.execute(select(vl.c.line_no, bn.c.code).join(v, v.c.id == vl.c.voucher_id).outerjoin(
            bn, bn.c.id == vl.c.bin_id).where(v.c.company_id == b.company, v.c.number == number).order_by(
            vl.c.line_no)).all()
    return [tuple(r) for r in rows]


def supplier(b: Books, name: str = SUPPLIER) -> None:
    """A supplier of the books, for goods received, by its approved card."""
    approved(b, "add_supplier", name=name)


def receipt(**line) -> dict:
    """The fields of goods received today from the supplier, still owed, into Main Warehouse."""
    return {"supplier": SUPPLIER, "settlement": "still_owed", "warehouse": "Main Warehouse",
            "lines": [{"item": "Widget", "rate": "12.00", **line}]}


def not_committed(b: Books, shown) -> approvals.Outcome:
    """Approve a card that must not commit; its outcome."""
    out = approvals.approve(b.engine, shown.approval_id, shown.digest)
    assert out.status != "committed", (out.status, out.text)
    return out


def contract(name: str):
    return REGISTRY.contracts[name]
