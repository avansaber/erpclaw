"""A secret that starts on a later line, a repeated JSON name, a bad log line, and a token shaped like a key."""
from __future__ import annotations

import base64
import json
import logging
import secrets
import traceback
from datetime import timedelta

import pytest
from sqlalchemy import select, update

from erpclaw_books_server import cards, settings, signin
from erpclaw_core import administration, credentials, door, models as m
from erpclaw_core.common import Refusal
from erpclaw_core.plugins import REGISTRY

SHAPE = "".join(("sk-", "example" * 4))
#: 43 characters, as a random token has, and shaped like a key.
TOKEN_SHAPE = "".join(("sk-", "a" * 40))
# Made-up values of sign-in headers, each joined at run time.
NAME_AND_PASS = "".join(("dXNlcjpw", "YXNz"))
BASIC_VALUE = "".join((NAME_AND_PASS, "d29yZDEyMw=="))
HEX_VALUE = "".join(("01234567", "89abcdef"))
# The two parts of a made-up secret, each joined at run time.
HEAD = "".join(("qui", "et"))
TAIL = "".join(("mea", "dow"))


def _warn_on_preview(monkeypatch, name, warning):
    contract = REGISTRY.contracts[name]
    preview = contract.preview

    def made_with_warning(ctx, inp):
        made = preview(ctx, inp)
        warning(made)
        return made

    monkeypatch.setattr(contract, "preview", made_with_warning)


