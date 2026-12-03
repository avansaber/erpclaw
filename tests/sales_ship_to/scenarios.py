"""No-money scenario for setting a shipping address: one row written, nothing posted."""
from __future__ import annotations


def set_ship_to_address(request, engine):
    return ({"customer": "Hooli", "address_line1": "9 Warehouse Avenue", "city": "Shelbyville",
             "postcode": "54321", "country": "US"},
            "Set Hooli's shipping address to 9 Warehouse Avenue, Shelbyville.")


NO_MONEY_SCENARIOS = {
    "set_ship_to_address": set_ship_to_address,
}
