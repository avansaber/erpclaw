"""Joining a plugin's modules: one call joins every module's parts in name order."""
from __future__ import annotations

import importlib
import sys
import textwrap

import pytest

from erpclaw_core.module_registry import Joined, join_modules


@pytest.fixture
def planted(tmp_path, monkeypatch):
    """A folder for planted packages, importable, with every import it caused forgotten after."""
    monkeypatch.syspath_prepend(str(tmp_path))
    before = set(sys.modules)
    yield tmp_path
    importlib.invalidate_caches()
    for name in [n for n in sys.modules if n not in before]:
        del sys.modules[name]


def _plant(root, name, modules):
    package = root / name
    package.mkdir()
    (package / "__init__.py").write_text("")
    for stem, body in modules.items():
        (package / f"{stem}.py").write_text(textwrap.dedent(body))
    importlib.invalidate_caches()
    return package


def _forget(prefix):
    for name in [n for n in sys.modules if n == prefix or n.startswith(prefix + ".")]:
        del sys.modules[name]
    importlib.invalidate_caches()


HEAD = "from types import SimpleNamespace\nimport order_probe\n"


def test_parts_join_in_module_order(planted):
    (planted / "order_probe.py").write_text("order = []\n")
    package = _plant(planted, "joined_two", {
        "zeta": HEAD + 'order_probe.order.append("zeta")\n'
                       'CONTRACTS = [SimpleNamespace(name="zeta_make")]\n'
                       'SERVICES = [SimpleNamespace(name="zeta_read")]\n'
                       'DECLARES = {"tools": ["zeta_tool"], "areas": {"zeta": "Zeta work"},\n'
                       '            "setup_action": "zeta_setup"}\n',
        "alpha": HEAD + 'order_probe.order.append("alpha")\n'
                        'CONTRACTS = [SimpleNamespace(name="alpha_make")]\n'
                        'SERVICES = [SimpleNamespace(name="alpha_read")]\n'
                        'DECLARES = {"tools": ["alpha_tool"], "areas": {"alpha": "Alpha work"},\n'
                        '            "poll": "alpha_poll"}\n',
        "plain": '"A module with no parts."\n',
        "_helper": 'from types import SimpleNamespace\n'
                   'CONTRACTS = [SimpleNamespace(name="hidden")]\n',
    })
    sub = package / "migrations"
    sub.mkdir()
    (sub / "__init__.py").write_text("CONTRACTS = []\n")
    joined = join_modules("joined_two")
    assert isinstance(joined, Joined)
    assert [c.name for c in joined.contracts] == ["alpha_make", "zeta_make"]
    assert [s.name for s in joined.services] == ["alpha_read", "zeta_read"]
    assert joined.contracts is joined.parts["CONTRACTS"]
    assert joined.services is joined.parts["SERVICES"]
    assert joined.declares == {"tools": ["alpha_tool", "zeta_tool"],
                               "areas": {"alpha": "Alpha work", "zeta": "Zeta work"},
                               "poll": "alpha_poll", "setup_action": "zeta_setup"}
    assert sys.modules["order_probe"].order == ["alpha", "zeta"]
    assert "joined_two.plain" in sys.modules
    assert "joined_two._helper" not in sys.modules
    assert "joined_two.migrations" not in sys.modules


def test_dict_key_twice_raises(planted):
    _plant(planted, "joined_map", {
        "alpha": 'DECLARES = {"areas": {"desk": "Alpha desk"}}\n',
        "beta": 'DECLARES = {"areas": {"desk": "Beta desk"}}\n',
    })
    with pytest.raises(ImportError) as exc:
        join_modules("joined_map")
    assert "areas" in str(exc.value)
    assert "joined_map.alpha" in str(exc.value)
    assert "joined_map.beta" in str(exc.value)


def test_single_value_twice_raises(planted):
    _plant(planted, "joined_single", {
        "alpha": 'DECLARES = {"poll": "alpha_poll"}\n',
        "beta": 'DECLARES = {"poll": "beta_poll"}\n',
    })
    with pytest.raises(ImportError) as exc:
        join_modules("joined_single")
    assert "poll" in str(exc.value)
    assert "joined_single.alpha" in str(exc.value)
    assert "joined_single.beta" in str(exc.value)


def test_mixed_shapes_raise(planted):
    _plant(planted, "joined_mixed", {
        "alpha": 'DECLARES = {"tools": ["alpha_tool"]}\n',
        "beta": 'DECLARES = {"tools": {"beta": "Beta tool"}}\n',
    })
    with pytest.raises(ImportError) as exc:
        join_modules("joined_mixed")
    assert "tools" in str(exc.value)
    assert "joined_mixed.alpha" in str(exc.value)
    assert "joined_mixed.beta" in str(exc.value)


