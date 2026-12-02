"""Who made a document, and the maker's say before another plugin cancels it.

A plugin may make a document of another plugin through that plugin's service, inside its own approved card: the
document then names its maker. `card_plugin` reads the plugin of the approved card that is committing now, the one
place that read lives. `ask_before_cancel` gives the lines a cancel card adds for a document another plugin made:
a line that names the maker and, when the maker declares a cancel check and is on in these books, its answer. A
maker that says no refuses the cancel with its own words.
"""
from __future__ import annotations

from sqlalchemy import select

from . import approval_scope, models as m, outside_runs
from .common import Ctx, Refusal

REFUSED = "maker_refused"


def card_plugin(ctx: Ctx) -> str | None:
    """The plugin of this company's approved card that is committing now, or None: outside an approved commit, for
    a card of another company, or for a contract no loaded plugin registers."""
    from .approvals import committing
    from .plugins import REGISTRY

    approval_id = committing(ctx)
    card = ctx.conn.execute(select(m.approval.c.contract, m.approval.c.company_id).where(
        m.approval.c.id == approval_id, m.approval.c.company_id == ctx.company_id
    )).first() if approval_id else None
    if card is None or card.company_id != ctx.company_id:
        return None
    return REGISTRY.contract_plugin.get(card.contract)


def maker_title(maker: str) -> str:
    """The maker's name in the owner's words: its title when it is loaded and has one, else its name."""
    from .plugins import REGISTRY

    plugin = REGISTRY.plugins.get(maker)
    return (plugin.title or plugin.name) if plugin is not None else maker


def ask_before_cancel(ctx: Ctx, owner: str, maker: str | None, kind: str, document_id: str,
                      number: str) -> list[str]:
    """The warning lines a cancel card of `owner`'s document adds for its maker, or a refusal.

    No maker, or the owner itself: no line. Else "<number> was made by <title>." and, when the maker declares a
    cancel check and is on in these books, its read with the document's kind, id and number, called through the
    service's own models as the books server calls a declared read, read only and with outside calls closed:
    `allow` false refuses with `maker_refused` and the maker's text; else a text that is not empty is a second
    line.
    """
    from .plugins import REGISTRY, ensure_enabled

    if not maker or maker == owner:
        return []
    lines = [f"{number} was made by {maker_title(maker)}."]
    plugin = REGISTRY.plugins.get(maker)
    check = plugin.manifest.cancel_check if plugin is not None else None
    if check is None:
        return lines
    try:
        ensure_enabled(ctx.conn, maker)
    except Refusal:
        return lines
    service = REGISTRY.services.get(f"{maker}.{check}")
    if service is None or service.effect != "read":
        return lines
    inp = service.input_model.model_validate({"kind": kind, "document_id": document_id, "number": number})
    with approval_scope._service(ctx, owner, maker, "read"), outside_runs.closed():
        out = service.output_model.model_validate(service.fn(ctx, inp))
    text = (out.text or "").strip()
    if not out.allow:
        raise Refusal(text or f"{maker_title(maker)} does not allow {number} to be cancelled.", REFUSED)
    if text:
        lines.append(text)
    return lines