# Each case: a note whose secret starts below the line that names it, and the words that must be gone.
BELOW = {
    "scheme": ("use Authorization: Basic\ndXNlcjpwYXNzd29yZDEyMw== for the feed", ["dXNlcjpw"]),
    "block": ("password: |\n  quiet meadow", ["quiet meadow"]),
    "folded": ("password: >-\n  quiet meadow", ["quiet meadow"]),
    "bracket": ('{"secret": [\n "tin owl",\n "red fox"]}', ["tin owl", "red fox"]),
    "open_list": ('secret: ["tin owl",\n "red fox"]', ["tin owl", "red fox"]),
    "heredoc": ("password: <<EOF\nquiet meadow\nEOF", ["quiet meadow"]),
    "quoted_heredoc": ("password = <<-'END'\nquiet meadow\nEND", ["quiet meadow"]),
    "block_comment": ("password: | # for the feed\n  quiet meadow", ["quiet meadow"]),
    "backslash": ("password: quiet \\\n  meadow", ["quiet", "meadow"]),
    "quoted_scheme": (f'Authorization: "Basic"\n{BASIC_VALUE}', ["dXNlcjpw"]),
    "single_quoted_scheme": (f"Authorization: 'Bearer'\n{BASIC_VALUE}", ["dXNlcjpw"]),
    "triple_quote": ('Legacy password: """quiet meadow"""', ["quiet", "meadow"]),
    "triple_quote_lines": ('password: """quiet\nmeadow"""', ["quiet", "meadow"]),
    "single_triple_quote_lines": ("password = '''quiet\nmeadow'''", ["quiet", "meadow"]),
    "escaped_triple_quote": ('password: \\"\\"\\"quiet meadow\\"\\"\\"', ["quiet", "meadow"]),
    "prefixed_triple_quote": ('password = r"""quiet\nmeadow"""', ["quiet", "meadow"]),
    "doubled_quote": ("password: 'quiet''meadow'", ["quiet", "meadow"]),
    "quoted_scheme_and_value": (f'Authorization: "Basic" {BASIC_VALUE}', ["dXNlcjpw"]),
    "quoted_token_and_value": (f'Authorization: "Token" {HEX_VALUE}', ["0123456789"]),
    "quoted_scheme_and_quoted_value": ('Authorization: "Bearer" "quiet-meadow-token"', ["quiet-meadow"]),
    "quoted_scheme_comma_value": (f"authorization = 'SharedKey', {HEX_VALUE}", ["0123456789"]),
    "here_document_digit": ("password = <<1EOF\nquiet meadow\n1EOF", ["quiet meadow"]),
    "block_dash_comment": ("password: | - # c\n  quiet meadow", ["quiet meadow"]),
    "block_tag": ("password: !!str |\n  quiet meadow", ["quiet meadow"]),
    "block_anchor": ("password: &a |\n  quiet meadow", ["quiet meadow"]),
    "tag_alone": ("password: !!str\n  quiet meadow", ["quiet meadow"]),
    # A quoted value followed by more.
    "joined_by_plus": (f'password: "{HEAD}" + "{TAIL}"', [TAIL]),
    "joined_by_space": (f'password: "{HEAD}" "{TAIL}"', [TAIL]),
    "joined_by_other_quote": (f"""password: "{HEAD}" '{TAIL}'""", [TAIL]),
    "joined_touching_quote": (f"""password: "{HEAD}"'{TAIL}'""", [TAIL]),
    "joined_touching_word": (f'password: "{HEAD}"{TAIL}', [TAIL]),
    "joined_by_dot": (f'password = "{HEAD}" . "{TAIL}"', [TAIL]),
    "joined_by_touching_dot": (f'password = "{HEAD}"."{TAIL}"', [TAIL]),
    "joined_by_ampersand": (f'password = "{HEAD}" & "{TAIL}"', [TAIL]),
    "joined_by_bars": (f"password = '{HEAD}' || '{TAIL}'", [TAIL]),
    "joined_by_percent": (f'password = "{HEAD}-%s" % "{TAIL}"', [TAIL]),
    # The appended string starts with no letter, so it does not read as the mark of a here-document.
    "joined_by_shift": (f'password = "{HEAD}" << "-{TAIL}"', [TAIL]),
    "joined_by_two_dots": (f'password = "{HEAD}".."{TAIL}"', [TAIL]),
    "joined_touching_variable": (f'password="{HEAD}"${{{TAIL}}}', [TAIL]),
    "joined_prefixed_string": (f'password = "{HEAD}" r"{TAIL}"', [TAIL]),
    "joined_escaped": (f'password: \\"{HEAD}\\" + \\"{TAIL}\\"', [TAIL]),
    "joined_on_the_next_line": (f'password = "{HEAD}"\n    + "{TAIL}"', [TAIL]),
    "header_joined_by_plus": (f'Authorization: "{HEAD} red" + "{TAIL}"', [TAIL]),
    "header_joined_by_space": (f'Authorization: "{HEAD} red" "{TAIL}"', [TAIL]),
    "header_scheme_then_joined": (f'Authorization: Bearer "{HEAD}" + "{TAIL}"', [TAIL]),
    # An authorization's scheme with the value on the next line.
    "quoted_scheme_semicolon": (f'Authorization: "Basic";\n{BASIC_VALUE}', ["dXNlcjpw"]),
    "unlisted_scheme": (f"Authorization: SharedKey\n{HEX_VALUE}", ["0123456789"]),
    "quoted_unlisted_scheme": (f'Authorization: "SharedKey";\n{HEX_VALUE}', ["0123456789"]),
    "unlisted_scheme_blank_line": (f"Authorization: SharedKey:\r\n\r\n{HEX_VALUE}", ["0123456789"]),
    # A tag or an anchor, with the value below.
    "anchor_with_dash": (f"password: &a-b\n  {HEAD} {TAIL}", [TAIL]),
    "local_tag": (f"password: !local\n  {HEAD} {TAIL}", [TAIL]),
    "tag_and_anchor": (f"password: !local &a-b # for the feed\n  {HEAD} {TAIL}", [TAIL]),
    "verbatim_tag": (f"password: !<tag:yaml.org,2002:str>\n  {HEAD} {TAIL}", [TAIL]),
    # PowerShell and backtick strings over several lines.
    "here_string": (f'$password = @"\n{HEAD} {TAIL}\n"@', [TAIL]),
    "here_string_after_scheme": (f'Authorization: Bearer @"\n{HEAD} {TAIL}\n"@', [TAIL]),
    "single_here_string": (f"$password = @'\n{HEAD} {TAIL}\n'@", [TAIL]),
    "verbatim_string": (f'password = @"{HEAD}\n{TAIL}"', [TAIL]),
    "interpolated_verbatim_string": (f'password = @$"{HEAD}\n{TAIL}"', [TAIL]),
    "array_below": (f'$password = @(\n  "{HEAD}"\n  "{TAIL}"\n)', [TAIL]),
    "backtick_string": (f"password = `{HEAD}\n{TAIL}`", [TAIL]),
    "backtick_string_tagged": (f"password: String.raw`{HEAD}\n{TAIL}`", [TAIL]),
    "backtick_carries_on": (f"$password = {HEAD} `\n  {TAIL}", [TAIL]),
    "backtick_escaped_quote": (f'$password = "{HEAD} `" {TAIL}"', [TAIL]),
}

