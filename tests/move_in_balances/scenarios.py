"""Scenarios for the opening balances import: the card posts one opening voucher, so it moves money."""
from erpclaw_core.common import new_id


def import_movein_balances(request, engine):
    """A two-row trial balance, the bank against the opening balance equity account, held by the person who
    prepares the card under a file name of its own."""
    from erpclaw_core import door
    from move_in_support import hold_csv

    name = f"balances-{new_id()[:8]}.csv"
    owner = door.person(engine)
    hold_csv(engine, owner["name"], name, b"Account,Debit,Credit\n1100,4200.00,\n3900,,4200.00\n")
    return ({"file": name, "source": "spreadsheet",
             "column_map": {"Account": "account", "Debit": "debit", "Credit": "credit"}},
            f"Import the opening balances in {name}.")


MONEY_SCENARIOS = {"import_movein_balances": import_movein_balances}