def test_contract_name_twice_raises(planted):
    _plant(planted, "joined_contract", {
        "alpha": 'from types import SimpleNamespace\n'
                 'CONTRACTS = [SimpleNamespace(name="make_tea")]\n',
        "beta": 'from types import SimpleNamespace\n'
                'CONTRACTS = [SimpleNamespace(name="make_tea")]\n',
    })
    with pytest.raises(ImportError) as exc:
        join_modules("joined_contract")
    assert "make_tea" in str(exc.value)
    assert "joined_contract.alpha" in str(exc.value)
    assert "joined_contract.beta" in str(exc.value)


def test_service_name_twice_raises(planted):
    _plant(planted, "joined_service", {
        "alpha": 'from types import SimpleNamespace\n'
                 'SERVICES = [SimpleNamespace(name="tea_stock")]\n',
        "beta": 'from types import SimpleNamespace\n'
                'SERVICES = [SimpleNamespace(name="tea_stock")]\n',
    })
    with pytest.raises(ImportError) as exc:
        join_modules("joined_service")
    assert "tea_stock" in str(exc.value)
    assert "joined_service.alpha" in str(exc.value)
    assert "joined_service.beta" in str(exc.value)


def test_removed_module_loses_its_parts(planted):
    package = _plant(planted, "joined_cut", {
        "alpha": 'from types import SimpleNamespace\n'
                 'CONTRACTS = [SimpleNamespace(name="alpha_make")]\n'
                 'DECLARES = {"tools": ["alpha_tool"]}\n',
        "beta": 'from types import SimpleNamespace\n'
                'CONTRACTS = [SimpleNamespace(name="beta_make")]\n'
                'DECLARES = {"tools": ["beta_tool"]}\n',
    })
    assert [c.name for c in join_modules("joined_cut").contracts] == ["alpha_make", "beta_make"]
    (package / "beta.py").unlink()
    _forget("joined_cut")
    joined = join_modules("joined_cut")
    assert [c.name for c in joined.contracts] == ["alpha_make"]
    assert joined.declares == {"tools": ["alpha_tool"]}


def test_registered_name_is_skipped(planted):
    _plant(planted, "joined_own", {
        "alpha": 'from types import SimpleNamespace\n'
                 'CONTRACTS = [SimpleNamespace(name="make_tea"), SimpleNamespace(name="make_coffee")]\n',
        "beta": 'from types import SimpleNamespace\n'
                'CONTRACTS = [SimpleNamespace(name="make_cake")]\n',
    })
    joined = join_modules("joined_own", registered={"make_coffee"})
    assert [c.name for c in joined.contracts] == ["make_tea", "make_cake"]


def test_registered_name_twice_is_skipped(planted):
    _plant(planted, "joined_own_twice", {
        "alpha": 'from types import SimpleNamespace\n'
                 'CONTRACTS = [SimpleNamespace(name="make_tea")]\n',
        "beta": 'from types import SimpleNamespace\n'
                'CONTRACTS = [SimpleNamespace(name="make_tea")]\n',
    })
    joined = join_modules("joined_own_twice", registered={"make_tea"})
    assert joined.contracts == []


def test_extra_parts_join(planted):
    _plant(planted, "joined_extra", {
        "alpha": 'from types import SimpleNamespace\n'
                 'CONTRACTS = [SimpleNamespace(name="alpha_make")]\n'
                 'SLOT_FILLERS = [SimpleNamespace(name="alpha_fill")]\n',
        "beta": 'from types import SimpleNamespace\n'
                'SLOT_FILLERS = [SimpleNamespace(name="beta_fill")]\n',
    })
    joined = join_modules("joined_extra", parts=("CONTRACTS", "SERVICES", "SLOT_FILLERS"))
    assert [c.name for c in joined.contracts] == ["alpha_make"]
    assert joined.services == []
    assert [f.name for f in joined.parts["SLOT_FILLERS"]] == ["alpha_fill", "beta_fill"]


def test_plain_module_without_package_path(planted):
    _plant(planted, "joined_plain", {
        "alpha": 'from types import SimpleNamespace\n'
                 'CONTRACTS = [SimpleNamespace(name="alpha_make")]\n',
        "beta": 'from types import SimpleNamespace\n'
                'CONTRACTS = [SimpleNamespace(name="beta_make")]\n',
    })
    plain = importlib.import_module("joined_plain.__init__")
    assert getattr(plain, "__path__", None) is None
    joined = join_modules("joined_plain.__init__")
    assert [c.name for c in joined.contracts] == ["alpha_make", "beta_make"]
