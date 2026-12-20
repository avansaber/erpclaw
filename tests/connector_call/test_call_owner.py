"""Only the keyed call reads a key, and only for the app whose code is running.

Two planted connectors, A and B, each with one key and one named host, and each with a read and a change of its own.
Every contract callback and every service call sets the running app; a keyed call that names another app's key is
a fault in the caller and sends nothing. With no running app (a start, a unit test) the call passes as before.
"""
from __future__ import annotations

import base64

import pytest

import call_helpers as th
import service_plugins as sp

from erpclaw_books_server import due_work
from erpclaw_core import connector_call, connector_keys, door
from erpclaw_core.contracts import Contract, Input, Preview, Result, Shown, WriteContract
from erpclaw_core.declarations import Poll
from erpclaw_core.manifest import Capabilities
from erpclaw_core.plugins import Plugin
from conftest import empty_books


A, B = "ownerprobe_a", "ownerprobe_b"
HOSTS = {A: "api.first.example", B: "api.second.example"}
KEYS = {A: "first_key", B: "second_key"}
VALUES = {A: th.made_up("first"), B: th.made_up("second")}

# What each planted callback does when it runs, set by each test: the keyed call it makes, or nothing.
DOES: dict = {}


def _keyed(target: str):
    return connector_call.call(target, KEYS[target], "GET", f"https://{HOSTS[target]}/v1/probe")


class _Read(Input):
    pass


class _Change(Input):
    note: str = ""


def _contracts(name: str) -> list:
    def run(ctx, inp):
        answer = DOES[(name, "run")]()
        return Result("Probed.", {"host": answer.host})

    def preview(ctx, inp):
        action = DOES.get((name, "preview"))
        if action is not None:
            action()
        sh = Shown(ctx.currency)
        sh.title("Probe a connector")
        sh.line("Note", inp.note or "none")
        return Preview(sh.card(), "probe-" + (inp.note or "x"))

    def commit(ctx, inp, key):
        answer = DOES[(name, "commit")]()
        return Result("Probed.", {"host": answer.host})

    return [Contract(f"{name}_read", name, "read", "Probe a connector.", _Read, run=run),
            WriteContract(f"{name}_change", name, "write", "Probe a connector in a change.", _Change,
                          preview=preview, commit=commit, find_by_operation_key=lambda ctx, key: None,
                          read_set=lambda ctx, inp: [], moves_money=False)]


def _connector(name: str, hosts: list[str], keys: list[str]) -> Plugin:
    contracts = _contracts(name)
    return Plugin(manifest=sp.manifest(name, capabilities=Capabilities(network=list(hosts), files=[]),
                                       contracts={c.name: c.effect for c in contracts}, key_names=list(keys)),
                  kind="connector", contracts=contracts, title=name, artifact_digest="0" * 64)


@pytest.fixture
def books(engine, monkeypatch):
    """The demo books with A and B loaded, switched on, and each holding its key."""
    DOES.clear()
    sp.install(monkeypatch, engine, *(_connector(name, [HOSTS[name]], [KEYS[name]]) for name in (A, B)))
    th.plant_keys(monkeypatch, {(A, KEYS[A]): VALUES[A], (B, KEYS[B]): VALUES[B]})
    yield engine
    DOES.clear()


def _read(engine, name: str) -> dict:
    return door.act(engine, f"{name}_read", {}, door.person(engine))


def _preview(engine, name: str) -> dict:
    return door.act(engine, f"{name}_change", {"note": "probe"}, door.person(engine))


def _commit(engine, name: str) -> dict:
    owner = door.person(engine)
    card = door.act(engine, f"{name}_change", {"note": "probe"}, owner)
    assert card["kind"] == "card", card
    return door.approve(engine, card["card_id"], card["digest"], owner)


def _poll(engine, name: str) -> None:
    due_work._run_poll(engine, name, Poll(read=f"{name}_read", calls=2, seconds=10))


WAYS = {"read": ("run", _read), "preview": ("preview", _preview), "poll": ("run", _poll),
        "commit": ("commit", _commit)}


@pytest.mark.parametrize("way", ["read", "preview", "poll", "commit"])
def test_other_apps_frame_refused(books, monkeypatch, way):
    """Test 1: A's read, preview, poll and commit each ask for B's key; each is a fault and nothing is sent."""
    sent = th.fake_transport(monkeypatch, lambda req: (200, b'{"ok": true}'))
    callback, drive = WAYS[way]
    DOES[(A, callback)] = lambda: _keyed(B)
    with pytest.raises(ValueError) as got:
        drive(books, A)
    assert str(got.value) == f"app '{A}' asked for the key '{KEYS[B]}' of app '{B}'"
    assert VALUES[B] not in str(got.value) and VALUES[A] not in str(got.value)
    assert sent == []


