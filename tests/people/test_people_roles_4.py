"""The four roles: viewer, bookkeeper and manager keep exactly the tested rights, owner is added."""
from __future__ import annotations

import pytest
from sqlalchemy import select

from erpclaw_core import administration as admin
from erpclaw_core import models as m
from erpclaw_core.common import Refusal, company_ctx

# The door is imported inside the tests, not here: the CLI tests fake
# erpclaw_core.door through sys.modules, which only works while the real
# module was never imported, so no collection-time import may pull it in.

from bookdiff import snapshot

INVOICE = {"customer": "Acme Corporation", "items": [{"item": "Copper Wire", "quantity": "2"}]}


def grants_of(engine, name: str) -> list[str]:
    with engine.connect() as conn:
        cid = company_ctx(conn).company_id
        pid = conn.execute(select(m.principal.c.id).where(m.principal.c.name == name)).scalar_one()
        return sorted(conn.execute(select(m.principal_grant.c.permission).where(
            m.principal_grant.c.principal_id == pid, m.principal_grant.c.company_id == cid)).scalars())


def rows_of(card: dict) -> dict:
    return {row["label"]: row["value"] for row in card["rows"]}


def test_roles_hold_the_tested_rights_and_owner_holds_all_ten():
    assert admin.ROLES == {
        "viewer": ("view",),
        "bookkeeper": ("view", "draft"),
        "manager": ("view", "draft", "approve", "post", "reverse", "close_period", "export"),
        "owner": tuple(m.PERMISSIONS),
    }
    assert len(m.PERMISSIONS) == 10
    assert admin.ROLES["owner"] == tuple(m.PERMISSIONS)
    assert admin.ROLE_DISPLAY == {"owner": "Owner", "viewer": "Read only",
                                  "bookkeeper": "Bookkeeper", "manager": "Manager"}


@pytest.mark.postgres_only("roles and grants")
def test_owner_adds_viewer_priya(engine):
    from erpclaw_core import door

    owner = door.person(engine)
    card = door.act(engine, "add_person", {"name": "Priya", "role": "viewer"}, owner)
    assert card["kind"] == "card"
    assert card["title"] == "Add a person"
    assert rows_of(card)["Role"] == "Read only"
    posted = door.approve(engine, card["card_id"], card["digest"], owner)
    assert posted["kind"] == "posted"
    assert posted["text"] == "Added Priya as a viewer."
    assert posted["data"] == {"name": "Priya", "role": "viewer"}
    assert posted["ledger"] == []
    assert grants_of(engine, "Priya") == ["view"]


@pytest.mark.postgres_only("roles and grants")
def test_bookkeeper_prepares_but_never_approves(engine):
    from erpclaw_core import door

    owner = door.person(engine)
    card = door.act(engine, "add_person", {"name": "Bk", "role": "bookkeeper"}, owner)
    assert card["kind"] == "card"
    assert rows_of(card)["Role"] == "Bookkeeper"
    posted = door.approve(engine, card["card_id"], card["digest"], owner)
    assert posted["kind"] == "posted"
    assert posted["text"] == "Added Bk as a bookkeeper."
    assert grants_of(engine, "Bk") == ["draft", "view"]
    bk = door.person(engine, "Bk")
    made = door.act(engine, "create_invoice", dict(INVOICE), bk)
    assert made["kind"] == "card"
    assert made["approvable"] is False
    before = snapshot(engine)
    refused = door.approve(engine, made["card_id"], made["digest"], bk)
    assert refused["kind"] == "refusal"
    assert refused["code"] == "forbidden"
    assert snapshot(engine) == before


@pytest.mark.postgres_only("roles and grants")
def test_manager_approves_invoices_but_never_add_person(engine):
    from erpclaw_core import door

    owner = door.person(engine)
    card = door.act(engine, "add_person", {"name": "Sam", "role": "manager"}, owner)
    assert card["kind"] == "card"
    assert rows_of(card)["Role"] == "Manager"
    posted = door.approve(engine, card["card_id"], card["digest"], owner)
    assert posted["kind"] == "posted"
    assert grants_of(engine, "Sam") == sorted(["view", "draft", "approve", "post",
                                               "reverse", "close_period", "export"])
    sam = door.person(engine, "Sam")
    made = door.act(engine, "create_invoice", dict(INVOICE), sam)
    assert made["kind"] == "card"
    done = door.approve(engine, made["card_id"], made["digest"], sam)
    assert done["kind"] == "posted"
    assert done["data"]["total"] == "56.00"
    lee = door.act(engine, "add_person", {"name": "Lee", "role": "viewer"}, sam)
    assert lee["kind"] == "card"
    assert lee["approvable"] is False
    before = snapshot(engine)
    refused = door.approve(engine, lee["card_id"], lee["digest"], sam)
    assert refused["kind"] == "refusal"
    assert refused["code"] == "forbidden"
    assert snapshot(engine) == before


