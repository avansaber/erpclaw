"""Saved changes and feedback share the same checks for provider key shapes."""
import secrets

import pytest

from erpclaw_core import credentials, door, feedback
from erpclaw_core.common import company_ctx


@pytest.mark.parametrize(("prefix", "body", "label"), [
    ("AIza", "aB9-_" * 7, "google_api_key"),
    ("AQ.", "Ab" + "aB9-_" * 9 + "cdE", "google_api_key"),
    ("xai-", "A1b2C_d4" * 10, "xai_api_key"),
    ("sk-proj-", "A1b2C3d4" * 4, "openai_key"),
    ("sk-or-v1-", "abcdef0123456789" * 4, "openrouter_key"),
], ids=["google-standard", "google-auth", "xai", "openai-guard", "openrouter-guard"])
def test_bare_provider_key_is_refused_and_scrubbed(engine, prefix, body, label):
    """Test 3 puts a synthetic token between ordinary words and then shortens it."""
    owner = door.person(engine)
    expense = {"account": "Office Supplies", "amount": "12.50"}
    key = prefix + body
    wrappers = ["({})"]
    if label in {"google_api_key", "xai_api_key"}:
        wrappers.extend(["_{}_", "**{}**", "__{}__"])
    for wrapper in wrappers:
        note = f"Please file this note {wrapper.format(key)}, with the latest invoice."
        refused = door.act(engine, "record_expense", {**expense, "note": note}, owner)
        assert refused["kind"] == "refusal" and refused["code"] == "credential_refused"
        assert key not in str(refused)
        with engine.connect() as conn:
            masked, counts = feedback.scan(company_ctx(conn), note)
        assert key not in masked and counts["key"] == 1
        assert credentials.scrub(note) == f"{label} {credentials.WITHHELD}"
    shorter = body[:-1] if label in {"google_api_key", "xai_api_key"} else body[:4]
    ordinary = f"Please file this note ({prefix + shorter}), with the latest invoice."
    card = door.act(engine, "record_expense", {**expense, "note": ordinary}, owner)
    assert card["kind"] == "card"
    assert door.approve(engine, card["card_id"], card["digest"], owner)["kind"] == "posted"
    assert credentials.scrub(ordinary) == ordinary


@pytest.mark.parametrize(("prefix", "length", "label"), [
    ("AQ.", 50, "google_api_key"),
    ("xai-", 80, "xai_api_key"),
], ids=["google-auth", "xai"])
def test_a_minimum_length_shape_has_no_end_bound(engine, prefix, length, label):
    """A full key stays caught when a hyphen or more characters follow it; one character short is ordinary text."""
    key = prefix + ("A1b2C3d4" * 11)[:length]
    for tail in ("-", "-old", "X", "7", "X" * 40):
        note = f"The note contained {key + tail} in passing."
        assert credentials.check(note) == label, tail
        assert credentials.check_typed(note) == label, tail
        with engine.connect() as conn:
            masked, counts = feedback.scan(company_ctx(conn), note)
        assert key not in masked and counts["key"] == 1, tail
    short = f"The note contained {key[:-1]} in passing."
    assert credentials.check(short) is None and credentials.check_typed(short) is None


def test_generic_credential_checks_still_apply():
    token = secrets.token_hex(16)
    assert credentials.check({"api_key": token}) == "password_assignment"
    assert credentials.scrub(f"Bearer {token}") == f"bearer_token {credentials.WITHHELD}"
    ordinary = "The bearer of this invoice can read the AQ.QuarterlyReconciliation report."
    assert credentials.check(ordinary) is None
    assert credentials.scrub(ordinary) == ordinary
