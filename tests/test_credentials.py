"""The one list of key shapes: each connector's key is caught and named in plain words, never by its value; ordinary
words pass in what a person types; a change to the books keeps the strict name rule.

Every sample is made at run time from its prefix and random characters, so no key-shaped value is written in a file.
"""
from __future__ import annotations

import asyncio
import secrets
import uuid

import pytest
from mcp import Client
from sqlalchemy import func, select, update

from erpclaw_core import credentials, door
from erpclaw_core import models as m
from erpclaw_core.common import Refusal
from tests.books_server.test_books_server_helpers import build_open, meta, tool_payload

ALNUM = "ABCDEFGHJKLMNPQRSTUVWXYZabcdefghijkmnopqrstuvwxyz0123456789"
LETTERS = "ABCDEFGHJKLMNPQRSTUVWXYZabcdefghijkmnopqrstuvwxyz"


def _random(alphabet: str, length: int) -> str:
    return "".join(secrets.choice(alphabet) for _ in range(length))


# label, the words the person reads, how a sample is made now
# every sample is a fake key, built at run time, for the detector test
SAMPLES = [
    ("stripe_secret_key", "a Stripe key", lambda: "sk_live_" + _random(ALNUM, 24)),
    ("stripe_secret_key", "a Stripe key", lambda: "sk_test_" + _random(ALNUM, 24)),
    ("stripe_restricted_key", "a Stripe key", lambda: "rk_live_" + _random(ALNUM, 24)),
    ("stripe_restricted_key", "a Stripe key", lambda: "rk_test_" + _random(ALNUM, 24)),
    ("stripe_webhook_secret", "a Stripe webhook secret", lambda: "whsec_" + _random(ALNUM, 32)),
    ("openrouter_key", "an OpenRouter key", lambda: "sk-or-v1-" + _random("0123456789abcdef", 64)),
    ("anthropic_key", "an Anthropic key", lambda: "sk-ant-api03-" + _random(ALNUM, 40)),
    ("anthropic_key", "an Anthropic key", lambda: "sk-ant-" + _random(ALNUM, 16)),
    ("openai_key", "an OpenAI key", lambda: "sk-proj-" + _random(ALNUM, 40)),
    ("google_api_key", "a Google API key", lambda: "AIza" + _random(ALNUM, 35)),
    ("gitlab_token", "a GitLab token", lambda: "glpat-" + _random(ALNUM, 20)),
    ("huggingface_token", "a Hugging Face token", lambda: "hf_" + _random(LETTERS, 34)),
    # fake key, built at run time, for the detector test
    ("private_key", "a private key", lambda: "-----BEGIN RSA " + "PRIVATE KEY-----\n" + _random(ALNUM, 64)),
    ("aws_access_key", "an AWS access key", lambda: "AKIA" + _random("ABCDEFGHIJKLMNOPQRSTUVWXYZ234567", 16)),
    ("github_token", "a GitHub token", lambda: "ghp_" + _random(ALNUM, 36)),
    ("slack_token", "a Slack token", lambda: "xoxb-" + _random(ALNUM, 30)),
    ("bearer_token", "a sign-in token", lambda: "Bearer " + _random(ALNUM, 32)),
    ("jwt", "a sign-in token",
     lambda: f"eyJ{_random(ALNUM, 12)}.eyJ{_random(ALNUM, 12)}.{_random(ALNUM, 24)}"),
    ("database_url_password", "a password in a web address",
     lambda: f"postgres://ana:{_random(ALNUM, 12)}@db.example.com/books"),
]
ORDINARY = ["Secret: Santa gifts budget 200", "Token: 4 bus tokens at 2.50", "[x]" * 70, "Token: " + "🚌" * 4]
STRIPE_AND_GOOGLE_KEYS = [
    ("sk_live_", "stripe_secret_key", 24),
    ("rk_live_", "stripe_restricted_key", 24),
    ("whsec_", "stripe_webhook_secret", 32),
    ("AIza", "google_api_key", 35),
]
KEY_FORMATS = ("({})", "_{}_", "{}_old", "{}-x")


def key_near_misses(prefix: str) -> list[str]:
    return [prefix, prefix + "short"]


def key_formats(label: str) -> tuple[str, ...]:
    return (*KEY_FORMATS, "{}X") if label == "google_api_key" else KEY_FORMATS


@pytest.mark.parametrize(("prefix", "label", "length"), STRIPE_AND_GOOGLE_KEYS,
                         ids=[label for _, label, _ in STRIPE_AND_GOOGLE_KEYS])