@pytest.mark.postgres_only("roles and grants")
def test_owner_role_may_approve_add_person(engine):
    from erpclaw_core import door

    owner = door.person(engine)
    card = door.act(engine, "add_person", {"name": "Co", "role": "owner"}, owner)
    assert card["kind"] == "card"
    assert rows_of(card)["Role"] == "Owner"
    posted = door.approve(engine, card["card_id"], card["digest"], owner)
    assert posted["kind"] == "posted"
    assert posted["text"] == "Added Co as a owner."
    assert posted["data"] == {"name": "Co", "role": "owner"}
    assert grants_of(engine, "Co") == sorted(m.PERMISSIONS)
    co = door.person(engine, "Co")
    lee = door.act(engine, "add_person", {"name": "Lee", "role": "viewer"}, co)
    assert lee["kind"] == "card"
    assert lee["approvable"] is True
    done = door.approve(engine, lee["card_id"], lee["digest"], co)
    assert done["kind"] == "posted"
    assert done["text"] == "Added Lee as a viewer."


@pytest.mark.postgres_only("roles and grants")
def test_set_1_test_17_through_the_door(engine):
    from erpclaw_core import door

    owner = door.person(engine)
    priya_card = door.act(engine, "add_person", {"name": "Priya", "role": "bookkeeper"}, owner)
    assert priya_card["kind"] == "card"
    priya_posted = door.approve(engine, priya_card["card_id"], priya_card["digest"], owner)
    assert priya_posted["kind"] == "posted"
    assert priya_posted["ledger"] == []
    priya = door.person(engine, "Priya")
    made = door.act(engine, "create_invoice",
                    {"customer": "Initech",
                     "items": [{"item": "Motor Housing Unit", "quantity": "3", "rate": "120.00"}]},
                    priya)
    assert made["kind"] == "card"
    assert made["approvable"] is False
    total = [row for row in made["rows"] if row["label"] == "Total"]
    assert len(total) == 1
    assert total[0]["amounts"] == ["360.00"]
    seen = door.waiting(engine, owner)
    assert [c["card_id"] for c in seen] == [made["card_id"]]
    assert seen[0]["approvable"] is True
    assert door.waiting(engine, priya) == []
    done = door.approve(engine, made["card_id"], made["digest"], owner)
    assert done["kind"] == "posted"
    assert done["data"]["total"] == "360.00"
    assert done["data"]["number"].startswith("INV-2026-")
    assert done["prepared_by"] == "Priya"
    assert done["approved_by"] == "owner"
    lines = [line for posting in done["ledger"] for line in posting["lines"]]
    rec = [line for line in lines if line["account"] == "1200"]
    assert len(rec) == 1
    assert (rec[0]["side"], rec[0]["amount"], rec[0]["party"]) == ("debit", "360.00", "Initech")
    sales = [line for line in lines if line["account"] == "4100"]
    assert len(sales) == 1
    assert (sales[0]["side"], sales[0]["amount"]) == ("credit", "360.00")
    sam_card = door.act(engine, "add_person", {"name": "Sam", "role": "manager"}, owner)
    assert sam_card["kind"] == "card"
    sam_posted = door.approve(engine, sam_card["card_id"], sam_card["digest"], owner)
    assert sam_posted["kind"] == "posted"
    sam = door.person(engine, "Sam")
    lee = door.act(engine, "add_person", {"name": "Lee", "role": "viewer"}, sam)
    assert lee["kind"] == "card"
    assert lee["approvable"] is False
    assert door.waiting(engine, sam) == []
    owner_ids = [c["card_id"] for c in door.waiting(engine, owner)]
    assert lee["card_id"] in owner_ids


@pytest.mark.parametrize("role", ["admin", "read_only"])
@pytest.mark.postgres_only("roles and grants")
def test_unknown_role_is_refused_and_names_all_four_roles(engine, role):
    from erpclaw_core import door

    owner = door.person(engine)
    out = door.act(engine, "add_person", {"name": "X", "role": role}, owner)
    assert out["kind"] == "refusal"
    assert out["code"] == "invalid_field"
    for want in ("viewer", "bookkeeper", "manager", "owner"):
        assert want in out["text"]
    with engine.begin() as conn:
        cid = company_ctx(conn).company_id
        with pytest.raises(Refusal) as exc:
            admin.add_person(conn, "Zed", role, cid)
        assert exc.value.code == "invalid_field"
        assert exc.value.message == f"The role is viewer, bookkeeper, manager or owner, not {role}."
