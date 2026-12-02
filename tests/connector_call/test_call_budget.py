"""The keyed call spends the current run's budget, as get_json does: the first calls pass, the next is
refused with nothing sent, another plugin's call is refused, and outside every run calls pass as before."""
from __future__ import annotations

import pytest

import call_helpers as th

from erpclaw_core import outside, outside_runs
from erpclaw_core.common import Refusal
from erpclaw_core.connector_call import call

STRIPE = "api.stripe.example"
URL = f"https://{STRIPE}/v1/balance"
OTHER_HOST = "api.other.example"
OTHER_URL = f"https://{OTHER_HOST}/v1/things"
BRIDGE = "bridge.simplefin.example"


@pytest.fixture
def probe(monkeypatch):
    th.register(monkeypatch,
                th.connector("payprobe", [STRIPE], ["stripe_key"], "Probe payments"),
                th.connector("otherprobe", [OTHER_HOST], ["other_key"], "Other probe"))
    th.plant_keys(monkeypatch, {("payprobe", "stripe_key"): th.made_up("bearer"),
                                ("otherprobe", "other_key"): th.made_up("other")})
    monkeypatch.delenv("ERPCLAW_OUTSIDE_REPLAY_DIR", raising=False)
    return "payprobe"


@pytest.fixture
def replay_dir(monkeypatch, tmp_path):
    folder = tmp_path / "replay"
    folder.mkdir()
    monkeypatch.setenv("ERPCLAW_OUTSIDE_REPLAY_DIR", str(folder))
    return folder


def _marked_call(engine, func):
    with engine.connect() as conn:
        with outside.for_books(conn):
            return func()


def test_live_budget_passes_then_refuses(probe, monkeypatch):
    calls = th.fake_transport(monkeypatch, lambda req: (200, b'{"ok": true}'))
    with outside_runs.budget(probe, "asked", 2, 60):
        assert call(probe, "stripe_key", "GET", URL).data == {"ok": True}
        assert call(probe, "stripe_key", "GET", URL).data == {"ok": True}
        with pytest.raises(Refusal) as got:
            call(probe, "stripe_key", "GET", URL)
    assert got.value.code == "outside_budget"
    assert len(calls) == 2
    assert outside_runs.current() is None


def test_live_other_plugin_refused(probe, monkeypatch):
    calls = th.fake_transport(monkeypatch, lambda req: (200, b'{"ok": true}'))
    with outside_runs.budget(probe, "asked", 2, 60):
        with pytest.raises(Refusal) as got:
            call("otherprobe", "other_key", "GET", OTHER_URL)
    assert got.value.code == "outside_closed"
    assert calls == []


def test_live_outside_every_run_passes(probe, monkeypatch):
    assert outside_runs.current() is None
    calls = th.fake_transport(monkeypatch, lambda req: (200, b'{"ok": true}'))
    answer = call(probe, "stripe_key", "GET", URL)
    assert (answer.status, answer.data, answer.host) == (200, {"ok": True}, STRIPE)
    assert len(calls) == 1
    assert outside_runs.current() is None


def test_replay_budget_passes_then_refuses(probe, engine, replay_dir, monkeypatch):
    th.write_reply(replay_dir, STRIPE, "GET-v1-balance-n1.json", {"which": "one"})
    th.write_reply(replay_dir, STRIPE, "GET-v1-balance-n2.json", {"which": "two"})
    calls = th.fake_transport(monkeypatch, lambda req: (200, b'{"src": "net"}'))
    with engine.connect() as conn:
        with outside.for_books(conn):
            with outside_runs.budget(probe, "asked", 2, 60):
                assert call(probe, "stripe_key", "GET", URL).data == {"which": "one"}
                assert call(probe, "stripe_key", "GET", URL).data == {"which": "two"}
                with pytest.raises(Refusal) as got:
                    call(probe, "stripe_key", "GET", URL)
    assert got.value.code == "outside_budget"
    assert calls == []
    th.write_reply(replay_dir, STRIPE, "GET-v1-balance-n3.json", {"which": "three"})
    assert _marked_call(engine, lambda: call(probe, "stripe_key", "GET", URL)).data == {"which": "three"}
    assert calls == []


def test_replay_other_plugin_refused(probe, engine, replay_dir, monkeypatch):
    calls = th.fake_transport(monkeypatch, lambda req: (200, b'{"src": "net"}'))
    with engine.connect() as conn:
        with outside.for_books(conn):
            with outside_runs.budget(probe, "asked", 2, 60):
                with pytest.raises(Refusal) as got:
                    call("otherprobe", "other_key", "GET", OTHER_URL)
    assert got.value.code == "outside_closed"
    assert calls == []


def test_replay_outside_every_run_passes(probe, engine, replay_dir, monkeypatch):
    th.write_reply(replay_dir, STRIPE, "GET-v1-balance-n1.json", {"which": "one"})
    calls = th.fake_transport(monkeypatch, lambda req: (200, b'{"src": "net"}'))
    assert _marked_call(engine, lambda: call(probe, "stripe_key", "GET", URL)).data == {"which": "one"}
    assert calls == []


def test_replay_address_without_key_takes_resolved_host(engine, replay_dir, monkeypatch):
    th.register(monkeypatch, th.connector("bankprobe", [BRIDGE], ["access_key"], "Probe feeds"))
    th.write_reply(replay_dir, BRIDGE, "GET-accounts-n1.json", {"which": "one"})
    th.write_reply(replay_dir, BRIDGE, "GET-accounts-n2.json", {"which": "two"})
    calls = th.fake_transport(monkeypatch, lambda req: (200, b'{"src": "net"}'))
    with engine.connect() as conn:
        with outside.for_books(conn):
            with outside_runs.budget("bankprobe", "asked", 1, 60):
                assert call("bankprobe", "access_key", "GET", "accounts", auth="address").data == {"which": "one"}
                with pytest.raises(Refusal) as got:
                    call("bankprobe", "access_key", "GET", "accounts", auth="address")
    assert got.value.code == "outside_budget"
    assert calls == []


def test_live_address_without_key_still_refuses_no_key(monkeypatch):
    th.register(monkeypatch, th.connector("bankprobe", [BRIDGE], ["access_key"], "Probe feeds"))
    monkeypatch.delenv("ERPCLAW_OUTSIDE_REPLAY_DIR", raising=False)
    calls = th.fake_transport(monkeypatch, lambda req: (200, b'{"src": "net"}'))
    with outside_runs.budget("bankprobe", "asked", 1, 60):
        with pytest.raises(Refusal) as got:
            call("bankprobe", "access_key", "GET", "accounts", auth="address")
        assert outside_runs.current().calls_left == 1
    assert got.value.code == "no_key"
    assert calls == []
