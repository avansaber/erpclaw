"""Money scenario for the spend the expenses plugin posts."""


def record_expense(request, engine):
    return ({"amount": "45.00", "account": "Electricity", "note": "October electricity top-up."},
            "Record 45.00 spent on electricity.")


MONEY_SCENARIOS = {"record_expense": record_expense}
