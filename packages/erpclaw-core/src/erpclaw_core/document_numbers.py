"""Each asked (voucher type, id) pair's document number, through the registry.

The core's own types through the core's lookup, the rest through the
owning plugin's `voucher_numbers` service among the services the caller
declares in its manifest's uses, asked in registry order and never
imported. A pair no lookup answers — another type, a missing row, a
switched-off plugin — stays out, and the caller keeps its fallback. The
caller's own service is never asked: its own numbers come from its own
module.
"""
from __future__ import annotations

from . import voucher_numbers as core_numbers
from .common import Ctx, Refusal
from .manifest import parse_use
from .plugins import REGISTRY, call_service

SERVICE = "voucher_numbers"


def _owners(caller: str) -> dict[str, str]:
    """Each voucher type's number lookup: only a type its own plugin lists
    in voucher_types is ever asked, and only through a service the caller
    declared. The core's own types are answered beside this map, through
    the core's lookup."""
    uses = {use for use, _ in map(parse_use, REGISTRY.plugins[caller].manifest.uses)}
    declared = {n for n in uses if n in REGISTRY.services and n != f"{caller}.{SERVICE}"}
    out: dict[str, str] = {}
    for plugin in REGISTRY.order:
        name = f"{plugin}.{SERVICE}"
        if name not in declared:
            continue
        for voucher_type in REGISTRY.plugins[plugin].manifest.voucher_types:
            out.setdefault(voucher_type, name)
    return out


def numbers_for(ctx: Ctx, caller: str, pairs: set[tuple[str, str]]) -> dict[tuple[str, str], str]:
    """Each asked pair's document number: the core's own pairs through the
    core's lookup, the rest fanned out by owning plugin through the
    caller's declared lookups. An empty ask answers empty; a pair whose
    plugin is switched off stays out."""
    out: dict[tuple[str, str], str] = {}
    if not pairs:
        return out
    core_wanted = {p for p in pairs if p[0] in core_numbers.VOUCHER_TYPES}
    if core_wanted:
        out.update(core_numbers.numbers_for_pairs(ctx, core_wanted))
    owners = _owners(caller)
    by_service: dict[str, list[tuple[str, str]]] = {}
    for voucher_type, voucher_id in pairs:
        name = owners.get(voucher_type)
        if name is not None:
            by_service.setdefault(name, []).append((voucher_type, voucher_id))
    for name, wanted in by_service.items():
        try:
            found = call_service(ctx, caller, name, {"pairs": [
                {"voucher_type": t, "voucher_id": i} for t, i in sorted(wanted)]})
        except Refusal as exc:
            if exc.code != "plugin_not_enabled":
                raise
            continue
        for hit in found.get("numbers", []):
            out[(hit["voucher_type"], hit["voucher_id"])] = hit["number"]
    return out
