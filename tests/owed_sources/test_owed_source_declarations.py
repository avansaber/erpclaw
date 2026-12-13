"""The voucher types that change what a supplier or a customer is owed, as the plugins declare them: equal to the
lists the engine held before, and to the database's two backstops; each refusal of the loader."""
from __future__ import annotations

import ast
import re
from pathlib import Path

import pytest
from pydantic import ValidationError

import service_plugins as sp  # tests/ is on the path (pytest rootdir)
from erpclaw_core import payables, plugins, receivables
from erpclaw_core.contracts import Service, ServiceModel
from erpclaw_core.declarations import OwedSource
from erpclaw_core.manifest import DIGEST_OPTIONAL, ServiceDecl
from erpclaw_core.plugins import REGISTRY, Plugin, PluginRefused, Registry, _check_set, owed_sources

ENGINE = Path(__file__).resolve().parents[2]
PAYABLE_BACKSTOP = ENGINE / ("plugins/erpclaw-purchases/src/erpclaw_purchases/migrations/versions/"
                                 "purchases_0010_revaluation_undo_source.py")
SALES_BACKSTOP = ENGINE / ("plugins/erpclaw-sales/src/erpclaw_sales/migrations/versions/"
                           "sales_0022_revaluation_undo_source.py")
REVALUATION = {"currency_revaluation", "currency_revaluation_undo"}

PAYABLE = {"opening", "stock_goods_received", "stock_goods_received:reversal", "supplier_payment",
           "supplier_payment:reversal", "supplier_bill", "supplier_bill:reversal", "supplier_credit"} | REVALUATION
ITEMS = {"stock_goods_received", "opening", "supplier_bill"}
RECEIVABLE = {"opening", "sales_invoice", "sales_payment", "sales_payment:reversal", "sales_credit_note",
              "sales_invoice:reversal", "sales_discount", "sales_write_off", "sales_refund",
              "sales_credit_note:reversal", "sales_discount:reversal", "sales_write_off:reversal",
              "sales_refund:reversal"} | REVALUATION


def _by_owner(side: str) -> dict[str, set[tuple[str, bool]]]:
    out: dict[str, set[tuple[str, bool]]] = {}
    for owner, decl in owed_sources(side):
        out.setdefault(owner, set()).add((decl.voucher_type, decl.item))
    return out


def _backstop(path: Path, function: str) -> set[str]:
    """The voucher types named in the IN list of one trigger function's text."""
    text = "".join(n.value for n in ast.walk(ast.parse(path.read_text()))
                   if isinstance(n, ast.Constant) and isinstance(n.value, str))
    body = text.split(f"FUNCTION {function}()", 1)[1]
    listed = body.split("voucher_type IN (", 1)[1].split(")", 1)[0]
    return set(re.findall(r"'([^']+)'", listed))


def test_each_owner_declares_the_lists_the_engine_held():
    assert _by_owner("payable") == {
        "core": {("opening", True), ("supplier_payment", False), ("supplier_payment:reversal", False)},
        "stock": {("stock_goods_received", True), ("stock_goods_received:reversal", False)},
        "purchases": {("supplier_bill", True), ("supplier_bill:reversal", False),
                      ("supplier_credit", False)},
        "currency": {(v, False) for v in REVALUATION}}
    assert _by_owner("receivable") == {
        "core": {("opening", False)},
        "currency": {(v, False) for v in REVALUATION},
        "sales": {(v, False) for v in ("sales_invoice", "sales_invoice:reversal", "sales_payment",
                                       "sales_payment:reversal", "sales_credit_note", "sales_discount",
                                       "sales_write_off", "sales_refund", "sales_credit_note:reversal",
                                       "sales_discount:reversal", "sales_write_off:reversal",
                                       "sales_refund:reversal")}}


def test_the_readers_give_the_declared_lists():
    assert set(payables.payable_sources()) == PAYABLE and len(payables.payable_sources()) == len(PAYABLE)
    assert set(payables.item_sources()) == ITEMS
    assert payables.writers() == ("core", "stock", "purchases")
    assert set(receivables.sources()) == RECEIVABLE


def test_a_registry_bound_for_one_contract_leaves_the_declared_lists_whole(monkeypatch):
    """A caller that binds a core-only registry of its own (as the pure contract tests do) still finds the delivery
    and bill types, as it found them in the fixed lists."""
    core_only = Registry()  # not filled: a fill wraps core's own contracts again
    core_only.plugins["core"] = REGISTRY.plugins["core"]
    core_only.order.append("core")
    monkeypatch.setattr(plugins, "REGISTRY", core_only)
    assert set(payables.payable_sources()) == PAYABLE
    assert set(payables.item_sources()) == ITEMS
    assert payables.writers() == ("core", "stock", "purchases")
    assert set(receivables.sources()) == RECEIVABLE


def test_the_database_backstops_hold_the_same_types_beside_the_opening_rule():
    assert _backstop(PAYABLE_BACKSTOP, "erpclaw_payable_source") == PAYABLE - {"opening"}
    assert _backstop(SALES_BACKSTOP, "erpclaw_receivable_source") == RECEIVABLE - {"opening"}


def test_the_fixed_lists_are_gone():
    assert not any(hasattr(payables, name) for name in ("PAYABLE_SOURCES", "ITEM_SOURCES", "WRITERS"))
    assert not hasattr(receivables, "SOURCES")


