"""Scenario for an open order brought from the old system: one order, part delivered before the
move, through its card. It writes the order's money rows and posts nothing."""
from __future__ import annotations


def import_movein_open_order(request, engine):
    return ({"customer": "Hooli", "items": [{"item": "Copper Wire", "quantity": "4", "delivered_before_move": "1"}],
             "delivery_date": "2026-11-30", "import_ref": "OLD-901"},
            "Bring in open order OLD-901: Hooli ordered 4 Copper Wire for delivery on 30 Nov 2026, of which 1 was "
            "delivered before the move.")


NO_MONEY_SCENARIOS = {"import_movein_open_order": import_movein_open_order}

NO_MONEY_UPDATES = {"import_movein_open_order": {"sales_order": None, "sales_order_line": None}}
