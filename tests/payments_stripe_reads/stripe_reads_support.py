"""Shared fakes for the provider-read tests: a keyed call that plays files.

The folder's tests import the fixtures from here by name; this module is not
a conftest, so it never shadows the suite's top conftest.
"""

from __future__ import annotations

import json
import sys
import types
import urllib.parse
from dataclasses import dataclass
from datetime import datetime, timezone
from decimal import Decimal

import pytest

import erpclaw_core
from erpclaw_core.common import Refusal


@dataclass(frozen=True)
class FakeAnswer:
    status: int
    data: object | None
    host: str
    fetched_at: datetime


def _slug(path: str) -> str:
    return path.lstrip("/").replace("/", "-").replace("_", "-")


class FakeCall:
    """A stand-in for the keyed call: it plays one reply file per call."""

    def __init__(self, replay_dir):
        from erpclaw_core.common import now

        self.replay_dir = replay_dir
        self.calls: list = []
        self.counts: dict = {}
        self._now = now

    def call(
        self,
        plugin,
        key_name,
        method,
        url,
        *,
        auth="bearer",
        params=None,
        form=None,
        json_body=None,
        idempotency=None,
        token_path=None,
        replay_tag=None,
    ):
        import os

        if plugin != "payments" or key_name != "stripe_restricted_key":
            raise ValueError("unexpected key")
        if method != "GET" or auth != "bearer":
            raise ValueError("unexpected call shape")
        self.calls.append(
            {
                "url": url,
                "params": dict(params or {}),
                "tag": replay_tag,
            }
        )
        parts = urllib.parse.urlsplit(url)
        host = (parts.hostname or "").lower()
        slug = _slug(parts.path)
        key = f"{host}|{method}|{slug}"
        number = self.counts.get(key, 0) + 1
        self.counts[key] = number
        name = f"{method}-{slug}" + (f"-{replay_tag}" if replay_tag else "") + f"-n{number}.json"
        replay_root = os.environ.get("ERPCLAW_OUTSIDE_REPLAY_DIR", "")
        try:
            raw = (self.replay_dir / host / name).read_bytes() if replay_root else None
        except OSError:
            raw = None
        if raw is None:
            raise Refusal(f"{host} did not answer. Nothing was changed.", "outside_unavailable")
        data = json.loads(
            raw.decode("utf-8"), parse_float=Decimal, parse_int=Decimal
        )
        return FakeAnswer(200, data, host, self._now())


@pytest.fixture
def replay_dir(tmp_path, monkeypatch):
    folder = tmp_path / "replay"
    folder.mkdir()
    monkeypatch.setenv("ERPCLAW_OUTSIDE_REPLAY_DIR", str(folder))
    return folder


@pytest.fixture
def fake_call(replay_dir, monkeypatch):
    fake = types.ModuleType("erpclaw_core.connector_call")
    impl = FakeCall(replay_dir)
    fake.call = impl.call  # type: ignore[attr-defined]
    fake.impl = impl  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "erpclaw_core.connector_call", fake)
    monkeypatch.setattr(erpclaw_core, "connector_call", fake, raising=False)
    return fake


@pytest.fixture
def store(replay_dir):
    def write(host: str, name: str, obj) -> None:
        folder = replay_dir / host
        folder.mkdir(parents=True, exist_ok=True)
        (folder / name).write_text(json.dumps(obj), encoding="utf-8")

    return write


@pytest.fixture
def answer_4xx(fake_call, monkeypatch):
    def go(status: int, marker: str = "SENTINEL-XYZ"):
        def _call(*args, **kwargs):
            return FakeAnswer(status, {"error": {"message": marker}}, HOST, datetime.now(timezone.utc))

        monkeypatch.setattr(fake_call, "call", _call)

    return go


HOST = "api.stripe.com"


@pytest.fixture
def shapes():
    return types.SimpleNamespace(
        session=session,
        refund=refund,
        dispute=dispute,
        payout=payout,
        listing=listing,
        balance_doc=balance_doc,
    )


def session(
    sid: str,
    created: int,
    invoice: str | None,
    total: int,
    currency: str = "usd",
    *,
    paid: bool = True,
    charge: str = "ch_own_1",
    fee: int = 30,
    link: str = "plink_own_1",
):
    intent = {
        "id": f"pi_{sid}",
        "object": "payment_intent",
        "amount": total,
        "currency": currency,
        "charges": {
            "object": "list",
            "has_more": False,
            "data": [
                {
                    "id": charge,
                    "object": "charge",
                    "amount": total,
                    "currency": currency,
                    "paid": True,
                    "balance_transaction": {
                        "id": f"txn_{sid}",
                        "object": "balance_transaction",
                        "amount": total,
                        "currency": currency,
                        "fee": fee,
                        "net": total - fee,
                    },
                }
            ]
            if paid
            else [],
        },
    }
    return {
        "id": sid,
        "object": "checkout.session",
        "amount_total": total,
        "created": created,
        "currency": currency,
        "metadata": {} if invoice is None else {"erpclaw_invoice": invoice},
        "payment_intent": intent,
        "payment_link": link,
        "payment_status": "paid" if paid else "unpaid",
        "status": "complete",
    }


def refund(rid: str, created: int, charge: str, amount: int, currency: str = "usd", **kw):
    obj = {
        "id": rid,
        "object": "refund",
        "amount": amount,
        "charge": charge,
        "created": created,
        "currency": currency,
        "metadata": {},
        "status": "succeeded",
    }
    obj.update(kw)
    return obj


def dispute(
    did: str,
    created: int,
    charge: str,
    amount: int,
    currency: str = "usd",
    status: str = "needs_response",
    fee: int | None = None,
):
    txns = [] if fee is None else [{"id": f"txn_{did}", "fee": fee, "amount": -amount, "currency": currency}]
    return {
        "id": did,
        "object": "dispute",
        "amount": amount,
        "balance_transactions": txns,
        "charge": charge,
        "created": created,
        "currency": currency,
        "metadata": {},
        "status": status,
    }


def payout(pid: str, created: int, arrival: int, amount: int, currency: str = "usd", status: str = "paid"):
    return {
        "id": pid,
        "object": "payout",
        "amount": amount,
        "arrival_date": arrival,
        "created": created,
        "currency": currency,
        "status": status,
    }


def listing(url: str, items: list, has_more: bool = False) -> dict:
    return {"object": "list", "url": url, "has_more": has_more, "data": items}


def balance_doc(available: list, pending: list) -> dict:
    return {"object": "balance", "available": available, "pending": pending}
