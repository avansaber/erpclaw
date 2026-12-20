"""The scan that reads the whole feedback file content before any file is made, and the text type that only the
feedback file takes.

Covers tests 5 (the scan takes a key and a customer's name out of a sample, and the file holds neither; each kind
the consent words name goes, and what is in no shape the scan knows stays), 6 (a guard: storing text bytes for any
other document is refused file_type_refused, as before).
"""
from __future__ import annotations

import json
import re

import pytest
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError

from erpclaw_core import administration, credentials, door, feedback, files, models as m, uploads
from erpclaw_core.attachments import carriable
from erpclaw_core.common import Refusal, company_ctx, new_id, now
from test_credentials import ALNUM, SAMPLES, STRIPE_AND_GOOGLE_KEYS, _random, key_formats, key_near_misses
from conftest import IS_SQLITE_RUN

# made up, in the shape of a hosted model provider's key; never a real one
LEAK = "sk-made-up-sample-not-a-real-one"
CUSTOMER = "Wayne Enterprises"  # a customer of the demo books


def _post(engine, action: str, fields: dict, who: dict) -> dict:
    card = door.act(engine, action, fields, who)
    assert card["kind"] == "card", card
    posted = door.approve(engine, card["card_id"], card["digest"], who)
    assert posted["kind"] == "posted", posted
    return posted


def _file_text(engine) -> str:
    with engine.connect() as conn:
        row = conn.execute(select(m.file_object).where(m.file_object.c.voucher_type == "feedback")
                           .order_by(m.file_object.c.created_at.desc(), m.file_object.c.id)).mappings().first()
        return files.get(company_ctx(conn), row["id"]).decode("utf-8")


