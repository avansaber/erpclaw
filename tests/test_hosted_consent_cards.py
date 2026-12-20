"""The owner card binds the reviewed words and the selected route."""
import json

import pytest
from sqlalchemy import select

from erpclaw_core import approvals, models as m
from erpclaw_core.common import Refusal
from erpclaw_core.hosted_consent import TEXT, REVIEWED_WORDING, WORDING_VERSION, consent_matches_route, live_consent, route_fields
from erpclaw_core.plugins import REGISTRY


def fields(model="muse-spark-1.3-contributor"):
    return route_fields("muse", "muse", model, "api.meta.ai")


def proposal(engine, args=None):
    return approvals.propose(engine, REGISTRY.contracts["consent_hosted_model"], args or fields())


def test_muse_words_and_details_and_date_source(engine):
    from erpclaw_core.hosted_consent import paragraph_parts
    card = proposal(engine).card
    assert card["books"] == paragraph_parts(fields()) + [TEXT[k] for k in (
        "recipient", "sharing", "contributor_training", "third_party", "photo", "guard", "undo", "withdraw",
        "private", "unknown_retention")]
    assert card["books"][0].startswith("To answer you, muse-spark-1.3-contributor from Meta reads ")
    assert ["Details", "api.meta.ai, muse-spark-1.3-contributor, muse"] in card["lines"]
    assert not card.get("date_source")
    standard = proposal(engine, fields("muse-spark-1.3")).card
    assert TEXT["standard_training"] in standard["books"]
    assert TEXT["contributor_training"] not in standard["books"]


def test_the_paragraph_covers_a_non_muse_route(engine, monkeypatch):
    from erpclaw_core.hosted_consent import paragraph_parts
    args = route_fields("other", "other", "model", "models.example.test")
    assert proposal(engine, args).card["books"] == paragraph_parts(args) + [
        TEXT[k] for k in ("photo", "guard", "undo", "withdraw", "private", "unknown_retention")]
    with pytest.raises(Refusal):
        proposal(engine, route_fields("other", "muse", "model", "models.example.test"))
    words = {"recipient": "Your request goes to Example.", "training": "Example does not train on this."}
    monkeypatch.setitem(REVIEWED_WORDING, ("other", WORDING_VERSION), words)
    card = proposal(engine, args)
    assert card.card["books"][:2] == paragraph_parts(args) and all(w in card.card["books"][2:] for w in words.values())
    assert approvals.approve(engine, card.approval_id, card.digest).status == "committed"
    with engine.connect() as conn:
        row = live_consent(conn, conn.execute(select(m.company.c.id)).scalars().first(), args)
        assert row is not None
        stored = conn.execute(select(m.approval.c.card_json).where(m.approval.c.id == card.approval_id)).scalar_one()
        assert json.loads(stored)["books"][:2] == paragraph_parts(args)


@pytest.mark.parametrize("field", ["route_digest", "retention_version", "endpoint_host", "model_id"])
def test_changed_route_voids_consent(field):
    route = fields()
    consent = dict(route, status="live")
    assert consent_matches_route(consent, route)
    changed = dict(route, **{field: "changed"})
    assert not consent_matches_route(consent, changed)


def test_reviewed_retention_is_shown_verbatim(engine, monkeypatch):
    from erpclaw_core.hosted_consent import REVIEWED_RETENTION

    text = "Requests are retained briefly."
    monkeypatch.setitem(REVIEWED_RETENTION, ("muse", "1"), text)
    assert text in proposal(engine).card["books"]
