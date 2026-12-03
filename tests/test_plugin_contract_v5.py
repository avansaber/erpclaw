"""The frozen names of plugin/5.

Each frozen name is in the code. The code may hold more: later versions only
add. The engine offers plugin/5 or later. Each first-party manifest declares
a version that the engine has.
"""
from __future__ import annotations

import dataclasses
import inspect
import json
import re
from pathlib import Path

import pytest

from erpclaw_core.common import Ctx
from erpclaw_core.contracts import ApprovalNeeds, Contract, Preview, Service, WriteContract
from erpclaw_core.declarations import (AreaDecl, DocumentDecl, DueBatch, DueWork, ExportFile, OwedSource, Poll,
                                       PostingType, Report, RoleDecl, ToolPlace)
from erpclaw_core.manifest import (DIGEST_OPTIONAL, EFFECTS, SERVICE_EFFECTS, Capabilities, Events, Manifest,
                                   ServiceDecl, SlotDecl, Source)
from erpclaw_core.plugins import PLUGIN_CONTRACT, REGISTRY, SLOTS, Plugin, call_service, load_plugins

PATH = Path(__file__).parent / "contracts" / "plugin" / "v5" / "contract_interface.json"


def _frozen() -> dict:
    fx = json.loads(PATH.read_text())
    assert fx["contract"] == "plugin/5" and fx["part"] == "contract" and fx["name"] == PATH.stem
    assert "expect" in fx and "note" in fx
    return fx["expect"]


def _version_number(version: str) -> int:
    hit = re.match(r"plugin/(\d+)$", version)
    assert hit, f"no version in {version}"
    return int(hit.group(1))


def _fields(cls) -> list[str]:
    if dataclasses.is_dataclass(cls):
        return [f.name for f in dataclasses.fields(cls)]
    return list(cls.model_fields.keys())


def _code_sets() -> dict[str, list[str]]:
    contract_names = _fields(Contract)
    return {
        "manifest_fields": _fields(Manifest),
        "manifest_optional": list(DIGEST_OPTIONAL),
        "source_fields": _fields(Source),
        "events_fields": _fields(Events),
        "slot_decl_fields": _fields(SlotDecl),
        "capabilities_fields": _fields(Capabilities),
        "service_decl_fields": _fields(ServiceDecl),
        "area_decl_fields": _fields(AreaDecl),
        "tool_place_fields": _fields(ToolPlace),
        "posting_type_fields": _fields(PostingType),
        "role_decl_fields": _fields(RoleDecl),
        "document_decl_fields": _fields(DocumentDecl),
        "due_work_fields": _fields(DueWork),
        "due_batch_fields": _fields(DueBatch),
        "poll_fields": _fields(Poll),
        "owed_source_fields": _fields(OwedSource),
        "report_fields": _fields(Report),
        "export_file_fields": _fields(ExportFile),
        "plugin_fields": _fields(Plugin),
        "contract_fields": contract_names,
        "write_contract_adds": [n for n in _fields(WriteContract) if n not in contract_names],
        "preview_fields": _fields(Preview),
        "approval_needs_fields": _fields(ApprovalNeeds),
        "ctx_fields": _fields(Ctx),
        "service_fields": _fields(Service),
        "contract_effects": list(EFFECTS),
        "service_effects": list(SERVICE_EFFECTS),
        "slots": sorted(SLOTS.keys()),
        "call_service": list(inspect.signature(call_service).parameters.keys()),
        "register_check": [p for p in inspect.signature(Ctx.register_check).parameters.keys() if p != "self"],
    }


def check_frozen(frozen: dict, code: dict[str, list[str]]) -> None:
    """Each frozen list is held by the code, and each of its names is in the code's list."""
    for key, names in sorted(frozen.items()):
        if key == "PLUGIN_CONTRACT":
            continue
        assert key in code, f"frozen lists {key} with no code to hold it"
        missing = [n for n in names if n not in code[key]]
        assert not missing, f"frozen {key} lacks in code: {', '.join(sorted(missing))}"


def test_frozen_names_are_in_code():
    check_frozen(_frozen(), _code_sets())


def test_engine_offers_plugin_5_or_later():
    assert _version_number(PLUGIN_CONTRACT) >= _version_number(_frozen()["PLUGIN_CONTRACT"]), (
        f"the engine offers {PLUGIN_CONTRACT}, older than the frozen plugin/5")


def test_manifests_declare_a_version_the_engine_has():
    load_plugins()
    assert REGISTRY.plugins
    engine = _version_number(PLUGIN_CONTRACT)
    for name in sorted(REGISTRY.plugins.keys()):
        declared = REGISTRY.plugins[name].manifest.plugin_contract
        assert _version_number(declared) <= engine, (
            f"plugin {name} declares {declared} but the engine offers {PLUGIN_CONTRACT}")


def test_planted_removal_fails():
    frozen = dict(_frozen())
    frozen["manifest_fields"] = list(frozen["manifest_fields"]) + ["planted_missing_xyz"]
    with pytest.raises(AssertionError, match="planted_missing_xyz"):
        check_frozen(frozen, _code_sets())
