"""Scenarios for chart writes that move no money."""


def add_account(request, engine):
    return ({"name": "Fuel costs", "parent": "6000"},
            "Add an account for fuel costs under expenses.")


NO_MONEY_SCENARIOS = {"add_account": add_account}
