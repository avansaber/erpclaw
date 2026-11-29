"""The door refuses an action that the tool list does not offer, and the engine
computes the route digest of `consent_hosted_model` itself; a digest that a caller sends is never stored."""
from __future__ import annotations

import pytest
from pydantic import ValidationError
from sqlalchemy import func, select

from erpclaw_core import approvals, door, models as m
from erpclaw_core.common import Refusal
from erpclaw_core.hosted_consent import route_fields
from erpclaw_core.plugins import REGISTRY

FORGED = "f" * 64


def _route(**changes) -> dict:
    return dict(route_fields("muse", "muse", "muse-spark-1.3", "api.meta.ai"), **changes)


def _cards(engine) -> int:
    with engine.connect() as conn:
        return conn.execute(select(func.count()).select_from(m.approval)).scalar_one()


def _consents(engine) -> list[dict]:
    with engine.connect() as conn:
        return [dict(row) for row in conn.execute(select(m.hosted_books_consent)).mappings()]


@pytest.mark.parametrize("fields", [_route(), _route(route_digest=FORGED)], ids=["computed", "forged"])
def test_door_act_refuses_the_hidden_consent_action_with_nothing_fits(engine, fields):
    owner = door.person(engine)
    offered = [t["function"]["name"] for t in door.tools(engine, owner)]
    assert "consent_hosted_model" not in offered
    before = _cards(engine)
    reply = door.act(engine, "consent_hosted_model", dict(fields), owner)
    assert reply["kind"] == "nothing_fits", reply
    assert reply["action"] == "consent_hosted_model"
    assert "consent_hosted_model" not in reply["actions"]
    assert reply["actions"] == offered
    assert _cards(engine) == before
    assert _consents(engine) == []


def test_door_act_still_refuses_an_unknown_action_with_nothing_fits(engine):
    reply = door.act(engine, "run_payroll", {}, door.person(engine))
    assert reply["kind"] == "nothing_fits" and reply["action"] == "run_payroll"


def test_a_forged_route_digest_makes_no_card_and_no_consent(engine):
    contract = REGISTRY.contracts["consent_hosted_model"]
    before = _cards(engine)
    try:
        card = approvals.propose(engine, contract, _route(route_digest=FORGED))
    except (Refusal, ValidationError):
        card = None
    if card is not None:  # the fault: the forged digest reaches a card, and its approval stores it
        approvals.approve(engine, card.approval_id, card.digest)
    assert [row["route_digest"] for row in _consents(engine)] == []
    assert card is None
    assert _cards(engine) == before


def test_the_engine_computes_the_route_digest_and_stores_only_its_own(engine):
    contract = REGISTRY.contracts["consent_hosted_model"]
    sent = _route()
    expected = sent.pop("route_digest")
    card = approvals.propose(engine, contract, sent)
    assert card.status == "card"
    done = approvals.approve(engine, card.approval_id, card.digest)
    assert done.status == "committed"
    rows = _consents(engine)
    assert len(rows) == 1 and rows[0]["status"] == "live"
    assert rows[0]["route_digest"] == expected


def test_the_computed_digest_covers_every_route_field(engine):
    contract = REGISTRY.contracts["consent_hosted_model"]
    base = contract.input_model.model_validate({k: v for k, v in _route().items() if k != "route_digest"})
    for name in ("profile_name", "provider", "model_id", "endpoint_host",
                 "route_version", "retention_version", "wording_version"):
        changed = {k: v for k, v in _route(**{name: "x" + _route()[name]}).items() if k != "route_digest"}
        assert contract.input_model.model_validate(changed).route_digest != base.route_digest, name