def test_check_recognizes_stripe_and_google_keys(prefix, label, length):
    """Test 1: only complete Stripe and Google shapes in ordinary text are refused."""
    sample = prefix + _random(ALNUM, length)
    for key_format in key_formats(label):
        text = f"The note contained {key_format.format(sample)} in passing."
        assert credentials.check(text) == label, key_format
        assert credentials.check_typed(text) == label, key_format
        with pytest.raises(Refusal) as refused:
            credentials.refuse(text)
        assert refused.value.code == "credential_refused"
        assert str(refused.value) == credentials.CREDENTIAL_REFUSED
        assert sample not in repr(refused.value.__dict__)
        assert credentials.scrub(text) == f"{label} {credentials.WITHHELD}"

    for ordinary in key_near_misses(prefix):
        text = f"The note mentioned {ordinary} in passing."
        assert credentials.check(text) is None
        assert credentials.check_typed(text) is None


def test_anthropic_keys_after_an_underscore_are_recognized():
    make = next(make for label, _, make in SAMPLES if label == "anthropic_key")
    sample = make()
    for text in (f"About _{sample}_ in the note", f"About key_{sample} in the note"):
        assert credentials.check(text) == "anthropic_key"
        assert credentials.check_typed(text) == "anthropic_key"


def test_books_to_chat_withholds_keys_next_to_punctuation(engine):
    """A saved customer name with a key is withheld before the chat receives the result."""
    samples = [(label, prefix + _random(ALNUM, length), key_formats(label))
               for prefix, label, length in STRIPE_AND_GOOGLE_KEYS]
    samples.extend((label, make(), ("_{}_", "key_{}")) for label, _, make in SAMPLES if label == "anthropic_key")
    owner = door.person(engine)
    with engine.connect() as conn:
        customer = conn.execute(select(m.party.c.id).where(m.party.c.name == "Acme Corporation")).scalar_one()

    async def scenario():
        built = build_open(engine, owner, open_page=False)
        async with Client(built.mcp_server, mode="legacy") as client:
            for label, sample, formats in samples:
                for key_format in formats:
                    with engine.begin() as conn:
                        conn.execute(update(m.party).where(m.party.c.id == customer)
                                     .values(name=f"Acme Corporation {key_format.format(sample)}"))
                    result = await client.call_tool("list_customers", {}, meta=meta("key-scan"))
                    assert not result.is_error
                    assert tool_payload(result) == {"kind": "read", "text": credentials.WITHHELD}, (label, key_format)
                    assert all(sample not in getattr(block, "text", "") for block in result.content)

    asyncio.run(scenario())


@pytest.mark.parametrize(("label", "words", "make"), SAMPLES, ids=[f"{s[0]}-{i}" for i, s in enumerate(SAMPLES)])
def test_each_connector_key_shape_is_caught_with_its_label(label, words, make):
    sample = make()
    text = f"Here it is {sample} thanks"
    # what a person types, what a change would save, what the books send back: the same label, named in plain words
    assert credentials.check_typed(text) == label
    assert credentials.check_typed(f"receipt_{sample}_copy.pdf") == label
    assert credentials.check(text) == label
    assert credentials.check({"rows": [{"memo": text}]}) == label
    assert credentials.kind(label) == words
    # a key behind a name the name rule does not know is caught by its shape
    assert credentials.check("STRIPE_SECRET_KEY=" + sample) in (label, "password_assignment")


def test_the_stripe_and_google_keys_have_labels_of_their_own():
    """The connectors' keys are no longer caught under another label or missed."""
    assert credentials.check("STRIPE_SECRET_KEY=sk_live_" + _random(ALNUM, 24)) == "stripe_secret_key"
    assert credentials.check("sk-ant-admin01-" + _random(ALNUM, 40)) == "anthropic_key"
    assert [label for label, *_ in credentials.SHAPES][:3] == [
        "stripe_secret_key", "stripe_restricted_key", "stripe_webhook_secret"]
    assert credentials.TYPED_SHAPES[:-1] == credentials.CARD_SHAPES[:-1] == credentials.SHAPES