def test_the_scan_removes_a_key_and_a_customer_name(engine):
    """Test 5: the scan takes a key-shaped value, the value after a credential's name and a customer's name out of a
    sample, and keeps the rest. Through the door, a key never reaches the books (the capture refuses it), and the
    file made from saved feedback holds neither the customer's name nor a key that a stored answer holds."""
    sample = f"I pasted {LEAK} for {CUSTOMER} and the card showed it."
    with engine.connect() as conn:
        masked, counts = feedback.scan(company_ctx(conn), sample)
    assert LEAK not in masked and CUSTOMER not in masked and "wayne" not in masked.lower()
    assert masked == "I pasted [key] for [name] and the card showed it."
    assert (counts["key"], counts["name"]) == (1, 1)
    with engine.connect() as conn:  # a value written after a credential's name goes with the name
        masked_named, named = feedback.scan(company_ctx(conn), 'The old password: "made up 1" still worked.')
    assert (masked_named, named["key"]) == ("The old [key] still worked.", 1)
    with engine.connect() as conn:  # the whole content: every text in it, at any depth
        whole, _ = feedback.scan(company_ctx(conn), {"answers": [{"answer": sample}], "format": "erpclaw-feedback/1"})
    assert whole == {"answers": [{"answer": masked}], "format": "erpclaw-feedback/1"}

    owner = door.person(engine)
    _post(engine, "consent_feedback", {}, owner)
    refused = door.act(engine, "give_feedback", {"answer": f"My key is {LEAK}."}, owner)
    assert refused["kind"] == "refusal" and refused["code"] == "credential_refused", refused

    card = door.act(engine, "give_feedback", {"answer": f"{CUSTOMER} was shown twice on the card."}, owner)
    assert [(r["label"], r["value"]) for r in card["rows"] if r["label"] != "Company"] == [
        ("Feedback", f"{CUSTOMER} was shown twice on the card."), ("In the file", "[name] was shown twice on the card.")]
    door.approve(engine, card["card_id"], card["digest"], owner)
    text = _file_text(engine)
    assert CUSTOMER not in text and "[name] was shown twice on the card." in text

    _post(engine, "add_customer", {"name": "Q"}, owner)
    # an answer row the capture could never write (it refuses keys): the next file still holds no key
    stripe = "sk_live_" + _random(ALNUM, 24)
    with engine.begin() as conn:
        live = conn.execute(select(m.feedback_consent).where(m.feedback_consent.c.status == "live")).mappings().one()
        conn.execute(m.feedback_answer.insert().values(
            id=new_id(), company_id=live["company_id"], consent_id=live["id"],
            answered_on=company_ctx(conn).today, answer=f"Stored before the check: {LEAK}", created_at=now()))
        conn.execute(m.feedback_answer.insert().values(
            id=new_id(), company_id=live["company_id"], consent_id=live["id"],
            answered_on=company_ctx(conn).today, answer=f"I saw {'[x]' * 64} then {stripe} yesterday.", created_at=now()))
        conn.execute(m.feedback_answer.insert().values(
            id=new_id(), company_id=live["company_id"], consent_id=live["id"], answered_on=company_ctx(conn).today,
            answer='Before password="' + '[x]' * 65 + '" after.', created_at=now()))
    _post(engine, "give_feedback", {"answer": "Spoke to Q yesterday."}, owner)
    text = _file_text(engine)
    assert LEAK not in text and stripe not in text and CUSTOMER not in text
    content = json.loads(text)
    assert [a["answer"] for a in content["answers"]] == [
        "[name] was shown twice on the card.", "Stored before the check: [key]", "[key]", "Before [key] after.",
        "Spoke to Q yesterday."]
    assert content["masked"]["key"] == 3 and content["masked"]["name"] == 1

    # each kind the words name goes: the company's name and a supplier's, an item's and a person's as the books hold
    # them, an amount, a mail address, a link, a phone number and an id; what is in no shape it knows stays
    with engine.begin() as conn:
        if IS_SQLITE_RUN:  # file books refuse a second person at creation; seed the name as setup
            conn.execute(m.principal.insert().values(
                id=new_id(), name="Priya Raman", kind="person", disabled=False, grants_version=1,
                token_sha256=None, created_at=now()))
        else:
            administration.add_principal(conn, "Priya Raman", ["view"], [live["company_id"]])
    _post(engine, "add_supplier", {"name": "Lakeside Paper Supply"}, owner)
    sample = ("Stark Manufacturing paid Lakeside Paper Supply $1,250.00 for Copper Wire; Priya Raman wrote to "
              "orders@lakeside.example from https://lakeside.example/order and called +1 415 555 0134 about "
              "0f8fad5b-d9cb-469f-a165-70867728950e. We still owe 40 dollars to the shop at 12 Elm Street.")
    in_file = ("[name] paid [name] [amount] for [name]; [name] wrote to [mail] from [link] and called [phone] about "
               "[id]. We still owe 40 dollars to the shop at 12 Elm Street.")
    card = door.act(engine, "give_feedback", {"answer": sample}, owner)
    assert card["kind"] == "card", card
    assert {r["label"]: r["value"] for r in card["rows"]}["In the file"] == in_file
    door.approve(engine, card["card_id"], card["digest"], owner)
    content = json.loads(_file_text(engine))
    assert content["answers"][-1]["answer"] == in_file
    assert {kind: content["masked"][kind] for kind in ("name", "amount", "mail", "link", "phone", "id")} == {
        "name": 1 + 4, "amount": 1, "mail": 1, "link": 1, "phone": 1, "id": 1}


def _similar_keys_in_prose() -> str:
    ordinary = [word for prefix, _, _ in STRIPE_AND_GOOGLE_KEYS
                for word in key_near_misses(prefix)]
    return "The note named " + " and ".join(ordinary) + " in passing."


