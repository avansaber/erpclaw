"""Each asked (voucher type, id) pair's document number, and the posting a number names, through the registry.

The core's own types through the core's lookup, the rest through the
owning plugin's `voucher_numbers` service among the services the caller
declares in its manifest's uses, asked in registry order and never
imported. A caller names each lookup it asks, or lists the one discovered
use, `*.voucher_numbers?`, to ask every loaded plugin that declares the
service. Each voucher type has one owner (the loader refuses a second), so
no pair is answered twice. A pair no lookup answers — another type, a
missing row, a switched-off plugin — stays out, and the caller keeps its
fallback. The caller's own service is never asked: its own numbers come
from its own module.
"""
from __future__ import annotations

from sqlalchemy import select

from . import models as m
from . import voucher_numbers as core_numbers
from .common import Ctx, Refusal
from .plugins import REGISTRY, call_service, declares_service

SERVICE = "voucher_numbers"


def _lookups(caller: str) -> list[str]:
    """The number lookups the caller declared, by name or through the discovered use, that the registry has, in
    registry order; never the caller's own."""
    own = f"{caller}.{SERVICE}"
    return [name for name in (f"{plugin}.{SERVICE}" for plugin in REGISTRY.order)
            if name != own and name in REGISTRY.services and declares_service(caller, name)]


def _owners(caller: str) -> dict[str, str]:
    """Each voucher type's number lookup: only a type its own plugin lists
    in voucher_types is ever asked, and only through a service the caller
    declared. The core's own types are answered beside this map, through
    the core's lookup."""
    out: dict[str, str] = {}
    for name in _lookups(caller):
        for voucher_type in REGISTRY.plugins[name.partition(".")[0]].manifest.voucher_types:
            out.setdefault(voucher_type, name)
            # The undo of a document posts under its type with ":reversal" and the document's id: the same
            # plugin is asked for it, and answers only the undo types that it knows.
            out.setdefault(voucher_type + ":reversal", name)
    return out


def numbers_and_off(ctx: Ctx, caller: str,
                    pairs: set[tuple[str, str]]) -> tuple[dict[tuple[str, str], str], list[str]]:
    """Each asked pair's document number, and the names of the plugins that
    own an asked type but are switched off, in name order. A switched-off
    plugin's pairs stay out; a plugin that owns no asked type is never asked
    and never named."""
    out: dict[tuple[str, str], str] = {}
    if not pairs:
        return out, []
    core_wanted = {p for p in pairs if p[0] in core_numbers.VOUCHER_TYPES}
    if core_wanted:
        out.update(core_numbers.numbers_for_pairs(ctx, core_wanted))
    owners = _owners(caller)
    by_service: dict[str, list[tuple[str, str]]] = {}
    for voucher_type, voucher_id in pairs:
        name = owners.get(voucher_type)
        if name is not None:
            by_service.setdefault(name, []).append((voucher_type, voucher_id))
    off: set[str] = set()
    for name, wanted in by_service.items():
        try:
            found = call_service(ctx, caller, name, {"pairs": [
                {"voucher_type": t, "voucher_id": i} for t, i in sorted(wanted)]})
        except Refusal as exc:
            if exc.code != "plugin_not_enabled":
                raise
            off.add(name.partition(".")[0])
            continue
        for hit in found.get("numbers", []):
            out[(hit["voucher_type"], hit["voucher_id"])] = hit["number"]
    return out, sorted(off)


def numbers_for(ctx: Ctx, caller: str, pairs: set[tuple[str, str]]) -> dict[tuple[str, str], str]:
    """Each asked pair's document number: the core's own pairs through the
    core's lookup, the rest fanned out by owning plugin through the
    caller's declared lookups. An empty ask answers empty; a pair whose
    plugin is switched off stays out."""
    return numbers_and_off(ctx, caller, pairs)[0]


def _posting_row(ctx: Ctx, voucher_type: str, voucher_id: str) -> dict | None:
    """The first line's posting of this voucher in these books, else none."""
    row = ctx.conn.execute(select(m.posting).where(
        m.posting.c.company_id == ctx.company_id,
        m.posting.c.voucher_type == voucher_type,
        m.posting.c.voucher_id == voucher_id).order_by(m.posting.c.seq)).mappings().first()
    return dict(row) if row is not None else None


def posting_of_number(ctx: Ctx, caller: str, number: str) -> dict | None:
    """The posting a document number names: each declared lookup in registry
    order, the first answer whose posting stands in these books, then the
    core's own lookup. A switched-off plugin is skipped, so its numbers stay
    unfound; any other refusal reaches the caller."""
    for name in _lookups(caller):
        try:
            found = call_service(ctx, caller, name, {"number": number})
        except Refusal as exc:
            if exc.code != "plugin_not_enabled":
                raise
            continue
        hit = found.get("posting")
        if hit is None:
            continue
        row = _posting_row(ctx, hit["voucher_type"], hit["voucher_id"])
        if row is not None:
            return row
    hit = core_numbers.posting_for_number(ctx, number)
    if hit is not None:
        return _posting_row(ctx, hit["voucher_type"], hit["voucher_id"])
    return None
