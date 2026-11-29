def add_person(request, engine):
    return {"name": "Priya", "role": "bookkeeper"}, ""

NO_MONEY_SCENARIOS = {"add_person": add_person}