def test_feedback_file_masks_keys_from_the_credential_check(engine):
    """Test 2: the next file masks each saved key once and keeps the words around it."""
    formats = {label: key_formats(label) for _, label, _ in STRIPE_AND_GOOGLE_KEYS}
    formats.update(anthropic_key=("({})", "key_{}"), gitlab_token=("({})",), huggingface_token=("({})",))
    samples = [(make(), formats[label]) for label, _, make in SAMPLES if label in formats]
    # Both providers' shapes match this one value in the original answer.
    google = "AIza" + _random(ALNUM, 7) + "-sk_live_" + _random(ALNUM, 19)
    samples.append((google, ("({})",)))
    sentence = "The note contained {} in passing."
    answers = [sentence.format(key_format.format(sample)) for sample, contexts in samples for key_format in contexts]
    masked = [sentence.format(key_format.format("[key]")) for _, contexts in samples for key_format in contexts]
    assigned_prefixes = tuple(prefix for prefix, _, _ in STRIPE_AND_GOOGLE_KEYS)
    for sample, _ in samples:
        if sample.startswith(assigned_prefixes):
            answers.append(f"Please replace api_key={sample} today.")
            masked.append("Please replace [key] today.")
    # An amount initially hides the left key boundary of these two shapes. Replacing it exposes both in one answer.
    beside_amount = f"Totals were $17xai-{_random(ALNUM, 80)} and $29AQ.{_random(ALNUM, 50)} yesterday."
    assert credentials.check(beside_amount) is None
    answers.append(beside_amount)
    masked.append("Totals were [amount][key] and [amount][key] yesterday.")
    # A literal marker in prose is ordinary text. A quoted assignment counts once, even with two keys.
    answers.append(f'Leave [key] here and replace api_key="{samples[0][0]} {samples[-1][0]}" today.')
    masked.append("Leave [key] here and replace [key] today.")
    answers.append("Please replace api_key=[key] today.")
    masked.append("Please replace [key] today.")
    field = json.dumps({"api_key": f'{samples[0][0]} "quoted" {google} tail' + "\\"})
    for assignment, expected in ((field, "{[key]}"), (json.dumps(field), '"{[key]}"')):
        answers.append(f"Before {assignment} after.")
        masked.append(f"Before {expected} after.")
    block = next(make() for label, _, make in SAMPLES if label == "private_key")
    answers.append(f'Before {block}\npassword="inside\n-----END RSA PRIVATE KEY----- after.')
    masked.append("Before [key] after.")
    # A key visible only after decoding still triggers the whole-answer fallback and counts once.
    answers.append(json.dumps({"note": samples[0][0]}).replace("sk_live_", r"\u0073k_live_"))
    masked.append("[key]")
    # Each credential counts even when masking another field would break the JSON.
    stripe = next(make for label, _, make in SAMPLES if label == "stripe_secret_key")
    first, second = stripe(), stripe()
    mixed = json.dumps({"password": "example", "note": first}).replace("sk_live_", r"\u0073k_live_")
    pair = json.dumps({"notes": [first, second]}).replace("sk_live_", r"\u0073k_live_")
    # Compact JSON has no space after an unquoted field value. The following two
    # keys are independent of that field, even in a string inside another object.
    compact = json.dumps({"password": 12, "notes": ["📎" + first, second]}, separators=(",", ":"))
    compact = compact.replace("sk_live_", r"\u0073k_live_")
    nested = json.dumps({"note": compact})
    crowded = json.dumps({"password": "[x]" * 65, "note": first}).replace("sk_live_", r"\u0073k_live_")
    # A later unreadable tail still holds the whole answer and preserves the two known hits.
    expected_hits = len(masked) + 1  # the answer with the two totals contains two separate keys
    for answer, hits in ((mixed, 2), (pair, 2), (compact, 3), (nested, 3), (crowded, 2), (pair + " [x]" * 65, 2)):
        answers.append(answer)
        masked.append("[key]")
        expected_hits += hits
    empty_field = r'{"p\u0061ssword": ""}'
    similar = _similar_keys_in_prose()
    clean = "The waiting list was easy to find."

    owner = door.person(engine)
    _post(engine, "consent_feedback", {}, owner)
    with engine.begin() as conn:
        live = conn.execute(select(m.feedback_consent).where(m.feedback_consent.c.status == "live")).mappings().one()
        today = company_ctx(conn).today
        for answer in [*answers, similar, empty_field]:
            conn.execute(m.feedback_answer.insert().values(
                id=new_id(), company_id=live["company_id"], consent_id=live["id"], answered_on=today,
                answer=answer, created_at=now()))

    _post(engine, "give_feedback", {"answer": clean}, owner)
    read = door.act(engine, "get_feedback_file", {}, owner)
    assert read["kind"] == "read", read
    raw = read["data"]["content"].encode("utf-8")
    content = json.loads(raw)
    assert [row["answer"] for row in content["answers"]] == [*masked, similar, empty_field, clean]
    assert all(sample.encode("utf-8") not in raw for sample, _ in samples)
    assert all(key.removeprefix("sk_live_").encode() not in raw for key in (first, second))
    assert content["masked"]["key"] == expected_hits
    assert content["masked"]["amount"] == 2


# A made-up key block's two marks, each joined from two parts so that no line of this file holds a whole mark.
KEY_BEGIN = ("-----BEGIN "
             "PRIVATE KEY-----")
KEY_END = ("-----END "
           "PRIVATE KEY-----")