def test_own_frame_and_no_frame_work(books, monkeypatch):
    """Test 2 (guard): B's own read, preview, poll and commit, and a call with no app running, answer as today."""
    sent = th.fake_transport(monkeypatch, lambda req: (200, b'{"ok": true}'))
    for callback in ("run", "preview", "commit"):
        DOES[(B, callback)] = lambda: _keyed(B)
    steps = [lambda: _read(books, B)["data"] == {"host": HOSTS[B]},
             lambda: _preview(books, B)["kind"] == "card",
             lambda: _poll(books, B) is None,
             lambda: _commit(books, B)["kind"] == "posted",
             lambda: _keyed(B).data == {"ok": True}]
    for step in steps:
        before = len(sent)
        assert step()
        assert len(sent) > before  # each way sent its call
    assert {req.url for req in sent} == {f"https://{HOSTS[B]}/v1/probe"}
    assert {dict(req.headers)["Authorization"] for req in sent} == {f"Bearer {VALUES[B]}"}


def test_key_reader_is_private(books, monkeypatch):
    """Test 3: the key store has no public reader; the keyed call still reads the value."""
    assert not hasattr(connector_keys, "get")
    sent = th.fake_transport(monkeypatch, lambda req: (200, b'{"ok": true}'))
    DOES[(A, "run")] = lambda: _keyed(A)
    assert _read(books, A)["kind"] == "read"
    (request,) = sent
    assert dict(request.headers)["Authorization"] == f"Bearer {VALUES[A]}"


CARD, WALLET, FEEDS = "cardprobe", "walletprobe", "feedprobe"
CARD_HOST, TOKEN_HOST, FEED_HOST = "api.card.example", "api-m.wallet.example", "bridge.feed.example"
TOKEN_PATH = "/v1/oauth/token"


def _token_handler(request):
    if request.url == f"https://{TOKEN_HOST}{TOKEN_PATH}":
        return (200, b'{"access_token": "drawn", "expires_in": 3600, "token_type": "Bearer"}')
    return (200, b'{"id": "INV-1"}')


def test_each_connector_still_works(engine, monkeypatch):
    """Test 4 (guard): the card-provider bearer call, the wallet token call and the access-address call each answer
    with their key in `Authorization`, inside their own app's read and with no app running."""
    DOES.clear()
    sp.install(monkeypatch, engine, _connector(CARD, [CARD_HOST], ["card_key"]),
               _connector(WALLET, [TOKEN_HOST], ["client_id", "client_secret"]),
               _connector(FEEDS, [FEED_HOST], ["access_url"]))
    card_value, client_id, client_secret = th.made_up("card"), "the-id", "the-secret"
    th.plant_keys(monkeypatch, {(CARD, "card_key"): card_value, (WALLET, "client_id"): client_id,
                                (WALLET, "client_secret"): client_secret,
                                (FEEDS, "access_url"): th.access_url(FEED_HOST, "user", "pw", "/simplefin")})
    th.clear_tokens()
    sent = th.fake_transport(monkeypatch, _token_handler)
    DOES[(CARD, "run")] = lambda: connector_call.call(CARD, "card_key", "GET", f"https://{CARD_HOST}/v1/balance")
    DOES[(WALLET, "run")] = lambda: connector_call.call(WALLET, "client_id", "GET",
                                                        f"https://{TOKEN_HOST}/v2/invoices/1",
                                                        auth="token", token_path=TOKEN_PATH)
    DOES[(FEEDS, "run")] = lambda: connector_call.call(FEEDS, "access_url", "GET", "accounts", auth="address")
    try:
        for name, host in ((CARD, CARD_HOST), (WALLET, TOKEN_HOST), (FEEDS, FEED_HOST)):
            assert _read(engine, name)["data"] == {"host": host}
            assert DOES[(name, "run")]().status == 200
    finally:
        th.clear_tokens()
        DOES.clear()
    headers = [dict(req.headers)["Authorization"] for req in sent]
    basic = "Basic " + base64.b64encode(b"user:pw").decode("ascii")
    token = "Basic " + base64.b64encode(f"{client_id}:{client_secret}".encode()).decode("ascii")
    assert headers == [f"Bearer {card_value}", f"Bearer {card_value}", token, "Bearer drawn", "Bearer drawn",
                       basic, basic]