# Each case: words the name rule reads, whose secret ends where it can be seen to end; the rest is kept.
ENDS_HERE = {
    "quoted": ('the password: "quiet" was typed', "the  was typed"),
    "empty": ('password: "" was typed', " was typed"),
    "quoted_header": (f'Authorization: "Basic {NAME_AND_PASS}" was refused', " was refused"),
    "header_in_braces": ('see {"Authorization": "Bearer quiet-meadow"}', "see {}"),
    "tagged_password": ("password: !quiet&meadow", ""),
    "quoted_then_dash": (f'password: "{HEAD}" - typed twice', " - typed twice"),
    "quoted_then_sentence": (f'the password: "{HEAD}". Then we left.', "the . Then we left."),
    "quoted_in_bold": (f'**password: "{HEAD}"**', "****"),
    "quoted_in_quotes": (f"""she wrote 'password: "{HEAD}" '""", "she wrote  '"),
    "quoted_in_markup": (f'<p>password: "{HEAD}"</p>', "<p></p>"),
    "quoted_in_table": (f'| password: "{HEAD}" | the feed |', "|  | the feed |"),
    "quoted_then_name": (f'{{"password": "{HEAD}", "user": "alder"}}', '{, "user": "alder"}'),
    "quoted_then_next_line": (f'password: "{HEAD}"\n"alder" is the user', '\n"alder" is the user'),
    "backticked": (f"password: `{HEAD}`\nthen save", "\nthen save"),
    "header_alone": ("Authorization: SharedKey", ""),
    "header_of_two_words": (f"Authorization: SharedKey {HEX_VALUE}\nthen save", "\nthen save"),
}


@pytest.mark.parametrize("case", ENDS_HERE)
def test_a_secret_whose_end_is_seen_leaves_the_rest(case):
    written, kept = ENDS_HERE[case]
    assert credentials.strip_key(written) == kept


@pytest.mark.parametrize("words", [
    'The guide quotes """quiet meadow""" as the motto.',
    'Use "Basic" or "Token" sign-in for the feed.',
    "The password was changed; see note | 2 and the <<1st>> page.",
    "Authorization is needed for the 'Basic' plan & the !!new!! one.",
    'The sign read "quiet" + "meadow", or "quiet" "meadow" to some.',
    "Ask about SharedKey\nand then go home.",
    "Authorization was given\non Monday.",
    "Tag it !local or &a-b\nbelow the heading.",
    'A here-string opens with @"\nand closes with "@ on its own line.',
    "Press ` first,\nthen close it.",
    "The secret of a good password is its length.\n+ one more point",
])
def test_ordinary_words_that_no_rule_names_still_pass(words):
    assert credentials.check(words) is None and credentials.shown_text(words, "field 1") == words


@pytest.mark.parametrize("case", BELOW)
def test_a_secret_that_starts_below_its_line_is_withheld(engine, case):
    written, gone = BELOW[case]
    owner = door.person(engine)
    card = door.act(engine, "add_customer", {"name": "Alder Trading"}, owner)
    assert card["kind"] == "card", card
    assert door.decline(engine, card["card_id"], owner, written)["kind"] == "declined"
    where = m.approval.c.id == card["card_id"]
    with engine.begin() as conn:
        stored = conn.scalar(select(m.approval.c.decision_json).where(where))
        assert json.loads(stored)["note"].startswith("Withheld (field ")
        assert not any(word in stored for word in gone)
        conn.execute(m.approval.update().where(where)
                     .values(decision_json=json.dumps({"status": "declined", "text": written})))
    replay = door.approve(engine, card["card_id"], card["digest"], owner)
    assert replay["text"].startswith("Withheld (field "), replay
    assert not any(word in json.dumps(replay) for word in gone)


@pytest.mark.parametrize("held", [
    f'{{"a":"{SHAPE}","a":"x"}}',
    '{"a":"s\\u006b-' + "example" * 4 + '","a":"x"}',  # the dropped value, its key written escaped
    '{"api_key":"v","api_key":""}',
    f'use {{"a":"{SHAPE}","a":"x"}}',
])
def test_every_pair_of_a_repeated_name_is_read(engine, monkeypatch, held):
    assert credentials.check(held)
    assert credentials.screen({"memo": held}) == {"memo": "Withheld (field 1)."}
    _warn_on_preview(monkeypatch, "add_customer", lambda made: made.card.warnings.append(held))
    refused = door.act(engine, "add_customer", {"name": "Birch Trading"}, door.person(engine))
    assert refused["kind"] == "refusal" and refused["code"] == "credential_refused", refused
    assert held not in json.dumps(refused)
    with engine.connect() as conn:
        assert conn.execute(select(m.approval.c.id)).all() == []


