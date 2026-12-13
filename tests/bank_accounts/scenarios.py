"""No-money scenario for add_bank_account."""


def add_bank_account(request, engine):
    return ({"name": "Savings ··4421"}, "Add my savings account ending 4421.")


NO_MONEY_SCENARIOS = {"add_bank_account": add_bank_account}
