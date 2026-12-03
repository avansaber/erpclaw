"""Planted plugins, each failing one check with its line.

Owner: core. Level: 3 (the contract kit).
"""
from __future__ import annotations

from erpclaw_core.declarations import AreaDecl, DocumentDecl, RoleDecl
from erpclaw_core.plugins import PLUGIN_CONTRACT

from erpclaw_plugin_kit import check_alone, check_manifest, check_scenarios
from erpclaw_plugin_kit.target import Target

from tests.kit.planted import contract, plug, refused_target, target


def test_another_publisher_table_without_prefix_fails_check_1():
    plugin = plug("extra", publisher="Other", owned_tables=["ledger_extra"])
    problems = check_manifest.run(target(plugin), None)
    assert "table ledger_extra is not extra and does not begin with extra_" in problems


def test_other_names_without_prefix_fail_check_1():
    plugin = plug("extra", publisher="Other", plugin_contract=PLUGIN_CONTRACT, owned_tables=["extra_ok"],
                  voucher_types=["invoice"], metrics=["extra_m", "sales_total"],
                  contracts=[contract("extra_list", "extra"), contract("list_all", "extra")],
                  areas=[AreaDecl(key="extra_area", words="Extra", place=1), AreaDecl(key="bank", words="Bank", place=2)],
                  account_roles=[RoleDecl(name="extra_role"), RoleDecl(name="cash")],
                  documents=[DocumentDecl(kind="receipt", series="EXR", model="extra_receipt")],
                  reports=["extra_report"], export_files=["extra_file", "ledger_csv"])
    assert check_manifest.run(target(plugin), None) == [
        "voucher type invoice is not extra and does not begin with extra_",
        "contract list_all is not extra and does not begin with extra_",
        "metric sales_total is not extra and does not begin with extra_",
        "area bank is not extra and does not begin with extra_",
        "account role cash is not extra and does not begin with extra_",
        "document kind receipt is not extra and does not begin with extra_",
        "export file ledger_csv is not extra and does not begin with extra_",
    ]


def test_a_contract_version_newer_than_the_engine_fails_check_1():
    newer = f"plugin/{int(PLUGIN_CONTRACT.partition('/')[2]) + 1}"
    plugin = plug("extra", plugin_contract=newer)
    assert check_manifest.run(target(plugin), None) == [
        f"needs plugin contract {newer}, which is newer than this engine offers"]


def test_another_publisher_before_plugin_5_fails_check_1():
    plugin = plug("extra", publisher="Other", plugin_contract="plugin/4")
    assert check_manifest.run(target(plugin), None) == [
        "contract version plugin/4 is older than plugin/5, the first contract for other publishers"]


def test_another_publisher_with_prefixed_names_on_plugin_5_passes_check_1():
    plugin = plug("extra", publisher="Other", plugin_contract="plugin/5", owned_tables=["extra", "extra_ledger"],
                  contracts=[contract("extra_list", "extra")])
    assert check_manifest.run(target(plugin), None) == []


def test_our_own_plugin_on_an_older_contract_passes_check_1():
    assert check_manifest.run(target(plug("extra", plugin_contract="plugin/1", owned_tables=["ledger"])), None) == []


def test_a_write_without_scenario_fails_check_4():
    plugin = plug("extra", contracts=[contract("extra_add", "extra", "write"),
                                      contract("extra_list", "extra", "read")])
    assert check_scenarios.run(target(plugin), None) == ["write action extra_add has no scenario"]


def test_a_scenario_for_no_contract_fails_check_4():
    plugin = plug("extra", contracts=[contract("extra_add", "extra", "write")])
    scenarios = {"extra_add": lambda engine: ({}, []), "extra_ghost": lambda engine: ({}, [])}
    assert check_scenarios.run(target(plugin, scenarios), None) == [
        "scenario extra_ghost names no contract of extra"]


def test_a_refused_load_is_the_problem_of_checks_1_2_and_4():
    refusal = "plugin extra: depends on missing, which is not loaded. Install missing."
    failed = refused_target(None, refusal)
    assert check_manifest.run(failed, None) == [refusal]
    assert check_alone.run(failed, None) == [refusal]
    assert check_scenarios.run(failed, None) == [refusal]


def test_a_scenarios_module_that_does_not_load_fails_check_4_with_one_line():
    plugin = plug("extra", contracts=[contract("extra_add", "extra", "write")])
    line = "extra_pkg.kit_scenarios does not load: ImportError: cannot import name 'gone'"
    assert check_scenarios.run(Target(plugin, loaded_alone=True, scenarios_error=line), None) == [line]


def test_check_2_names_a_plugin_that_was_not_loaded_alone():
    assert check_alone.run(Target(plug("extra"), {}, [], False, None), None) == [
        "plugin extra was not loaded alone"]


def test_a_plugin_whose_dependency_is_not_installed_fails_check_2_with_the_loader_refusal(tmp_path):
    import subprocess
    import sys
    from pathlib import Path

    import tests.kit.planted

    root = Path(tests.kit.planted.__file__).resolve().parents[2]
    (tmp_path / "lonely.py").write_text(
        "from tests.kit.planted import plug\n"
        "PLUGIN = plug('lonely', depends={'missing': '>=1'})\n", encoding="utf-8")
    (tmp_path / "run_check.py").write_text(
        "import sys\n"
        f"sys.path.insert(0, {str(root)!r})\n"
        "from erpclaw_plugin_kit.check_alone import run\n"
        "from erpclaw_plugin_kit.target import load_alone\n"
        f"target = load_alone(path={str(tmp_path)!r}, obj='lonely:PLUGIN')\n"
        "print(run(target, None)[0])\n", encoding="utf-8")
    proc = subprocess.run([sys.executable, "-I", str(tmp_path / "run_check.py")],
                          capture_output=True, text=True, timeout=120)
    assert proc.returncode == 0, proc.stderr
    assert proc.stdout.strip() == ("plugin lonely: depends on missing, which is not loaded. Install missing.")
