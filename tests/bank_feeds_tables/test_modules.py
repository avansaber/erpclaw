"""A module that defines DECLARES joins the plugin; doubles are refused at the join."""
from __future__ import annotations

import importlib
import sys

import erpclaw_bank_feeds as feeds

import pytest

from erpclaw_core.module_registry import join_modules


_READ = ('from erpclaw_core.contracts import Contract, Input, Result\n'
         'class In(Input):\n    pass\n'
         'CONTRACTS = [Contract("{tool}", "bank_feeds", "read", "a planted read", In, '
         'run=lambda ctx, inp: Result("ok"))]\n'
         'SERVICES = []\n'
         'DECLARES = {{"tool_areas": {{"{tool}": "bank_feeds"}}, "uses": [{uses}]}}\n')

_LOOKUP = ('from erpclaw_core.contracts import Service, ServiceModel\n'
           'class In(ServiceModel):\n    pass\n'
           'class Out(ServiceModel):\n    pass\n'
           'CONTRACTS = []\n'
           'SERVICES = [Service("a_lookup", "read", In, Out, lambda ctx, inp: Out())]\n'
           'DECLARES = {"uses": ["sales.voucher_numbers?"], "rights": ["read_lines"]}\n')

_POLL = 'CONTRACTS = []\nSERVICES = []\nDECLARES = {{"poll": "{poll}"}}\n'


def _forget(*names: str) -> None:
    for module in [m for m in sys.modules
                   if any(m == f"erpclaw_bank_feeds.{n}" for n in names)]:
        del sys.modules[module]


def test_planted_modules_join_in_name_order(tmp_path, monkeypatch):
    (tmp_path / "b_mod.py").write_text(_READ.format(tool="b_list", uses='"bank.open_lines"'))
    (tmp_path / "a_mod.py").write_text(_LOOKUP)
    (tmp_path / "plain.py").write_text("VALUE = 1\n")
    monkeypatch.setattr(feeds, "__path__", [str(tmp_path)])
    try:
        joined = join_modules("erpclaw_bank_feeds")
    finally:
        _forget("a_mod", "b_mod", "plain")
    assert [c.name for c in joined.contracts] == ["b_list"]
    assert [s.name for s in joined.services] == ["a_lookup"]
    assert joined.declares == {"tool_areas": {"b_list": "bank_feeds"},
                               "uses": ["sales.voucher_numbers?", "bank.open_lines"],
                               "rights": ["read_lines"]}


def test_a_doubled_contract_is_refused_at_the_join(tmp_path, monkeypatch):
    (tmp_path / "a_mod.py").write_text(_READ.format(tool="a_list", uses=""))
    (tmp_path / "b_mod.py").write_text(_READ.format(tool="a_list", uses=""))
    monkeypatch.setattr(feeds, "__path__", [str(tmp_path)])
    try:
        importlib.import_module("erpclaw_bank_feeds.a_mod")
        importlib.import_module("erpclaw_bank_feeds.b_mod")
        with pytest.raises(ImportError):
            join_modules("erpclaw_bank_feeds")
    finally:
        _forget("a_mod", "b_mod")


def test_a_doubled_single_value_is_refused_at_the_join(tmp_path, monkeypatch):
    (tmp_path / "a_mod.py").write_text(_POLL.format(poll="a_poll"))
    (tmp_path / "b_mod.py").write_text(_POLL.format(poll="b_poll"))
    monkeypatch.setattr(feeds, "__path__", [str(tmp_path)])
    try:
        with pytest.raises(ImportError):
            join_modules("erpclaw_bank_feeds")
    finally:
        _forget("a_mod", "b_mod")


def test_a_module_declaring_the_manifest_shapes_joins(tmp_path, monkeypatch):
    from erpclaw_core.declarations import DueWork, Poll, ToolPlace

    (tmp_path / "fetch_mod.py").write_text(
        "CONTRACTS = []\nSERVICES = []\n"
        "from erpclaw_core.declarations import DueWork, Poll, ToolPlace\n"
        'DECLARES = {"tool_areas": {"fetch_bank_lines": ToolPlace(area="bank_feeds", place=10)}, '
        '"rights": {"fetch_bank_lines": "view"}, '
        '"due_work": [DueWork(service="due_lines", batches=[])], '
        '"poll": Poll(read="fetch_bank_lines", calls=4, seconds=60)}\n')
    monkeypatch.setattr(feeds, "__path__", [str(tmp_path)])
    try:
        joined = join_modules("erpclaw_bank_feeds")
    finally:
        _forget("fetch_mod")
    assert joined.declares["tool_areas"] == {"fetch_bank_lines": ToolPlace(area="bank_feeds", place=10)}
    assert joined.declares["rights"] == {"fetch_bank_lines": "view"}
    assert joined.declares["due_work"] == [DueWork(service="due_lines", batches=[])]
    assert joined.declares["poll"] == Poll(read="fetch_bank_lines", calls=4, seconds=60)
