"""Tag values for another app's approved card."""
from __future__ import annotations

from typing import Annotated

from pydantic import BeforeValidator, ConfigDict, Field, field_validator

from . import dimension_contracts as tags
from .common import Ctx, Refusal
from .contracts import Service, ServiceModel
from .dimensions import KIND_NAME_MAX, VALUE_NAME_MAX
from .makers import card_plugin
from .previews import CardRow


class DimensionValueIn(ServiceModel):
    model_config = ConfigDict(str_strip_whitespace=True)

    kind: str = Field(min_length=1, max_length=KIND_NAME_MAX)
    name: str = Field(min_length=1, max_length=VALUE_NAME_MAX)
    code: Annotated[str | None, Field(max_length=10), BeforeValidator(tags._blank_code_none)] = None
    make_kind: bool = False

    @field_validator("kind", "name")
    @classmethod
    def reject_nul(cls, value: str) -> str:
        if "\x00" in value:
            raise ValueError("A tag name cannot contain a NUL character.")
        return value


class DimensionValueOut(ServiceModel):
    kind_id: str | None
    kind: str
    kind_made: bool
    value_id: str | None
    name: str
    code: str | None
    read_set: list[tuple[str, str]]
    card_rows: list[CardRow]


def preview_dimension_value(ctx: Ctx, inp: DimensionValueIn) -> dict:
    try:
        kind = tags._resolve_kind(ctx, inp.kind)
    except Refusal as refusal:
        if refusal.code != "dimension_kind_unknown" or not inp.make_kind:
            raise
        tags._check_kind_free(ctx, inp.kind)
        kind = None
    tags._check_value(ctx, kind, inp.name, inp.code)

    read_set = [["company", ctx.company_id]]
    if kind is None:
        kind_id, name = None, inp.kind
        kind_row = {"label": "Kind", "value": f"{name} (new)"}
    else:
        kind_id, name = kind["id"], kind["name"]
        kind_row = {"label": "Existing kind", "value": name}
        read_set.append(["dimension_type", kind_id])
    rows = [kind_row, {"label": "Value", "value": inp.name}]
    if inp.code is not None:
        rows.append({"label": "Code", "value": inp.code})
    return {"kind_id": kind_id, "kind": name, "kind_made": kind is None, "value_id": None,
            "name": inp.name, "code": inp.code, "read_set": read_set, "card_rows": rows}


def make_dimension_value(ctx: Ctx, inp: DimensionValueIn) -> dict:
    out = preview_dimension_value(ctx, inp)
    caller = card_plugin(ctx)
    if out["kind_made"]:
        out["kind_id"] = tags._write_tag(ctx, out["kind"], None, caller=caller)
    kind = {"id": out["kind_id"], "name": out["kind"]}
    out["value_id"] = tags._write_tag(ctx, inp.name, inp.code, kind=kind, caller=caller)
    return out


SERVICES = [
    Service("preview_dimension_value", "read", DimensionValueIn, DimensionValueOut, preview_dimension_value),
    Service("make_dimension_value", "write", DimensionValueIn, DimensionValueOut, make_dimension_value),
]
