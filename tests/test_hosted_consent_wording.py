"""A consent covers only the words reviewed for its own version, and every route must name its host."""
import pytest

from erpclaw_core import approvals
from erpclaw_core.common import Refusal
from erpclaw_core.hosted_consent import REVIEWED_WORDING, TEXT, WORDING_VERSION, paragraph_parts, route_fields
from erpclaw_core.plugins import REGISTRY


def proposal(engine, args):
    return approvals.propose(engine, REGISTRY.contracts["consent_hosted_model"], args)


def words():
    return {"recipient": "Your request goes to Example.", "training": "Example does not train on this."}


def test_version_10_words_do_not_cover_a_version_11_route(engine, monkeypatch):
    monkeypatch.setitem(REVIEWED_WORDING, ("other", "10"), words())
    args = route_fields("other", "other", "model", "models.example.test")
    assert args["wording_version"] == WORDING_VERSION == "11"
    books = proposal(engine, args).card["books"]
    assert books == paragraph_parts(args) + [TEXT[k] for k in ("photo", "guard", "undo", "withdraw", "private",
                                                              "unknown_retention")]
    for word in words().values():
        assert word not in books


def test_current_version_words_are_shown(engine, monkeypatch):
    monkeypatch.setitem(REVIEWED_WORDING, ("other", WORDING_VERSION), words())
    args = route_fields("other", "other", "model", "models.example.test")
    books = proposal(engine, args).card["books"]
    assert books[:2] == paragraph_parts(args)
    for word in words().values():
        assert word in books


def test_muse_route_without_a_host_is_refused(engine):
    for profile in ("muse", "other"):
        with pytest.raises(Refusal) as refused:
            proposal(engine, route_fields(profile, "muse", "model", ""))
        assert refused.value.code == "consent_unavailable"
        assert refused.value.message == TEXT["invalid_host"]
    card = proposal(engine, route_fields("muse", "muse", "muse-spark-1.3", "api.meta.ai")).card
    assert TEXT["recipient"] in card["books"]
    assert [TEXT["details"], "api.meta.ai, muse-spark-1.3, muse"] in card["lines"]


def test_non_muse_route_without_a_host_is_refused_and_with_one_shows_it(engine):
    with pytest.raises(Refusal) as refused:
        proposal(engine, route_fields("other", "other", "model", ""))
    assert refused.value.message == TEXT["invalid_host"]
    args = route_fields("other", "other", "model", "models.example.test:443")
    card = proposal(engine, args).card
    assert card["books"][:2] == paragraph_parts(args)
    assert [TEXT["details"], "models.example.test:443, model, other"] in card["lines"]
