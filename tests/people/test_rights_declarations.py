"""Rights come from the manifests' declarations: the one right an action's
plugin declares for it, beyond approve and post."""
from __future__ import annotations

import service_plugins as sp
from erpclaw_core import principals as pr
from erpclaw_core.contracts import Contract, Input, Result
from erpclaw_core.plugins import Plugin, load_plugins


class _In(Input):
    pass


def _run(ctx, inp):
    return Result("planted", {}, [], [])


def _orchard() -> Plugin:
    contracts = [Contract("tend_trees", "orchard", "read", "Planted read.", _In, run=_run),
                 Contract("pick_fruit", "orchard", "read", "Planted read.", _In, run=_run)]
    return Plugin(
        manifest=sp.manifest(
            "orchard", contracts={c.name: c.effect for c in contracts},
            rights={"tend_trees": "close_period"}),
        kind="business-module", contracts=contracts, title="Orchard",
        adds="Fruit trees.", artifact_digest="0" * 64)


def test_a_planted_plugins_declared_right_is_asked_for_its_action(monkeypatch):
    load_plugins()
    sp.register(monkeypatch, _orchard())
    assert pr.rights_to_approve("tend_trees") == ("approve", "post", "close_period")
    assert pr.rights_to_approve("pick_fruit") == ("approve", "post")
    assert pr.rights_to_approve("no_such_action") == ("approve", "post")


def test_undo_actions_are_todays_eight():
    load_plugins()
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


def test_a_planted_reverse_right_joins_the_undo_view(monkeypatch):
    load_plugins()
    before = set(pr.UNDO_ACTIONS)
    contracts = [Contract("undo_harvest", "orchard", "read", "Planted read.", _In, run=_run)]
    sp.register(monkeypatch, Plugin(
        manifest=sp.manifest("orchard", contracts={"undo_harvest": "read"},
                             rights={"undo_harvest": "reverse"}),
        kind="business-module", contracts=contracts, title="Orchard",
        adds="Fruit trees.", artifact_digest="0" * 64))
    assert pr.UNDO_ACTIONS == frozenset(before | {"undo_harvest"})
    assert pr.rights_to_approve("undo_harvest") == ("approve", "post", "reverse")
