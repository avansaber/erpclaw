"""Shared setup for the payments check tests: planted links, settings and
findings, small provider replies in the provider's JSON shape, and readers.
"""
from __future__ import annotations

import json
import os
import uuid
from datetime import datetime, timezone
from decimal import Decimal

from sqlalchemy import select

from erpclaw_core import door
from erpclaw_core import models as m

from erpclaw_payments import tables as t

TODAY = "2026-11-15"
HOST = "api.stripe.com"
INVOICE = "INV-2026-00005"


def day_start(today: str = TODAY) -> int:
    """00:00 UTC of a day as Unix seconds."""
    day = datetime.fromisoformat(today).replace(tzinfo=timezone.utc)
    return int(day.timestamp())


def at_midnight(today: str = TODAY) -> datetime:
    return datetime.fromisoformat(today).replace(tzinfo=timezone.utc)


def owner(engine):
    return door.person(engine)


def ensure_on(engine):
    """Switch payments on when the books record it off."""
    with engine.connect() as conn:
        status = conn.execute(select(m.plugin_install.c.status).where(
            m.plugin_install.c.name == "payments")).scalar_one_or_none()
    if status == "installed":
        return
    who = owner(engine)
    card = door.act(engine, "switch_on_plugin", {"plugin": "payments"}, who)
    assert card["kind"] == "card", card
    posted = door.approve(engine, card["card_id"], card["digest"], who)
    assert posted["kind"] == "posted", posted


def customer_id(engine) -> str:
    with engine.connect() as conn:
        row = conn.execute(select(m.party.c.id).where(
            m.party.c.kind == "customer").order_by(m.party.c.name)).first()
    assert row is not None
    return row[0]


def account_id(engine, number: str) -> str:
    with engine.connect() as conn:
        row = conn.execute(select(m.account.c.id).where(
            m.account.c.number == number)).first()
    assert row is not None, number
    return row[0]


def plant_link(engine, *, invoice: str = INVOICE, state: str = "unknown",
               provider: str = "stripe", amount: str = "135.00", currency: str = "USD",
               provider_link_id: str | None = None, url: str | None = None,
               off_confirmed: bool | None = None, key: str | None = None,
               created_at: datetime | None = None) -> str:
    """Insert one pay link row; returns its id."""
    if state == "off" and off_confirmed is None:
        off_confirmed = False
    if state != "off":
        off_confirmed = None
    made = created_at if created_at is not None else at_midnight(os.environ.get("ERPCLAW_TODAY", TODAY))
    ident = str(uuid.uuid4())
    with engine.begin() as conn:
        conn.execute(t.link.insert().values(
            id=ident, company_id=_company(engine), provider=provider, invoice_number=invoice,
            customer_id=customer_id(engine), currency=currency, amount=amount,
            idempotency_key=key if key is not None else f"poll-{ident}",
            provider_link_id=provider_link_id, url=url, state=state,
            off_confirmed=off_confirmed, created_at=made, changed_at=made))
    return ident


def _company(engine) -> str:
    with engine.connect() as conn:
        return conn.execute(select(m.company.c.id)).scalar_one()


def plant_setting(engine, provider: str = "stripe", clearing: str = "1100",
                  payout: str | None = None) -> str:
    ident = str(uuid.uuid4())
    with engine.begin() as conn:
        conn.execute(t.setting.insert().values(
            id=ident, company_id=_company(engine), provider=provider,
            clearing_account_id=account_id(engine, clearing),
            payout_account_id=account_id(engine, payout) if payout else None,
            sandbox=False, set_at=at_midnight(os.environ.get("ERPCLAW_TODAY", TODAY))))
    return ident


def plant_finding(engine, *, provider: str = "stripe", kind: str = "paid",
                  object_id: str = "cs_1", charge_id: str | None = "ch_1",
                  invoice: str | None = INVOICE, currency: str = "USD",
                  amount: str = "135.00", fee: str | None = "4.22",
                  occurred_on: str = TODAY, arrival_on: str | None = None,
                  state: str = "staged", link_id: str | None = None) -> str:
    ident = str(uuid.uuid4())
    with engine.begin() as conn:
        conn.execute(t.finding.insert().values(
            id=ident, company_id=_company(engine), provider=provider, kind=kind,
            object_id=object_id, charge_id=charge_id, link_id=link_id,
            invoice_number=invoice, currency=currency, amount=Decimal(amount),
            fee=Decimal(fee) if fee is not None else None,
            occurred_on=datetime.fromisoformat(occurred_on).date(),
            arrival_on=datetime.fromisoformat(arrival_on).date() if arrival_on else None,
            state=state, staged_at=at_midnight(os.environ.get("ERPCLAW_TODAY", TODAY))))
    return ident


