"""Scenarios for the item import: the item table keeps each item's price, as adding an item by hand does;
it posts nothing."""
from erpclaw_core.common import new_id


def import_movein_items(request, engine):
    """A one-row file of a service item, held by the person who prepares the card; its bytes differ on each call,
    so the file is new to the books."""
    from erpclaw_core import door
    from move_in_support import hold_csv

    tag = new_id()[:8]
    name = f"items-{tag}.csv"
    owner = door.person(engine)
    hold_csv(engine, owner["name"], name, f"Item,Price,Unit,Kind\nCedar Shim Pack {tag},14.25,each,service\n".encode())
    return ({"file": name, "source": "spreadsheet",
             "column_map": {"Item": "item", "Price": "price", "Unit": "unit", "Kind": "kind"}},
            f"Import the items in {name}.")


NO_MONEY_SCENARIOS = {"import_movein_items": import_movein_items}

NO_MONEY_UPDATES = {"import_movein_items": {"item": None}}
