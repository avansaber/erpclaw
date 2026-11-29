"""The default bank account through the bank plugin's read service.

Core and sales call this on their unnamed-bank path; the core never reads a
plugin table. A bank plugin that is off in these books means no default.
"""
from __future__ import annotations

from .common import Ctx, Refusal
from .plugins import call_service


def default_bank_account(ctx: Ctx, caller: str) -> dict | None:
    """The live default bank leaf as `{"id", "number", "name", "Detail"}` (the
    detail row id), or None when nothing is marked or the bank plugin is off."""
    try:
        out = call_service(ctx, caller, "bank.default_account", {})
    except Refusal as exc:
        if exc.code == "plugin_not_enabled":
            return None
        raise
    return out["account"]
