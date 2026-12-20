from erpclaw_core import door
from conftest import IS_SQLITE_RUN

from test_rule_bands import _bill, _card, _needs, _people, _posted, _rule, _supplier
import pytest


def test_removed_approver_leaves_the_owner_in_the_reached_band(engine):
    """A demoted approver is refused. After removal, only the owner is left in the reached set of rules."""
    people = _people(engine)
    owner, sam, lisa = people["owner"], people["Sam"], people["Lisa"]
    _supplier(engine, owner)
    _rule(engine, owner, "record_bill", "1000.00", "Lisa")
    _rule(engine, owner, "record_bill", "5000.00", "Priya")
    _rule(engine, owner, "record_bill", "7000.00", "Lisa", applies_to="Sam")
    if IS_SQLITE_RUN:  # file books refuse people changes on a second person; demote her row as setup
        from sqlalchemy import delete, select as _select

        from erpclaw_core import models as _m

        with engine.begin() as conn:
            pid = conn.execute(_select(_m.principal.c.id).where(_m.principal.c.name == "Priya")).scalar_one()
            conn.execute(delete(_m.principal_grant).where(_m.principal_grant.c.principal_id == pid))
    else:
        _posted(engine, owner, _card(engine, owner, "change_person", {"name": "Priya", "role": "bookkeeper"}))

    before = _bill(engine, sam, "6000.00", "demoted-approver")
    assert _needs(engine, before["card_id"])["waits_for"] == "Priya (bills from 5,000.00)"
    refused = door.approve(engine, before["card_id"], before["digest"], door.person(engine, "Priya"))
    if IS_SQLITE_RUN:  # the door refuses a second person before the card's own guard
        assert (refused["kind"], refused["code"]) == ("refusal", "single_person")
    else:
        assert (refused["kind"], refused["code"]) == ("refusal", "forbidden")
        assert refused["text"] == "You may not approve and post in this company; nothing was saved."

    if IS_SQLITE_RUN:  # file books refuse people changes on a second person; disable her row as setup
        from sqlalchemy import update as _update

        from erpclaw_core import models as _m

        with engine.begin() as conn:
            conn.execute(_update(_m.principal).where(_m.principal.c.name == "Priya").values(disabled=True))
    else:
        _posted(engine, owner, _card(engine, owner, "remove_person", {"name": "Priya"}))
    bill = _bill(engine, sam, "6000.00", "removed-approver")
    assert _needs(engine, bill["card_id"]) == {
        "amount": "6000.00",
        "approvers": [owner["id"]],
        "waits_for": "the owner (bills from 5,000.00)",
    }
    refused = door.approve(engine, bill["card_id"], bill["digest"], lisa)
    if IS_SQLITE_RUN:
        assert (refused["kind"], refused["code"]) == ("refusal", "single_person")
    else:
        assert (refused["kind"], refused["code"]) == ("refusal", "forbidden")
    assert _posted(engine, owner, bill)["approved_by"] == "owner"
