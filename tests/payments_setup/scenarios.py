"""The set_up_payments scenario for writes that move no money."""


def set_up_payments(request, engine):
    return ({}, "Set up online payments.")


NO_MONEY_SCENARIOS = {"set_up_payments": set_up_payments}
