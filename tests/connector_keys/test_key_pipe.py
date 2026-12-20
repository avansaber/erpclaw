"""The key pipe: the keys document through prepare and main, and every refusal."""
from __future__ import annotations

import json
import logging
import os
import threading

import pytest

from erpclaw_books_server import app as app_mod
from erpclaw_books_server.settings import StartupRefused
from erpclaw_core import connector_keys

from keys_support import clean_books_env, key_entry, keys_document, pipe_document, plant_connectors

NOT_VALID = "The connector keys are not a valid connector-keys-v1 document."
NOT_READABLE = "The connector keys cannot be read."
NO_KEYS_ON_CHECK = "A check takes no connector keys."

STRIPE = key_entry("payments", "stripe_restricted_key", "sk-live-restricted-key")
PAYPAL_ID = key_entry("payments", "paypal_client_id", "paypal-client-id")
PAYPAL_SECRET = key_entry("payments", "paypal_client_secret", "paypal-client-secret")
SIMPLEFIN = key_entry("bank_feeds", "simplefin_access_url", "https://bridge.simplefin.org/access/abc")


@pytest.fixture(autouse=True)
def _clean_keys():
    connector_keys.clear()
    yield
    connector_keys.clear()


@pytest.fixture(autouse=True)
def _connectors(monkeypatch):
    plant_connectors(monkeypatch)


def _start_with(monkeypatch, engine):
    clean_books_env(monkeypatch)
    monkeypatch.setattr(app_mod.db, "make_engine", lambda *args, **kwargs: engine)


def _books_stay_shut(monkeypatch):
    def _bomb(*args, **kwargs):
        raise AssertionError("the books must not open on a refused document")

    clean_books_env(monkeypatch)
    monkeypatch.setattr(app_mod.db, "make_engine", _bomb)


def _assert_closed(fd: int) -> None:
    with pytest.raises(OSError):
        os.fstat(fd)


def test_prepare_reads_the_keys_and_closes_the_descriptor(engine, monkeypatch):
    _start_with(monkeypatch, engine)
    fd = pipe_document(keys_document(STRIPE, PAYPAL_ID, PAYPAL_SECRET, SIMPLEFIN))
    app_mod.prepare(for_start=True, connector_keys_fd=fd)
    _assert_closed(fd)
    assert connector_keys._get("payments", "stripe_restricted_key")._value == "sk-live-restricted-key"
    assert connector_keys._get("payments", "paypal_client_id")._value == "paypal-client-id"
    assert connector_keys._get("payments", "paypal_client_secret")._value == "paypal-client-secret"
    assert connector_keys._get("bank_feeds", "simplefin_access_url")._value == \
        "https://bridge.simplefin.org/access/abc"
    assert connector_keys.given("payments") == {"stripe_restricted_key", "paypal_client_id",
                                                "paypal_client_secret"}
    assert connector_keys.given("bank_feeds") == {"simplefin_access_url"}
    assert connector_keys._get("payments", "missing_key") is None
    assert connector_keys.given("exchange_rates") == set()


def test_prepare_with_an_empty_keys_list_is_valid(engine, monkeypatch):
    _start_with(monkeypatch, engine)
    fd = pipe_document(keys_document())
    app_mod.prepare(for_start=True, connector_keys_fd=fd)
    _assert_closed(fd)
    assert connector_keys.given("payments") == set()
    assert connector_keys._get("payments", "stripe_restricted_key") is None


def test_prepare_replaces_the_whole_set(engine, monkeypatch):
    from erpclaw_core.secrets import SecretValue

    _start_with(monkeypatch, engine)
    connector_keys.install({("payments", "stripe_restricted_key"): SecretValue("old")})
    fd = pipe_document(keys_document(SIMPLEFIN))
    app_mod.prepare(for_start=True, connector_keys_fd=fd)
    assert connector_keys._get("payments", "stripe_restricted_key") is None
    assert connector_keys._get("bank_feeds", "simplefin_access_url")._value == \
        "https://bridge.simplefin.org/access/abc"


def test_prepare_without_a_descriptor_keeps_today_start(engine, monkeypatch):
    _start_with(monkeypatch, engine)
    built = app_mod.prepare(for_start=True)
    assert built.settings.open_page is False
    assert connector_keys.given("payments") == set()


