"""The audit read and the person list: the owner reads what happened and who may act.

Cards go through approvals.propose and approvals.approve; the reads go through the door, as a person asks them.
"""
from __future__ import annotations

import json
from datetime import datetime, timezone

import pytest
from sqlalchemy import select, update

from erpclaw_core import administration as admin
from erpclaw_core import approvals
from erpclaw_core import models as m
from erpclaw_core import principals as pr
from erpclaw_core import secrets
from erpclaw_core.common import Refusal, company_ctx
from erpclaw_core.plugins import REGISTRY
from erpclaw_core.setup import create_company

INVOICE = {"customer": "Acme Corporation", "items": [{"item": "Copper Wire", "quantity": "2"}]}


def fresh(engine, who: dict) -> dict:
    with engine.connect() as conn:
        return pr.by_id(conn, who["id"])


def owner_row(engine) -> dict:
    with engine.connect() as conn:
        return pr.owner(conn)


def person_row(engine, name: str) -> dict:
    with engine.connect() as conn:
        return dict(conn.execute(select(m.principal).where(m.principal.c.name == name)).mappings().one())


def done(engine, action: str, args: dict, preparer: dict, approver: dict | None = None):
    card = approvals.propose(engine, REGISTRY.contracts[action], args, principal=fresh(engine, preparer))
    assert card.status == "card", (card.status, card.text)
    out = approvals.approve(engine, card.approval_id, card.digest, principal=fresh(engine, approver or preparer))
    assert out.status == "committed", (out.status, out.text)
    return out


def read(engine, tool: str, who: dict, **fields) -> dict:
    from erpclaw_core import door

    out = door.act(engine, tool, fields, fresh(engine, who))
    assert out["kind"] == "read", out
    return out


def mkperson(engine, name: str, perms) -> dict:
    with engine.begin() as conn:
        admin.add_principal(conn, name, list(perms), [company_ctx(conn).company_id])
    return person_row(engine, name)


@pytest.mark.postgres_only("roles and grants")
def test_audit_read_lists_actions_newest_first_with_filters(engine):
    """Test 1. The owner adds Priya as a manager, she posts an invoice herself, and the owner changes her to
    viewer. Each filter narrows the read; a read in another company still shows the person rows."""
    owner = owner_row(engine)
    done(engine, "add_person", {"name": "Priya", "role": "manager"}, owner)
    priya = person_row(engine, "Priya")
    posted = done(engine, "create_invoice", dict(INVOICE), priya)
    number = posted.data["number"]
    changed = done(engine, "change_person", {"name": "Priya", "role": "viewer"}, owner)
    assert changed.text == "Changed Priya to viewer."

    # Her rows, worked out by hand: approving the invoice writes the invoice's own row (submit_invoice) and the
    # approval's commit row, both with her as the actor. Adding and changing her are the owner's acts.
    mine = read(engine, "list_audit", owner, person="Priya")["data"]
    assert mine["count"] == 2 and mine["page"] == 1
    assert [r["action"] for r in mine["rows"]] == ["commit:create_invoice", "submit_invoice"]
    assert {r["person"] for r in mine["rows"]} == {"Priya"}
    with engine.connect() as conn:
        invoice_id = conn.execute(select(m.audit_log.c.document_id).where(
            m.audit_log.c.action == "submit_invoice", m.audit_log.c.actor == "Priya")).scalar_one()
    submit = mine["rows"][1]
    assert (submit["document_type"], submit["document_id"]) == ("sales_invoice", invoice_id)
    assert submit["detail"]["number"] == number
    assert mine["rows"][0]["time"] >= mine["rows"][1]["time"]
    for row in mine["rows"]:
        assert set(row) == {"time", "person", "action", "document_type", "document_id", "detail"}
        datetime.strptime(row["time"], "%Y-%m-%dT%H:%M:%SZ")

    # the action filter: the change's own row, beside its commit row
    change = read(engine, "list_audit", owner, action="change_person")["data"]
    assert change["count"] == 1
    [row] = change["rows"]
    assert (row["person"], row["document_type"], row["document_id"]) == ("owner", "principal", priya["id"])
    assert row["detail"] == {"name": "Priya", "old_role": "manager", "role": "viewer"}
    assert read(engine, "list_audit", owner, action="commit:change_person")["data"]["count"] == 1

    # the document filter: the rows about persons, newest first
    people = read(engine, "list_audit", owner, document_type="principal")["data"]
    assert [r["action"] for r in people["rows"]] == ["change_person", "add_person"]
    assert read(engine, "list_audit", owner, document_type="principal", person="Priya")["data"]["count"] == 0

    # the dates: the add_person row moved back to 1 October; from and to are whole days, both included
    with engine.begin() as conn:
        conn.execute(update(m.audit_log).where(m.audit_log.c.action == "add_person").values(
            at=datetime(2026, 10, 1, 12, 0, tzinfo=timezone.utc)))
    october = read(engine, "list_audit", owner, document_type="principal", **{"from": "2026-10-01",
                                                                             "to": "2026-10-01"})["data"]
    assert [r["action"] for r in october["rows"]] == ["add_person"]
    before = read(engine, "list_audit", owner, document_type="principal", to="2026-10-01")["data"]
    assert [r["action"] for r in before["rows"]] == ["add_person"]
    after = read(engine, "list_audit", owner, document_type="principal", **{"from": "2026-10-02"})["data"]
    assert [r["action"] for r in after["rows"]] == ["change_person"]

    # 25 rows a page, newest first across the pages (one more invoice makes a second page)
    done(engine, "create_invoice", dict(INVOICE), owner)
    everything = read(engine, "list_audit", owner)
    total = everything["data"]["count"]
    with engine.connect() as conn:
        assert total == len(conn.execute(select(m.audit_log.c.id)).all())
    assert total > 25  # the demo books and the steps above
    first, second = everything["data"]["rows"], read(engine, "list_audit", owner, page=2)["data"]["rows"]
    assert len(first) == 25 and len(second) == min(25, total - 25)
    assert first[-1]["time"] >= second[0]["time"]
    assert not {json.dumps(r, sort_keys=True) for r in first} & {json.dumps(r, sort_keys=True) for r in second}
    assert "Ask for page 2 to see more." in everything["text"]

    # A read in a second company: its own rows, and still the person rows, which sit where they were written
    create_company(engine, "Other Books", "USD", 1)
    contract = REGISTRY.contracts["list_audit"]
    with engine.connect() as conn:
        ctx = company_ctx(conn, actor="owner", company_name="Other Books")
        other = contract.run(ctx, contract.input_model.model_validate({}))
        persons = contract.run(ctx, contract.input_model.model_validate({"document_type": "principal"}))
        hers = contract.run(ctx, contract.input_model.model_validate({"person": "Priya"}))
    assert [r["action"] for r in persons.data["rows"]] == ["change_person", "add_person"]
    assert hers.data["count"] == 0
    # the second company has no rows of its own yet: only the person rows show, none of the first company's others
    assert [r["action"] for r in other.data["rows"]] == ["change_person", "add_person"]


