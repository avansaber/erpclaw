"""Each broken statement raises and stores no card; each bad manifest list is refused at load."""
from __future__ import annotations

from decimal import Decimal

import pytest
from sqlalchemy import select, text

from erpclaw_core import door
from erpclaw_core import models as m
from erpclaw_core.contracts import ApprovalNeeds, Contract, Input, Preview, Result, Shown, WriteContract
from erpclaw_core.plugins import PluginRefused, Registry

from service_plugins import install
from standin import NEXT, PLANTED, reset
from test_plugins import plug


def _count(engine) -> int:
    with engine.connect() as conn:
        return conn.execute(text("SELECT count(*) FROM approval")).scalar_one()


def _install(engine, monkeypatch, amounts):
    reset()
    install(monkeypatch, engine, plug("plantedmoney", contracts=[PLANTED], approval_amounts=amounts))


def test_unknown_right_raises_and_stores_no_card(engine, monkeypatch):
    _install(engine, monkeypatch, [])
    before = _count(engine)
    NEXT["needs"] = ApprovalNeeds(rights=("no_such_right",))
    with pytest.raises(RuntimeError, match="unknown right"):
        door.act(engine, "planted_money", {"note": "bad-right"}, door.person(engine))
    assert _count(engine) == before


def test_unknown_approver_raises_and_stores_no_card(engine, monkeypatch):
    _install(engine, monkeypatch, [])
    before = _count(engine)
    NEXT["needs"] = ApprovalNeeds(approvers=("00000000-0000-0000-0000-000000000000",), waits_for="Ghost")
    with pytest.raises(RuntimeError, match="unknown principal"):
        door.act(engine, "planted_money", {"note": "bad-approver"}, door.person(engine))
    assert _count(engine) == before


def test_approvers_without_words_raise_and_store_no_card(engine, monkeypatch):
    _install(engine, monkeypatch, [])
    before = _count(engine)
    me = door.person(engine)["id"]
    NEXT["needs"] = ApprovalNeeds(approvers=(me,))
    with pytest.raises(RuntimeError, match="without waits_for"):
        door.act(engine, "planted_money", {"note": "no-words"}, door.person(engine))
    assert _count(engine) == before


def test_words_over_cap_raise_and_store_no_card(engine, monkeypatch):
    _install(engine, monkeypatch, [])
    before = _count(engine)
    me = door.person(engine)["id"]
    NEXT["needs"] = ApprovalNeeds(approvers=(me,), waits_for="w" * 501)
    with pytest.raises(RuntimeError, match="longer than"):
        door.act(engine, "planted_money", {"note": "long-words"}, door.person(engine))
    assert _count(engine) == before


def test_listed_without_amount_and_unlisted_with_amount_raise(engine, monkeypatch):
    _install(engine, monkeypatch, ["planted_money"])
    before = _count(engine)
    NEXT["needs"] = ApprovalNeeds(rights=("close_period",))
    with pytest.raises(RuntimeError, match="gave no amount"):
        door.act(engine, "planted_money", {"note": "listed-no-amount"}, door.person(engine))
    assert _count(engine) == before


def test_unlisted_with_amount_raises(engine, monkeypatch):
    _install(engine, monkeypatch, [])
    before = _count(engine)
    NEXT["needs"] = ApprovalNeeds(amount=Decimal("10.00"))
    with pytest.raises(RuntimeError, match="not listed in approval_amounts"):
        door.act(engine, "planted_money", {"note": "unlisted-amount"}, door.person(engine))
    assert _count(engine) == before


def test_amount_with_extra_places_raises_and_stores_no_card(engine, monkeypatch):
    _install(engine, monkeypatch, ["planted_money"])
    before = _count(engine)
    NEXT["needs"] = ApprovalNeeds(amount=Decimal("10.001"))
    with pytest.raises(RuntimeError, match="decimal places"):
        door.act(engine, "planted_money", {"note": "extra-places"}, door.person(engine))
    assert _count(engine) == before


class _In(Input):
    note: str = ""


def _preview(ctx, inp) -> Preview:
    sh = Shown(ctx.currency)
    sh.title("Other")
    return Preview(sh.card(), "t")


def _write(name: str, money: bool, amounts: tuple[str, ...] = ("total",)) -> WriteContract:
    return WriteContract(name, "extra", "write", "Planted.", _In, preview=_preview,
                         commit=lambda ctx, inp, key: Result("ok"), find_by_operation_key=lambda ctx, key: None,
                         read_set=lambda ctx, inp: [], moves_money=money, amounts=amounts)


def _read(name: str) -> Contract:
    return Contract(name, "extra", "read", "A read.", _In, run=lambda ctx, inp: Result("ok"))


def _fill(*extra):
    from erpclaw_core.plugins import REGISTRY

    Registry().fill([REGISTRY.plugins[n] for n in REGISTRY.order] + list(extra))


def test_load_refuses_unknown_name_not_own_write_and_no_money_write():
    with pytest.raises(PluginRefused, match="not one of its write contracts"):
        _fill(plug("extra", contracts=[_write("extra_money", True)], approval_amounts=["ghost_op"]))
    with pytest.raises(PluginRefused, match="not one of its write contracts"):
        _fill(plug("extra", contracts=[_read("extra_list")], approval_amounts=["extra_list"]))
    with pytest.raises(PluginRefused, match="not one of its write contracts"):
        _fill(plug("extra", contracts=[_write("extra_money", True)], approval_amounts=["create_invoice"]))
    # A listed write must declare an amount its card can require approval for, whether or not it moves money.
    with pytest.raises(PluginRefused, match="declares no amount"):
        _fill(plug("extra", contracts=[_write("extra_nomoney", False, ())], approval_amounts=["extra_nomoney"]))
    with pytest.raises(PluginRefused, match="declares no amount"):
        _fill(plug("extra", contracts=[_write("extra_money", True, ())], approval_amounts=["extra_money"]))


def test_load_accepts_listed_money_write_and_empty_list():
    _fill(plug("extra", contracts=[_write("extra_money", True)], approval_amounts=["extra_money"]))
    _fill(plug("extra", contracts=[_write("extra_money", True)]))
    # A write that posts nothing but declares an amount may be listed, as a sales order is.
    _fill(plug("extra", contracts=[_write("extra_nomoney", False)], approval_amounts=["extra_nomoney"]))