def _invalid_documents():
    base = {"connectorId": "payments", "keyName": "stripe_restricted_key", "value": "sk-test"}
    return [
        ("not_json", b"this is not json"),
        ("empty_read", b""),
        ("not_a_document", b"[1, 2]"),
        ("bad_encoding", b"\xff\xfe\x00not utf-8"),
        ("another_version", json.dumps({"version": "connector-keys-v2", "keys": []}).encode()),
        ("missing_keys", json.dumps({"version": "connector-keys-v1"}).encode()),
        ("missing_version", json.dumps({"keys": []}).encode()),
        ("extra_field", json.dumps({"version": "connector-keys-v1", "keys": [], "extra": 1}).encode()),
        ("keys_not_a_list", json.dumps({"version": "connector-keys-v1", "keys": {}}).encode()),
        ("entry_not_an_object", json.dumps({"version": "connector-keys-v1", "keys": ["x"]}).encode()),
        ("entry_missing_field", json.dumps({"version": "connector-keys-v1", "keys": [
            {"connectorId": "payments", "keyName": "stripe_restricted_key"}]}).encode()),
        ("entry_extra_field", json.dumps({"version": "connector-keys-v1", "keys": [
            {**base, "extra": 1}]}).encode()),
        ("number_for_a_value", json.dumps({"version": "connector-keys-v1", "keys": [
            {**base, "value": 5}]}).encode()),
        ("number_for_a_name", json.dumps({"version": "connector-keys-v1", "keys": [
            {**base, "keyName": 5}]}).encode()),
        ("empty_value", json.dumps({"version": "connector-keys-v1", "keys": [
            {**base, "value": ""}]}).encode()),
        ("value_too_long", json.dumps({"version": "connector-keys-v1", "keys": [
            {**base, "value": "x" * 4097}]}).encode()),
        ("pair_twice", json.dumps({"version": "connector-keys-v1", "keys": [base, dict(base)]}).encode()),
    ]


@pytest.mark.parametrize("case,payload", [pytest.param(c, p, id=c) for c, p in _invalid_documents()])
def test_prepare_refuses_an_invalid_document_with_the_one_line(monkeypatch, case, payload):
    _books_stay_shut(monkeypatch)
    fd = pipe_document(payload)
    with pytest.raises(StartupRefused) as caught:
        app_mod.prepare(for_start=True, connector_keys_fd=fd)
    assert str(caught.value) == NOT_VALID
    assert caught.value.__cause__ is None and caught.value.__suppress_context__ is True
    _assert_closed(fd)
    assert connector_keys.given("payments") == set()
    assert connector_keys.given("bank_feeds") == set()


def test_prepare_refuses_a_document_over_256_kib(monkeypatch):
    _books_stay_shut(monkeypatch)
    payload = keys_document(key_entry("payments", "stripe_restricted_key", "x" * (257 * 1024)))
    assert len(payload) > 256 * 1024
    read_fd, write_fd = os.pipe()
    failures = []

    def _write():
        try:
            view = memoryview(payload)
            while view:
                written = os.write(write_fd, view)
                view = view[written:]
        except OSError as exc:  # the start closes the read end on its refusal
            failures.append(exc)
        finally:
            try:
                os.close(write_fd)
            except OSError:
                pass

    writer = threading.Thread(target=_write)
    writer.start()
    try:
        with pytest.raises(StartupRefused) as caught:
            app_mod.prepare(for_start=True, connector_keys_fd=read_fd)
    finally:
        writer.join(timeout=30)
    assert not writer.is_alive()
    assert str(caught.value) == NOT_VALID
    assert caught.value.__cause__ is None and caught.value.__suppress_context__ is True
    _assert_closed(read_fd)
    assert connector_keys.given("payments") == set()


def test_check_with_a_descriptor_refuses_and_reads_nothing(monkeypatch):
    _books_stay_shut(monkeypatch)
    payload = keys_document(STRIPE)
    fd = pipe_document(payload)
    with pytest.raises(StartupRefused) as caught:
        app_mod.prepare(for_start=False, connector_keys_fd=fd)
    assert str(caught.value) == NO_KEYS_ON_CHECK
    assert caught.value.__cause__ is None and caught.value.__context__ is None
    assert os.read(fd, 65536) == payload  # the pipe still holds its bytes
    os.close(fd)
    assert connector_keys.given("payments") == set()