def test_ordinary_words_pass_in_typed_text():
    assert credentials.check_typed("Invoice42sk-" + _random(ALNUM, 48) + ".pdf") == "openai_key"
    assert credentials.check_typed("risk-management-questionnaire.pdf") is None
    for text in ORDINARY:
        assert credentials.check_typed(text) is None, text
    # a credential's name with a one-token value of 8 or more characters is still caught in typed text
    assert credentials.check_typed("password: " + _random(ALNUM, 12)) == "password_assignment"
    assert credentials.check_typed('{"api_key": "' + _random(ALNUM, 12) + '"}') == "password_assignment"
    assert credentials.check_typed("password: x") is None
    assert credentials.check_typed("Token: " + "🚌" * 7) is None
    assert credentials.check_typed("Token: " + "🚌" * 8) == "password_assignment"
    for name in ("PayPal client ID", "paypal_client_id", "paypal_client_secret", "client_secret"):
        assert credentials.check_typed(f"{name}: " + _random(ALNUM, 24)) == "password_assignment"
        assert credentials.check(f"{name}: x") == "password_assignment"
    for name in ("paypal_client_id", "paypal_client_secret", "client_secret"):
        assert credentials.check({"connection": {name: _random(ALNUM, 24)}}) == "password_assignment"
    # the strict rules stay for what a change would save
    assert credentials.check(ORDINARY[0]) == credentials.check(ORDINARY[1]) == "password_assignment"
    assert credentials.check(ORDINARY[2]) == credentials.UNREADABLE


def test_card_arguments_keep_the_strict_name_rule(engine):
    owner = door.person(engine)

    def customers() -> int:
        with engine.connect() as conn:
            return conn.execute(select(func.count()).select_from(m.party)).scalar_one()

    before = customers()
    for name in ("Acme password: x", "Secret: Santa gifts budget 200", "Stripe " + "sk_test_" + _random(ALNUM, 24)):
        refused = door.act(engine, "add_customer", {"name": name}, owner, conversation_id=str(uuid.uuid4()))
        assert (refused["kind"], refused["code"]) == ("refusal", "credential_refused"), refused
        assert refused["text"] == credentials.CREDENTIAL_REFUSED
        assert name not in str(refused)
    with pytest.raises(Refusal) as caught:
        credentials.refuse({"name": "password: x"})
    assert caught.value.code == "credential_refused"
    assert customers() == before
    card = door.act(engine, "add_customer", {"name": "Santa Gifts Ltd"}, owner, conversation_id=str(uuid.uuid4()))
    assert card["kind"] == "card", card


@pytest.mark.parametrize(("label", "words", "make"), SAMPLES, ids=[f"{s[0]}-{i}" for i, s in enumerate(SAMPLES)])
def test_a_hit_gives_only_the_label_never_the_value(label, words, make):
    sample = make()
    secret_part = sample[-10:]
    text = f"please keep {sample} for the bank"
    found = (credentials.check_typed(text), credentials.check(text), credentials.kind(label))
    assert found == (label, label, words)
    scrubbed = credentials.scrub(text)
    assert scrubbed.endswith(credentials.WITHHELD) and label in scrubbed.split()
    for said in (*found, scrubbed, credentials.CREDENTIAL_REFUSED):
        assert secret_part not in said and "please" not in said and "bank" not in said
    with pytest.raises(Refusal) as caught:
        credentials.refuse([text])
    assert secret_part not in str(caught.value) and secret_part not in repr(caught.value.__dict__)


@pytest.mark.parametrize("inner_stripe", [False, True], ids=["underscore-regression-guard", "embedded-stripe"])
def test_feedback_export_masks_the_complete_legacy_openai_key(engine, inner_stripe):
    """The single underscore guards against an earlier regression. The embedded Stripe match must also be masked whole."""
    import json

    from erpclaw_core.common import company_ctx, new_id, now
    from tests.test_feedback_scan import _file_text, _post

    owner = door.person(engine)
    _post(engine, "consent_feedback", {}, owner)
    suffix = _random(ALNUM, 40)
    middle = "_sk_live_" + _random(ALNUM, 24) if inner_stripe else ""
    sample = "sk-" + _random(ALNUM, 24) + middle + "_" + suffix
    with engine.begin() as conn:
        ctx = company_ctx(conn)
        consent = conn.execute(select(m.feedback_consent.c.id).where(m.feedback_consent.c.status == "live")).scalar_one()
        conn.execute(m.feedback_answer.insert().values(id=new_id(), company_id=ctx.company_id, consent_id=consent,
                     answered_on=ctx.today, answer=f"Stored answer: {sample}.", created_at=now()))
    _post(engine, "give_feedback", {"answer": "Thanks."}, owner)
    text = _file_text(engine)
    assert suffix not in text
    exported = json.loads(text)
    assert exported["answers"][0]["answer"] == "Stored answer: [key]."
    assert exported["masked"]["key"] == 1