@pytest.mark.parametrize(("answer", "masked"), [
    # The first value ends in a backslash, so its closing quote reads as escaped and it runs into the next name.
    ('Use password="C:\\pw\\" token="HUNTERAA SWORDBB" today.', "Use [key] today."),
    ("Use password='C:\\pw\\' token='HUNTERAA SWORDBB' today.", "Use [key] today."),
    ('Use password="C:\\a\\" secret="C:\\b\\" token="HUNTERAA SWORDBB" today.', "Use [key] today."),
    # A name inside a private-key block still belongs to the block and takes nothing after it.
    (f'Use {KEY_BEGIN}\ntoken="x\n{KEY_END} today "as said".',
     'Use [key] today "as said".'),
], ids=["double-quotes", "single-quotes", "three-names", "private-key-block"])
def test_a_name_inside_a_quoted_value_extends_the_mask(engine, answer, masked):
    with engine.connect() as conn:
        assert feedback.scan(company_ctx(conn), answer) == (masked, {**dict.fromkeys(feedback.MASKS, 0), "key": 1})


def test_feedback_scan_uses_the_shared_credential_shapes(engine, monkeypatch):
    """Test 3: adding one shape to the credential check also makes the feedback scan mask it once."""
    sample = "The note contained paper-kite-demo in passing."
    monkeypatch.setattr(credentials, "CREDENTIAL_SHAPES", [
        *credentials.CREDENTIAL_SHAPES, ("paper_kite", re.compile(r"\bpaper-kite-demo\b")),
    ])
    assert credentials.check(sample) == "paper_kite"
    with engine.connect() as conn:
        masked, counts = feedback.scan(company_ctx(conn), sample)
    assert (masked, counts["key"]) == ("The note contained [key] in passing.", 1)


def test_feedback_refuses_stripe_and_google_keys(engine):
    """Test 4: refusing a feedback answer leaves both the saved answers and the feedback file intact."""
    owner = door.person(engine)
    _post(engine, "consent_feedback", {}, owner)
    _post(engine, "give_feedback", {"answer": "The waiting list was easy to find."}, owner)

    def saved():
        with engine.connect() as conn:
            answer_ids = conn.execute(select(m.feedback_answer.c.id)).scalars().all()
            file_ids = conn.execute(select(m.file_object.c.id).where(
                m.file_object.c.voucher_type == "feedback")).scalars().all()
        return set(answer_ids), set(file_ids), _file_text(engine)

    before = saved()
    for prefix, label, length in STRIPE_AND_GOOGLE_KEYS:
        sample = prefix + _random(ALNUM, length)
        for key_format in key_formats(label):
            answer = f"The note contained {key_format.format(sample)} in passing."
            refused = door.act(engine, "give_feedback", {"answer": answer}, owner)
            assert (refused["kind"], refused.get("code")) == ("refusal", "credential_refused"), (label, key_format)
            assert refused["text"] == credentials.CREDENTIAL_REFUSED
            assert sample not in str(refused)
            assert saved() == before

    similar = _similar_keys_in_prose()
    card = door.act(engine, "give_feedback", {"answer": similar}, owner)
    assert card["kind"] == "card"
    assert {row["label"]: row["value"] for row in card["rows"]}["In the file"] == similar


def test_attachments_still_refuse_text(engine):
    """Test 6 (a guard): text bytes for any other document are refused file_type_refused, by the file store, by the
    upload that attachments take, and by the database; the feedback file's type is not an attachment type."""
    with engine.begin() as conn:
        ctx = company_ctx(conn)
        for media_type, data in (("text/plain", b"plain words for an invoice"),
                                 ("application/json", b'{"answer": "for an invoice"}')):
            with pytest.raises(Refusal) as refused:
                files.put(ctx, data, media_type, ("sales_invoice", new_id()))
            assert refused.value.code == "file_type_refused"
        with pytest.raises(Refusal) as refused:
            uploads.hold(ctx, "owner", "notes.txt", b"plain words for an invoice")
        assert refused.value.code == "file_type_refused"
    assert "application/json" not in files.MEDIA_TYPES and "text/plain" not in files.MEDIA_TYPES
    assert not carriable("application/json") and not carriable("text/plain")
    with pytest.raises(IntegrityError):
        with engine.begin() as conn:
            conn.execute(m.file_object.insert().values(
                id=new_id(), company_id=company_ctx(conn).company_id, sha256="0" * 64, size=10,
                media_type="application/json", voucher_type="sales_invoice", voucher_id=new_id(), created_at=now()))