@pytest.mark.postgres_only("roles and grants")
def test_audit_read_and_person_list_need_administer_users(engine):
    """Test 2. A manager and a viewer are refused on both reads; the owner reads both; the tools offered to the
    manager hold neither read, the owner's hold both."""
    from erpclaw_core import door

    owner = owner_row(engine)
    manager = mkperson(engine, "Sam", admin.ROLES["manager"])
    viewer = mkperson(engine, "Vera", admin.ROLES["viewer"])
    for who in (manager, viewer):
        for action in ("list_audit", "list_persons"):
            out = door.act(engine, action, {}, fresh(engine, who))
            assert out["kind"] == "refusal" and out["code"] == "forbidden", (who["name"], action, out)
    assert door.act(engine, "list_audit", {}, fresh(engine, manager))["text"] == \
        "You may not read this company's audit trail."
    assert door.act(engine, "list_persons", {}, fresh(engine, manager))["text"] == \
        "You may not list this company's people."
    assert read(engine, "list_audit", owner)["data"]["count"] > 0
    listed = read(engine, "list_persons", owner)["data"]["persons"]
    assert {p["name"] for p in listed} >= {"owner", "Sam", "Vera"}

    offered = {t["function"]["name"] for t in door.tools(engine, fresh(engine, manager))}
    assert not offered & {"list_audit", "list_persons"}
    assert {"change_person", "remove_person", "add_person"} <= offered  # the cards: anyone who drafts
    mine = {t["function"]["name"] for t in door.tools(engine, fresh(engine, owner))}
    assert {"list_audit", "list_persons", "change_person", "remove_person"} <= mine
    with pytest.raises(Refusal) as refused:  # inside the run as well, whoever calls it
        contract = REGISTRY.contracts["list_persons"]
        with engine.connect() as conn:
            contract.run(company_ctx(conn, actor="Sam"), contract.input_model.model_validate({}))
    assert refused.value.code == "forbidden"


class _Store:
    """A credential store in memory, so a key's audit row is written without the operating system's store."""

    def __init__(self):
        self.items = {}

    def read(self, item):
        return self.items.get(item)

    def write(self, item, value):
        self.items[item] = value

    def delete(self, item):
        self.items.pop(item, None)


@pytest.mark.postgres_only("roles and grants")
def test_person_and_key_rows_carry_no_secret(engine, monkeypatch):
    """Test 3. The person list holds name, role and disabled only, never a token hash; the audit rows about persons
    hold no token hash; a key's row holds the key's name only, never its value."""
    owner = owner_row(engine)
    done(engine, "add_person", {"name": "Priya", "role": "bookkeeper"}, owner)
    with engine.begin() as conn:
        admin.issue_token(conn, "Priya")
        admin.add_principal(conn, "Mail admin", ["manage_secrets"], [company_ctx(conn).company_id])
        admin.mint_sign_in_code(conn, "Priya", actor="owner")
        hashes = [h for h in conn.execute(select(m.principal.c.token_sha256)).scalars() if h]
        cid = company_ctx(conn).company_id
    assert len(hashes) >= 2

    store = _Store()
    monkeypatch.setattr(secrets, "_platform_store", lambda **kw: store)
    value = "plain words the read never shows"
    secrets.save_secret(engine, owner["id"], "smtp_password", cid, value)

    persons = read(engine, "list_persons", owner)
    rows = {p["name"]: p for p in persons["data"]["persons"]}
    for row in rows.values():
        assert set(row) == {"name", "role", "disabled"}
    assert rows["owner"] == {"name": "owner", "role": "owner", "disabled": False}
    assert rows["Priya"] == {"name": "Priya", "role": "bookkeeper", "disabled": False}
    assert rows["Mail admin"]["role"] == "custom"  # a set of rights that matches no role

    audit = read(engine, "list_audit", owner)
    shown = json.dumps(persons) + json.dumps(audit, default=str)
    for digest in hashes:
        assert digest not in shown
    assert value not in shown
    [key] = [r for r in audit["data"]["rows"] if r["action"] == "set_secret"]
    assert key["document_type"] == "secret"
    assert key["detail"] == {"secret": "smtp_password", "for": cid}
    added = [r for r in audit["data"]["rows"] if r["action"] == "add_person"]
    assert [r["detail"] for r in added] == [{"name": "Priya", "role": "bookkeeper"}]