def test_a_card_is_judged_the_same_when_proposed_and_when_approved(engine, monkeypatch):
    """A card value that is itself compact JSON is read by its decoded values both times."""
    held = json.dumps({"method": "Bearer cheque", "to": "Acme"}, separators=(",", ":"))
    assert credentials.check(held) and not credentials.holds_key({"warnings": [held]})
    _warn_on_preview(monkeypatch, "add_customer", lambda made: made.card.warnings.append(held))
    owner = door.person(engine)
    card = door.act(engine, "add_customer", {"name": "Cedar Trading"}, owner)
    assert card["kind"] == "card", card
    posted = door.approve(engine, card["card_id"], card["digest"], owner)
    assert posted["kind"] == "posted", posted


class _NoText:
    def __str__(self):
        raise RuntimeError("no text")


def test_a_bad_log_line_does_not_stop_a_door_call(engine, monkeypatch, caplog):
    log = logging.getLogger("a_library_outside_core")

    def bad_lines(made):
        log.warning("%d rows", "x")
        log.warning("%d rows", SHAPE)
        log.warning("%(missing)s", {"held": SHAPE})
        log.warning("counted", extra={"thing": _NoText()})

    _warn_on_preview(monkeypatch, "add_customer", bad_lines)
    owner = door.person(engine)
    with caplog.at_level(logging.WARNING, logger=log.name):
        card = door.act(engine, "add_customer", {"name": "Hazel Trading"}, owner)
        assert card["kind"] == "card", card
        assert door.approve(engine, card["card_id"], card["digest"], owner)["kind"] == "posted"
    lines = [r for r in caplog.records if r.name == log.name]
    assert lines and {r.getMessage() for r in lines} == {credentials.UNFORMATTED_LOG, "counted"}
    assert all("Withheld" in r.thing for r in lines if r.getMessage() == "counted")
    assert SHAPE not in caplog.text


def _first_key_shaped(monkeypatch, module, name, first):
    """The next random value is `first`; the ones after it are real."""
    real, waiting = getattr(module, name), [first]
    monkeypatch.setattr(module, name, lambda *args: waiting.pop() if waiting else real(*args))
    return waiting


def test_a_random_token_shaped_like_a_key_is_made_again(engine, monkeypatch):
    assert len(TOKEN_SHAPE) == 43 and credentials.check(TOKEN_SHAPE)
    owner = door.person(engine)
    card = door.act(engine, "add_customer", {"name": "Maple Trading"}, owner)
    with engine.begin() as conn:
        code = administration.mint_sign_in_code(conn, owner["name"], owner["name"])
    makers = {
        "page": lambda: cards.CardStore().add(card_result=card, preparer=owner, conversation_id=None,
                                              valid_for=timedelta(minutes=10)).page_token,
        "session": lambda: signin.sign_in(engine, owner["name"], code, None),
        "csrf": signin.new_csrf,
        "open": settings.mint_open_token,
    }
    for name, make in makers.items():
        waiting = _first_key_shaped(monkeypatch, secrets, "token_urlsafe", TOKEN_SHAPE)
        token = make()
        assert not waiting and token != TOKEN_SHAPE and len(token) == 43 and not credentials.check(token), name
        monkeypatch.undo()


def test_api_token_and_sign_in_code_shaped_like_a_key_are_made_again(engine, monkeypatch):
    owner = door.person(engine)
    waiting = _first_key_shaped(monkeypatch, secrets, "token_urlsafe", TOKEN_SHAPE)
    with engine.begin() as conn:
        token = administration.issue_token(conn, owner["name"])
    assert not waiting and token != TOKEN_SHAPE and not credentials.check(token)
    shaped = base64.b32decode("AKIA" + "A" * 22 + "======")  # its code begins as a cloud access key does
    assert credentials.check(base64.b32encode(shaped).decode().rstrip("="))
    waiting = _first_key_shaped(monkeypatch, secrets, "token_bytes", shaped)
    with engine.begin() as conn:
        code = administration.mint_sign_in_code(conn, owner["name"], owner["name"])
    assert not waiting and not credentials.check(code)