@pytest.mark.parametrize("fd", [0, 1, 2])
def test_descriptors_below_3_are_refused(monkeypatch, fd):
    _books_stay_shut(monkeypatch)
    with pytest.raises(StartupRefused) as caught:
        app_mod.prepare(for_start=True, connector_keys_fd=fd)
    assert str(caught.value) == NOT_READABLE
    assert caught.value.__cause__ is None and caught.value.__suppress_context__ is True
    assert connector_keys.given("payments") == set()


def test_closed_descriptor_is_refused(monkeypatch):
    _books_stay_shut(monkeypatch)
    fd, gone = os.pipe()
    os.close(fd)
    os.close(gone)
    with pytest.raises(StartupRefused) as caught:
        app_mod.prepare(for_start=True, connector_keys_fd=fd)
    assert str(caught.value) == NOT_READABLE
    assert caught.value.__cause__ is None and caught.value.__suppress_context__ is True
    assert connector_keys.given("payments") == set()


def test_undeclared_pairs_are_dropped_with_a_warning(engine, monkeypatch, caplog):
    _start_with(monkeypatch, engine)
    payload = keys_document(STRIPE,
                            key_entry("payments", "future_key", "must-not-be-kept"),
                            key_entry("unknown_connector", "some_key", "must-not-be-kept"))
    fd = pipe_document(payload)
    with caplog.at_level(logging.WARNING, logger="erpclaw_core.connector_keys"):
        app_mod.prepare(for_start=True, connector_keys_fd=fd)
    assert connector_keys._get("payments", "stripe_restricted_key")._value == "sk-live-restricted-key"
    assert connector_keys._get("payments", "future_key") is None
    assert connector_keys._get("unknown_connector", "some_key") is None
    warnings = [r for r in caplog.records if r.name == "erpclaw_core.connector_keys"
                and r.levelno == logging.WARNING]
    assert len(warnings) == 2
    assert "payments" in warnings[0].getMessage() and "future_key" in warnings[0].getMessage()
    assert "unknown_connector" in warnings[1].getMessage() and "some_key" in warnings[1].getMessage()
    assert "must-not-be-kept" not in caplog.text


def test_main_starts_with_keys(engine, monkeypatch):
    _start_with(monkeypatch, engine)
    monkeypatch.setattr(app_mod.uvicorn, "run", lambda *args, **kwargs: None)
    fd = pipe_document(keys_document(STRIPE))
    assert app_mod.main(["--connector-keys-fd", str(fd)]) == 0
    _assert_closed(fd)
    assert connector_keys._get("payments", "stripe_restricted_key")._value == "sk-live-restricted-key"


def test_main_check_with_keys_refuses_and_keeps_the_pipe(monkeypatch, capsys):
    _books_stay_shut(monkeypatch)
    payload = keys_document(STRIPE)
    fd = pipe_document(payload)
    assert app_mod.main(["--check", "--connector-keys-fd", str(fd)]) == 2
    out = capsys.readouterr()
    assert out.out == NO_KEYS_ON_CHECK + "\n"
    assert out.err == ""
    assert os.read(fd, 65536) == payload
    os.close(fd)
    assert connector_keys.given("payments") == set()


@pytest.mark.parametrize("argv", [
    ["--connector-keys-fd"],
    ["--connector-keys-fd", "not-a-number"],
    ["--connector-keys-fd", "3.5"],
    ["--unknown-flag"],
    ["--check", "--check"],
    ["--connector-keys-fd", "3", "--connector-keys-fd", "4"],
    ["--print-connectors", "--check"],
    ["--print-connectors", "--connector-keys-fd", "3"],
])
def test_main_usage_errors_print_the_usage_line(argv, capsys):
    assert app_mod.main(argv) == 2
    out = capsys.readouterr()
    assert out.out == ""
    assert out.err == ("usage: erpclaw-books-server [--check] [--apps-dir DIR] [--connector-keys-fd N] "
                       "| --print-connectors | --check-app WHEEL --backup DIR\n")
