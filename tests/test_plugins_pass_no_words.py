"""Plugins stop passing the owner's words to the core

The model reads the sentence now. The plugins pass no synonyms, no plain
names, and no resolution marks. Same actions, same fields, same cards.
"""
from __future__ import annotations

from pathlib import Path
import typing

import pytest
from pydantic import BaseModel, Field
from typing import Annotated


def _registry():
    from erpclaw_core.plugins import REGISTRY, load_plugins

    load_plugins()
    return REGISTRY


def _non_core_contracts():
    reg = _registry()
    return sorted(n for n, c in reg.contracts.items() if reg.contract_plugin[n] != "core")


def _non_core_metrics():
    from erpclaw_core.plugins import REGISTRY

    _registry()
    return sorted(n for n in REGISTRY.metrics if REGISTRY.metric_plugin[n] != "core")


def test_plugins_load_with_expected_plugins():
    from erpclaw_core.plugins import REGISTRY, load_plugins

    load_plugins()
    assert set(REGISTRY.plugins) >= {"sales", "stock", "manufacturing", "email", "email_folder"}


@pytest.mark.parametrize("name", _non_core_contracts())
def test_plugin_action_passes_no_words(name):
    reg = _registry()
    contract = reg.contracts[name]
    assert getattr(contract, "synonyms", ()) in ((), [], None) or tuple(getattr(contract, "synonyms", ()) or ()) == ()
    assert getattr(contract, "plain", "") == ""
    assert getattr(contract, "planned_name", "") == ""


@pytest.mark.parametrize("name", _non_core_metrics())
def test_plugin_figure_passes_no_words(name):
    from erpclaw_core.plugins import REGISTRY

    _registry()
    metric = REGISTRY.metrics[name]
    synonyms = getattr(metric, "synonyms", ())
    assert tuple(synonyms or ()) == ()


def _marks_in_model(model: type[BaseModel], seen: set | None = None, prefix: str = "") -> list[str]:
    """Paths of fields whose metadata carries a dict with the key ``erpclaw``.

    Walks nested input models and lists at any depth so a mark hidden in a
    line model or an optional branch is still found.
    """
    if seen is None:
        seen = set()
    if model in seen:
        return []
    seen.add(model)
    found: list[str] = []
    fields = getattr(model, "model_fields", {})
    for field_name, field in fields.items():
        for item in getattr(field, "metadata", ()):
            if isinstance(item, dict) and "erpclaw" in item:
                found.append(f"{prefix}{model.__name__}.{field_name}")
        for nested in _nested_models(field.annotation):
            found.extend(_marks_in_model(nested, seen, prefix=f"{prefix}{model.__name__}.{field_name}."))
    return found


def _nested_models(annotation) -> list[type[BaseModel]]:
    """BaseModel subclasses reachable through an annotation (lists, unions, optionals)."""
    out: list[type[BaseModel]] = []
    seen_ids: set[int] = set()

    def visit(node) -> None:
        if node is None:
            return
        if isinstance(node, type) and issubclass(node, BaseModel):
            if id(node) not in seen_ids:
                seen_ids.add(id(node))
                out.append(node)
            return
        for arg in typing.get_args(node):
            visit(arg)

    visit(annotation)
    return out


def _non_core_input_models() -> list[type[BaseModel]]:
    reg = _registry()
    models: list[type[BaseModel]] = []
    for name, contract in reg.contracts.items():
        if reg.contract_plugin[name] == "core":
            continue
        model = getattr(contract, "input_model", None)
        if isinstance(model, type) and issubclass(model, BaseModel) and model not in models:
            models.append(model)
    return models


def test_plugin_input_models_carry_no_resolution_marks():
    violations: list[str] = []
    for model in _non_core_input_models():
        violations.extend(_marks_in_model(model))
    assert violations == []


def test_no_word_text_in_plugin_sources():
    root = Path(__file__).resolve().parents[1] / "plugins"
    needles = ("resolution_field", "_mark(", "synonyms=", "plain=", "planned_name=")
    hits: list[str] = []
    for path in sorted(root.rglob("*.py")):
        text = path.read_text(encoding="utf-8")
        for needle in needles:
            if needle in text:
                hits.append(f"{path.relative_to(root)}: {needle}")
    assert hits == []


def test_walker_catches_a_planted_marked_field():
    class Planted(BaseModel):
        item: Annotated[str, {"erpclaw": {"kind": "item"}}] = Field(description="planted")

    assert _marks_in_model(Planted) == ["Planted.item"]