DEEP_WORDS = "quiet-meadow-41"


def _deep(levels, leaf):
    for _ in range(levels):
        leaf = [leaf]
    return leaf


def _held_in_turn(layers):
    """A list that holds a string that is itself such a list, again and again: each layer is shallow."""
    text = DEEP_WORDS
    for _ in range(layers):
        text = "[" * 200 + json.dumps(text) + "]" * 200
    return text


# Each case: a value the check cannot read whole.
TOO_DEEP = {
    "list": lambda: {"password": _deep(600, DEEP_WORDS)},
    "held": lambda: {"memo": '{"password": ' + "[" * 600 + f'"{DEEP_WORDS}"' + "]" * 600 + "}"},
    "ordinary_name": lambda: {"lines": _deep(600, DEEP_WORDS)},
    "held_in_turn": lambda: {"memo": _held_in_turn(6)},
}


@pytest.mark.parametrize("case", TOO_DEEP)
def test_a_value_too_deep_to_read_is_withheld_or_refused(case):
    value = TOO_DEEP[case]()
    assert credentials.holds_key(value)
    shown = json.dumps(credentials.screen(value))
    assert "Withheld (field 1)." in shown and DEEP_WORDS not in shown
    with pytest.raises(Refusal) as refused:
        credentials.screen(value, reject=True)
    assert refused.value.code == "credential_refused"
    assert DEEP_WORDS not in "".join(traceback.format_exception(refused.value))


def test_a_stored_card_nested_past_the_decoder_is_refused_when_approved(engine):
    """A stored card too deep even to decode is refused, not answered with an error."""
    owner = door.person(engine)
    card = door.act(engine, "add_customer", {"name": "Willow Trading"}, owner)
    assert card["kind"] == "card", card
    where = m.approval.c.id == card["card_id"]
    with engine.begin() as conn:
        stored = conn.scalar(select(m.approval.c.card_json).where(where))
        deep = "[" * 200_000 + f'"{DEEP_WORDS}"' + "]" * 200_000
        conn.execute(update(m.approval).where(where)
                     .values(card_json=f'{stored[:-1]},"password":{deep}}}'))
    refused = door.approve(engine, card["card_id"], card["digest"], owner)
    assert refused["kind"] == "refusal" and refused["code"] == "credential_refused", refused
    assert DEEP_WORDS not in json.dumps(refused)
    again = door.approve(engine, card["card_id"], card["digest"], owner)
    assert again["kind"] != "posted" and DEEP_WORDS not in json.dumps(again), again
    with engine.connect() as conn:
        assert conn.scalar(select(m.party.c.id).where(m.party.c.name == "Willow Trading")) is None


def test_a_deep_list_under_a_key_name_in_a_log_record_is_withheld(caplog):
    credentials.install_log_screen()
    log = logging.getLogger("erpclaw_core.follow_ups")
    with caplog.at_level(logging.WARNING, logger=log.name):
        log.warning("counted", extra={"password": _deep(600, DEEP_WORDS)})
    [record] = [r for r in caplog.records if r.name == log.name]
    assert record.password.startswith("Withheld (") and DEEP_WORDS not in caplog.text


def test_a_stored_card_with_a_deep_list_under_a_key_name_is_refused_when_approved(engine):
    """A stored card that holds such a list is refused at approval, not answered with an error."""
    owner = door.person(engine)
    card = door.act(engine, "add_customer", {"name": "Rowan Trading"}, owner)
    assert card["kind"] == "card", card
    where = m.approval.c.id == card["card_id"]
    with engine.begin() as conn:
        stored = json.loads(conn.scalar(select(m.approval.c.card_json).where(where)))
        stored["password"] = _deep(600, DEEP_WORDS)
        conn.execute(update(m.approval).where(where).values(card_json=json.dumps(stored)))
    refused = door.approve(engine, card["card_id"], card["digest"], owner)
    assert refused["kind"] == "refusal" and refused["code"] == "credential_refused", refused
    assert DEEP_WORDS not in json.dumps(refused)
    with engine.connect() as conn:
        assert conn.scalar(select(m.party.c.id).where(m.party.c.name == "Rowan Trading")) is None
