"""Who may approve what: add_person needs administer_users, undo needs reverse."""
from __future__ import annotations

import pytest
from sqlalchemy import select

from erpclaw_core import administration as admin
from erpclaw_core import approvals
from erpclaw_core import models as m
from erpclaw_core import principals as pr
from erpclaw_core.common import Refusal, company_ctx, new_id, now
from conftest import IS_SQLITE_RUN
from erpclaw_core.plugins import REGISTRY

from bookdiff import snapshot


def mkperson(engine, name: str, perms: list[str]) -> dict:
    with engine.begin() as conn:
        cid = company_ctx(conn).company_id
        if IS_SQLITE_RUN:  # file books refuse a second person at creation; seed the row as setup
            pid = new_id()
            conn.execute(m.principal.insert().values(
                id=pid, name=name, kind="person", disabled=False, grants_version=1,
                token_sha256=None, created_at=now()))
            for perm in perms:
                conn.execute(m.principal_grant.insert().values(
                    principal_id=pid, company_id=cid, permission=perm))
            return pr.by_id(conn, pid)
        token = admin.add_principal(conn, name, perms, [cid])
        return pr.authenticate(conn, token)


def fresh(engine, who: dict) -> dict:
    with engine.connect() as conn:
        return pr.by_id(conn, who["id"])


@pytest.mark.postgres_only("roles and grants")
def test_manager_cannot_approve_add_person_but_bookkeeper_can_prepare(engine):
    manager = mkperson(engine, "MgrNoAdmin", ["view", "draft", "approve", "post",
                                              "reverse", "close_period", "export"])
    manager = fresh(engine, manager)
    with engine.connect() as conn:
        own = pr.owner(conn)
    card = approvals.propose(engine, REGISTRY.contracts["add_person"],
                             {"name": "Lee", "role": "viewer"}, principal=own)
    assert card.status == "card"
    with pytest.raises(Refusal) as exc:
        approvals.approve(engine, card.approval_id, card.digest, principal=manager)
    assert exc.value.code == "forbidden"
    with engine.connect() as conn:
        assert conn.execute(select(m.principal.c.id).where(m.principal.c.name == "Lee")).first() is None
    # a bookkeeper holds draft, so preparing the same card is allowed
    keeper = mkperson(engine, "BkPrep", ["view", "draft"])
    keeper = fresh(engine, keeper)
    card2 = approvals.propose(engine, REGISTRY.contracts["add_person"],
                              {"name": "Lee2", "role": "viewer"}, principal=keeper)
    assert card2.status == "card"


@pytest.mark.postgres_only("roles and grants")
def test_duplicate_name_refused_case_insensitive_and_bad_role_refused(engine):
    from pydantic import ValidationError

    from erpclaw_core.administration import AddPerson

    with engine.connect() as conn:
        own = pr.owner(conn)
    card = approvals.propose(engine, REGISTRY.contracts["add_person"],
                             {"name": "Priya", "role": "bookkeeper"}, principal=own)
    out = approvals.approve(engine, card.approval_id, card.digest, principal=fresh(engine, own))
    assert out.status == "committed"
    # same name at the card
    with pytest.raises(Refusal) as exc:
        approvals.propose(engine, REGISTRY.contracts["add_person"],
                          {"name": "Priya", "role": "viewer"}, principal=fresh(engine, own))
    assert exc.value.code == "principal_exists"
    # another letter case at the card
    with pytest.raises(Refusal) as exc:
        approvals.propose(engine, REGISTRY.contracts["add_person"],
                          {"name": "PRIYA", "role": "viewer"}, principal=fresh(engine, own))
    assert exc.value.code == "principal_exists"
    # again at approval: a card made first, then the name taken before approval
    with engine.connect() as conn:
        own3 = pr.owner(conn)
    pending = approvals.propose(engine, REGISTRY.contracts["add_person"],
                                {"name": "DupAtApprove", "role": "viewer"}, principal=own3)
    with engine.begin() as conn:
        cid = company_ctx(conn).company_id
        admin.add_person(conn, "dupatapprove", "viewer", cid)
    decided = approvals.approve(engine, pending.approval_id, pending.digest, principal=fresh(engine, own3))
    assert decided.data.get("code") == "principal_exists"
    # a role outside the four is refused by the input model
    with pytest.raises(ValidationError):
        AddPerson.model_validate({"name": "X", "role": "admin"})
    with pytest.raises(ValidationError):
        approvals.propose(engine, REGISTRY.contracts["add_person"],
                          {"name": "X", "role": "admin"}, principal=fresh(engine, own))


def test_rights_to_approve_adds_reverse_only_for_undo_actions():
    assert pr.UNDO_ACTIONS == frozenset({"reverse_supplier_payment", "cancel_invoice", "reverse_payment",
                                         "cancel_stock_movement", "reverse_goods_received", "write_off_invoice",
                                         "reverse_tax_payment", "cancel_bill",
                                         "cancel_sales_order", "cancel_purchase_order", "cancel_purchase_receipt",
                                         "return_to_supplier",
                                         "record_supplier_credit", "reverse_landed_cost",
                                         "reverse_credit_note", "reverse_discount", "reverse_write_off",
                                         "reverse_refund",
                                         "reverse_journal", "reverse_expense", "reverse_transfer",
                                         "reverse_pay_run", "unlink_pay_run_payment"})
    for action in pr.UNDO_ACTIONS:
        assert pr.rights_to_approve(action) == ("approve", "post", "reverse")
    assert pr.rights_to_approve("add_person") == ("approve", "post", "administer_users")
    assert pr.rights_to_approve("close_year") == ("approve", "post", "close_period")
    for action in ("create_invoice", "record_payment", "pay_supplier", "add_customer", "get_metric"):
        assert pr.rights_to_approve(action) == ("approve", "post")


def test_cancel_invoice_needs_reverse_end_to_end(engine):
    with engine.connect() as conn:
        own = pr.owner(conn)
    made = approvals.propose(engine, REGISTRY.contracts["create_invoice"],
                             {"customer": "Acme Corporation",
                              "items": [{"item": "Copper Wire", "quantity": "2"}]}, principal=own)
    posted = approvals.approve(engine, made.approval_id, made.digest, principal=fresh(engine, own))
    assert posted.status == "committed"
    number = posted.data["number"]
    norev = mkperson(engine, "NoReverse", ["view", "draft", "approve", "post"])
    norev = fresh(engine, norev)
    cancel_card = approvals.propose(engine, REGISTRY.contracts["cancel_invoice"],
                                    {"invoice": number}, principal=fresh(engine, own))
    assert cancel_card.status == "card"
    before = snapshot(engine)
    with pytest.raises(Refusal) as exc:
        approvals.approve(engine, cancel_card.approval_id, cancel_card.digest, principal=norev)
    assert exc.value.code == "forbidden"
    assert snapshot(engine) == before
    withrev = mkperson(engine, "HasReverse", ["view", "draft", "approve", "post", "reverse"])
    withrev = fresh(engine, withrev)
    # the refused attempt left the card pending, so the same card commits for the allowed approver
    done = approvals.approve(engine, cancel_card.approval_id, cancel_card.digest, principal=withrev)
    assert done.status == "committed"
