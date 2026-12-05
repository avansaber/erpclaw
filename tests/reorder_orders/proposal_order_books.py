"""Books for the order-from-proposals tests: the reorder tests' own books, the card proposed and
approved, and the purchase orders read back."""
from __future__ import annotations

import sys
from decimal import Decimal
from pathlib import Path

from sqlalchemy import func, select

TESTS = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(TESTS / "reorder"))

from reorder_books import fresh, proposals, refused, set_level, supplier  # noqa: E402,F401

from erpclaw_core import approvals  # noqa: E402
from erpclaw_core import models as m  # noqa: E402
from erpclaw_core.plugins import REGISTRY  # noqa: E402
from erpclaw_purchases import order_tables as ot  # noqa: E402

NAME = "order_from_proposals"
DELIVERY = "2026-11-20"


def sell(b, item: str, quantity: str, rate: str) -> None:
    """One approved invoice for the item, through its own card."""
    card, out = b.run("create_invoice", customer="Acme Corporation",
                      items=[{"item": item, "quantity": quantity, "rate": rate}])
    assert out.status == "committed", (out.status, out.text)


def propose(b, **fields):
    """The order card for the fields, not yet approved."""
    card = approvals.propose(b.engine, REGISTRY.contracts[NAME], {"delivery_date": DELIVERY, **fields},
                             company_id=b.company)
    assert card.status == "card", (card.status, card.text)
    return card


def approve(b, card):
    return approvals.approve(b.engine, card.approval_id, card.digest)


def rows(card) -> list[tuple[str, str]]:
    """The card's own rows, after the company row the engine puts first."""
    return [tuple(line) for line in card.card["lines"][1:]]


def figures(card) -> list[tuple[str, list[str]]]:
    """Each card row's label with the figure values it shows, in row order."""
    return [(label, [a["value"] for a in card.card["amounts"]
                     if a.get("where") == "lines" and a.get("index") == n])
            for n, (label, _) in enumerate(card.card["lines"]) if n > 0]


def order_count(b) -> int:
    with b.engine.connect() as conn:
        return conn.execute(select(func.count()).select_from(ot.purchase_order).where(
            ot.purchase_order.c.company_id == b.company)).scalar_one()


def orders(b) -> list[dict]:
    """The company's purchase orders by number: number, supplier, status, total, and each line's item,
    quantity and rate."""
    po, pl = ot.purchase_order, ot.purchase_order_line
    with b.engine.connect() as conn:
        heads = conn.execute(select(po.c.id, po.c.number, po.c.status, po.c.total, m.party.c.name).join(
            m.party, m.party.c.id == po.c.supplier_id).where(po.c.company_id == b.company)
            .order_by(po.c.number)).all()
        out = []
        for head in heads:
            lines = conn.execute(select(m.item.c.name, pl.c.quantity, pl.c.rate).join(
                m.item, m.item.c.id == pl.c.item_id).where(pl.c.order_id == head.id)
                .order_by(pl.c.line_no)).all()
            out.append({"number": head.number, "supplier": head.name, "status": head.status,
                        "total": Decimal(head.total),
                        "lines": [(line.name, Decimal(line.quantity), Decimal(line.rate)) for line in lines]})
    return out
