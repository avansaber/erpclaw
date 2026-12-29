"""Texts: the grants message names what to do; the consent facts name no
provider and no private option; the three old model key names are gone."""
from __future__ import annotations

import json

import pytest
from sqlalchemy.engine import make_url


@pytest.mark.postgres_only("roles and grants")
def test_grants_message_names_what_to_do(engine, runtime_login):
    from erpclaw_core import grants
    from erpclaw_core.grants import GrantsRefused

    role = make_url(runtime_login).username
    with engine.begin() as conn:
        conn.exec_driver_sql(f'REVOKE SELECT ON books_identity FROM "{role}"')
        with pytest.raises(GrantsRefused) as caught:
            grants.verify_grants(conn, role)
    message = str(caught.value)
    assert "does not hold exactly its policy" in message
    assert "books_identity: lacks SELECT" in message
    assert "erpclaw grants" not in message
    assert "As the owner, set its rights back to exactly the policy" in message
    assert "When something goes wrong" in message
    assert "must be removed by their grantor" in message


def test_consent_facts_name_no_provider_and_no_private_option():
    from erpclaw_core.hosted_consent import TEXT

    words = " ".join(TEXT[k] for k in ("recorded", "recipient", "sharing", "contributor_training",
                                      "standard_training", "third_party", "guard", "undo", "private"))
    assert "private option" not in words
    for name in ("Meta", "Muse", "Anthropic", "OpenRouter"):
        assert name not in words


def test_consent_cards_carry_no_private_option(engine):
    from erpclaw_core import approvals
    from erpclaw_core.hosted_consent import route_for_request
    from erpclaw_core.plugins import REGISTRY

    for provider, model in (("muse", "muse-spark-1.3"), ("anthropic", "claude-sonnet-5-5"),
                            ("openrouter", "qwen/qwen3.5-9b")):
        args = route_for_request(provider, model,
                                 endpoint="api.meta.ai:443" if provider == "muse" else "models.example.test:443")
        card = approvals.propose(engine, REGISTRY.contracts["consent_hosted_model"], args).card
        assert "private option" not in json.dumps(card)


def test_old_model_key_names_are_gone():
    from erpclaw_core import secrets
    from erpclaw_core.common import Refusal

    assert not hasattr(secrets, "SECRET_NAMES") and "key_names" in __import__("erpclaw_core.manifest", fromlist=["Manifest"]).Manifest.model_fields
    for target in ("muse", "qwen3_5_9b_openrouter_primeintellect",
                   "qwen3_5_9b_openrouter_deepinfra"):
        assert target not in secrets.MODEL_ITEMS
        with pytest.raises(Refusal) as caught:
            secrets.read_secret("model_key", target, consumer="assistant")
        assert caught.value.code == "not_found"
