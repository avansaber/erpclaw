def add_person(request, engine):
    return {"name": "Priya", "role": "bookkeeper"}, ""


def _with_priya(engine) -> None:
    """Priya, a bookkeeper in these books, for the cards that change or remove a person."""
    from erpclaw_core import administration
    from erpclaw_core.common import company_ctx

    with engine.begin() as conn:
        administration.add_person(conn, "Priya", "bookkeeper", company_ctx(conn).company_id)


def change_person(request, engine):
    _with_priya(engine)
    return {"name": "Priya", "role": "viewer"}, ""


def remove_person(request, engine):
    _with_priya(engine)
    return {"name": "Priya"}, ""


NO_MONEY_SCENARIOS = {"add_person": add_person, "change_person": change_person, "remove_person": remove_person}