def test_an_owed_source_is_strict_and_given_by_name_or_position():
    assert OwedSource("supplier_bill", "payable", item=True) == OwedSource(
        voucher_type="supplier_bill", side="payable", item=True)
    with pytest.raises(ValidationError):
        OwedSource("supplier_bill", "owed")
    with pytest.raises(ValidationError):
        OwedSource("supplier_bill", "payable", extra=True)
    with pytest.raises(ValidationError):
        OwedSource("supplier_bill", "payable").item = True  # frozen


def test_the_two_fields_are_left_out_of_the_digest_while_empty():
    assert DIGEST_OPTIONAL[-2:] == ("owed_sources", "cancel_check")
    plain = sp.manifest("owed_probe", voucher_types=["probe_bill"])
    assert plain.digest() == sp.manifest("owed_probe", voucher_types=["probe_bill"], owed_sources=[],
                                         cancel_check=None).digest()
    assert plain.digest() != sp.manifest("owed_probe", voucher_types=["probe_bill"],
                                         owed_sources=[OwedSource("probe_bill", "payable")]).digest()


# --- the loader's refusals --------------------------------------------------------------------------------------------

def _loaded() -> list[Plugin]:
    return [REGISTRY.plugins[n] for n in REGISTRY.order]


def _planted(name: str = "owed_probe", **over) -> Plugin:
    fields = dict(voucher_types=["probe_bill"])
    fields.update(over)
    return Plugin(manifest=sp.manifest(name, **fields), kind="business-module", artifact_digest="0" * 64)


def _refused(*plugins: Plugin) -> str:
    with pytest.raises(PluginRefused) as e:
        Registry().fill(_loaded() + list(plugins))
    return str(e.value)


def test_a_plugin_declares_its_own_types_and_their_reversals():
    Registry().fill(_loaded() + [_planted(owed_sources=[OwedSource("probe_bill", "payable", item=True),
                                                        OwedSource("probe_bill:reversal", "payable"),
                                                        OwedSource("probe_bill", "receivable")])])


@pytest.mark.parametrize("decls,words", [
    ([OwedSource("journal", "payable")], "owed source journal is not one of its voucher types"),
    ([OwedSource("probe_bill:undo", "payable")], "owed source probe_bill:undo is not one of its voucher types"),
    ([OwedSource("probe_bill", "receivable", item=True)], "owed source probe_bill (receivable) opens an item"),
    ([OwedSource("probe_bill:reversal", "payable", item=True)],
     "owed source probe_bill:reversal (payable) opens an item"),
    ([OwedSource("probe_bill", "payable"), OwedSource("probe_bill", "payable", item=True)],
     "declares owed source probe_bill (payable) twice"),
])
def test_each_owed_source_refusal(decls, words):
    assert words in _refused(_planted(owed_sources=decls))


def test_one_owner_for_each_type_and_side():
    """A second plugin cannot name another plugin's voucher type (each type has one owner, and an owed source is
    one of its own types), so the set check is seen on its own here."""
    first = _planted("owed_first", owed_sources=[OwedSource("probe_bill", "payable")])
    second = _planted("owed_second", voucher_types=[], owed_sources=[OwedSource("probe_bill", "payable")])
    with pytest.raises(PluginRefused) as e:
        _check_set(_loaded() + [first, second])
    assert "owed source probe_bill (payable) is already declared by owed_first" in str(e.value)
    other_side = _planted("owed_second", voucher_types=[], owed_sources=[OwedSource("probe_bill", "receivable")])
    _check_set(_loaded() + [first, other_side])
    with pytest.raises(PluginRefused) as e:
        _check_set(_loaded() + [_planted("owed_second", voucher_types=[],
                                         owed_sources=[OwedSource("supplier_payment", "payable")])])
    assert "owed source supplier_payment (payable) is already declared by core" in str(e.value)


class CheckIn(ServiceModel):
    kind: str
    document_id: str
    number: str


class CheckOut(ServiceModel):
    allow: bool
    text: str


class OtherIn(ServiceModel):
    date: str


class OtherOut(ServiceModel):
    count: int


def _checking(name: str, effect: str = "read", inp=CheckIn, out=CheckOut, declared: str | None = None) -> Plugin:
    service = Service(name, effect, inp, out, lambda ctx, i: {"allow": True, "text": ""})
    return Plugin(manifest=sp.manifest("owed_probe", services=[ServiceDecl(name=name, effect=effect)],
                                       cancel_check=declared or name),
                  kind="business-module", services=[service], artifact_digest="0" * 64)


def test_a_cancel_check_is_one_of_its_read_services_with_the_document_in_and_allow_and_text_out():
    Registry().fill(_loaded() + [_checking("may_cancel")])


@pytest.mark.parametrize("plugin,words", [
    (lambda: _checking("may_cancel", declared="other_read"), "cancel check other_read is not one of its read services"),
    (lambda: _checking("may_cancel", effect="write"), "cancel check may_cancel is not one of its read services"),
    (lambda: _checking("may_cancel", inp=OtherIn), "does not take a document's kind, id and number"),
    (lambda: _checking("may_cancel", out=OtherOut), "answers no allow and text"),
])
def test_each_cancel_check_refusal(plugin, words):
    assert words in _refused(plugin())
