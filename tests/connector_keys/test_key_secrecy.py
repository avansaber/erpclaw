"""A key value reaches neither the environment, a log, the books, a card, a refusal nor a traceback."""
from __future__ import annotations

import json
import logging
import os
import secrets as random
import traceback

import pytest
from sqlalchemy import select

from erpclaw_books_server import app as app_mod
from erpclaw_books_server.settings import StartupRefused, one_line
from erpclaw_core import approvals, connector_keys, models as m
from erpclaw_core.plugins import REGISTRY, record_disabled, uninstall_plugin
from erpclaw_core.secrets import SecretValue

from keys_support import (assert_clean, clean_books_env, dump_books, key_entry, keys_document,
                          pipe_document, plant_connectors)


@pytest.fixture
def sentinel():
    return "".join(("boundary", "-", random.token_hex(20), "é"))


@pytest.fixture(autouse=True)
def _clean_keys():
    connector_keys.clear()
    yield
    connector_keys.clear()


@pytest.fixture(autouse=True)
def _connectors(monkeypatch):
    return plant_connectors(monkeypatch)


def test_value_stays_out_of_everywhere_it_must_not_reach(engine, monkeypatch, caplog, capsys, sentinel):
    clean_books_env(monkeypatch)
    monkeypatch.setattr(app_mod.db, "make_engine", lambda *args, **kwargs: engine)
    payload = keys_document(key_entry("payments", "stripe_restricted_key", sentinel),
                            key_entry("bank_feeds", "simplefin_access_url", "https://bridge.example.com/x"))
    fd = pipe_document(payload)
    with caplog.at_level(logging.DEBUG):
        app_mod.prepare(for_start=True, connector_keys_fd=fd)
    assert connector_keys._get("payments", "stripe_restricted_key")._value == sentinel
    assert_clean(sentinel, "".join(os.environ.values()), caplog.text, dump_books(engine),
                 repr(connector_keys._get("payments", "stripe_restricted_key")),
                 str(connector_keys._get("payments", "stripe_restricted_key")))
    out = capsys.readouterr()
    assert_clean(sentinel, out.out, out.err)


def test_value_stays_out_of_the_switch_on_card(engine, monkeypatch, capsys, sentinel, _connectors):
    clean_books_env(monkeypatch)
    with engine.begin() as conn:
        uninstall_plugin(conn, "payments")  # new books install the real connector; the card needs it off
        record_disabled(conn, _connectors.plugins["payments"])
    monkeypatch.setattr(app_mod.db, "make_engine", lambda *args, **kwargs: engine)
    fd = pipe_document(keys_document(key_entry("payments", "stripe_restricted_key", sentinel)))
    app_mod.prepare(for_start=True, connector_keys_fd=fd)
    out = approvals.propose(engine, REGISTRY.contracts["switch_on_plugin"], {"plugin": "payments"})
    assert out.status == "card", (out.status, out.text)
    with engine.connect() as conn:
        saved_card = conn.scalar(select(m.approval.c.card_json).where(m.approval.c.id == out.approval_id))
    card = json.dumps(out.card)
    assert_clean(sentinel, card, saved_card, out.text)
    label = "stripe restricted key (given by the ERPClaw app)"
    assert label in card and label in saved_card
    printed = capsys.readouterr()
    assert_clean(sentinel, printed.out, printed.err)


def test_refused_document_keeps_the_value_out_of_the_refusal_and_its_traceback(sentinel):
    payload = keys_document(key_entry("payments", "stripe_restricted_key", sentinel),
                            key_entry("payments", "stripe_restricted_key", "second"))
    fd = pipe_document(payload)
    with pytest.raises(connector_keys.KeysInvalid) as caught:
        connector_keys.read_keys_from_fd(fd)
    assert str(caught.value) == "The connector keys are not a valid connector-keys-v1 document."
    assert caught.value.__cause__ is None and caught.value.__suppress_context__ is True
    assert_clean(sentinel, str(caught.value), one_line(caught.value), repr(caught.value),
                 "".join(traceback.format_exception(caught.value)))
    assert connector_keys._get("payments", "stripe_restricted_key") is None


def test_broken_document_keeps_its_bytes_out_of_the_refusal_and_its_traceback(sentinel):
    fd = pipe_document(b'{"version": "connector-keys-v1", "keys": [{"oops": "' + sentinel.encode() + b'"')
    with pytest.raises(connector_keys.KeysInvalid) as caught:
        connector_keys.read_keys_from_fd(fd)
    assert_clean(sentinel, str(caught.value), one_line(caught.value),
                 "".join(traceback.format_exception(caught.value)))


def test_secret_value_never_shows_its_contents(sentinel):
    kept = SecretValue(sentinel)
    assert repr(kept) == "SecretValue(<redacted>)"
    assert str(kept) == "SecretValue(<redacted>)"
    assert_clean(sentinel, repr(kept), str(kept))