def get_links(engine, provider: str = "stripe") -> list[dict]:
    with engine.connect() as conn:
        rows = conn.execute(select(t.link).where(
            t.link.c.provider == provider).order_by(
                t.link.c.created_at, t.link.c.id)).mappings().all()
    return [dict(row) for row in rows]


def get_findings(engine, provider: str = "stripe") -> list[dict]:
    with engine.connect() as conn:
        rows = conn.execute(select(t.finding).where(
            t.finding.c.provider == provider).order_by(
                t.finding.c.staged_at, t.finding.c.id)).mappings().all()
    return [dict(row) for row in rows]


def get_states(engine, provider: str = "stripe") -> dict[str, dict]:
    with engine.connect() as conn:
        rows = conn.execute(select(t.provider_state).where(
            t.provider_state.c.provider == provider)).mappings().all()
    return {row["resource"]: dict(row) for row in rows}


def write_replies(tmp_path, monkeypatch, files: dict[str, object]) -> str:
    """Write reply files under the replay folder and point the engine at it."""
    folder = tmp_path / "replay" / HOST
    folder.mkdir(parents=True, exist_ok=True)
    for name, body in files.items():
        (folder / f"{name}.json").write_text(json.dumps(body), encoding="utf-8")
    monkeypatch.setenv("ERPCLAW_OUTSIDE_REPLAY_DIR", str(tmp_path / "replay"))
    return str(folder)


def listed(items: list) -> dict:
    return {"object": "list", "data": items, "has_more": False}


def session(sid: str, created: int, invoice: str, total: int = 13500,
            currency: str = "usd", charge: str = "ch_1", fee: int = 422,
            payment_status: str = "paid") -> dict:
    return {
        "id": sid, "object": "checkout.session", "amount_total": total, "created": created,
        "currency": currency, "metadata": {"erpclaw_invoice": invoice},
        "payment_intent": {
            "id": f"pi_{sid}", "object": "payment_intent",
            "charges": {"object": "list", "data": [{
                "id": charge, "object": "charge",
                "balance_transaction": {"id": f"txn_{sid}", "object": "balance_transaction",
                                        "fee": fee, "net": total - fee}}]}},
        "payment_link": f"plink_{sid}", "payment_status": payment_status, "status": "complete",
    }


def refund(rid: str, created: int, charge: str, amount: int = 13500,
           currency: str = "usd", status: str = "succeeded", invoice: str | None = None) -> dict:
    meta: dict = {"erpclaw_invoice": invoice} if invoice else {}
    return {"id": rid, "object": "refund", "amount": amount, "charge": charge,
            "created": created, "currency": currency, "metadata": meta, "status": status}


def dispute(did: str, created: int, charge: str, amount: int = 12000,
            currency: str = "usd", status: str = "warning_needs_response",
            fee: int | None = None, invoice: str | None = None) -> dict:
    meta: dict = {"erpclaw_invoice": invoice} if invoice else {}
    return {"id": did, "object": "dispute", "amount": amount,
            "balance_transactions": [{"fee": fee}] if fee is not None else [],
            "charge": charge, "created": created, "currency": currency,
            "metadata": meta, "status": status}


def payout(pid: str, created: int, amount: int, arrival: int,
           currency: str = "usd", status: str = "paid") -> dict:
    return {"id": pid, "object": "payout", "amount": amount, "arrival_date": arrival,
            "created": created, "currency": currency, "status": status}


def balance_page(*entries: tuple[int, str]) -> dict:
    return {"object": "balance",
            "available": [{"amount": minor, "currency": code} for minor, code in entries],
            "pending": []}


def link(lid: str, invoice: str, active: bool = True, key: str | None = None) -> dict:
    meta: dict = {"erpclaw_invoice": invoice}
    if key is not None:
        meta["erpclaw_key"] = key
    return {"id": lid, "object": "payment_link", "active": active, "currency": "usd",
            "metadata": meta, "url": f"https://buy.stripe.com/test_{invoice}"}


def check(engine, who, fields: dict) -> dict:
    return door.act(engine, "check_payments", fields, who)
