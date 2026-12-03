"""No-money scenarios for the file imports of customers and suppliers."""


def _hold(engine, name, text):
    from move_in_support import hold_as_csv, hold_csv

    data = text.encode("utf-8")
    first = data.decode("utf-8-sig").splitlines()[0] if data else ""
    if "," in first or "\t" in first:
        hold_csv(engine, "owner", name, data)
    else:
        hold_as_csv(engine, "owner", name, data)


def import_customers(request, engine):
    _hold(engine, "scenario-customers.csv", "Customer\nScenario Customer\n")
    return ({"file": "scenario-customers.csv", "source": "spreadsheet",
             "column_map": {"Customer": "customer"}}, "")


def import_suppliers(request, engine):
    _hold(engine, "scenario-suppliers.csv", "Supplier\nScenario Supplier\n")
    return ({"file": "scenario-suppliers.csv", "source": "spreadsheet",
             "column_map": {"Supplier": "supplier"}}, "")


NO_MONEY_SCENARIOS = {"import_movein_customers": import_customers,
                      "import_movein_suppliers": import_suppliers}
