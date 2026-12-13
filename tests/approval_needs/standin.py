"""A planted money write whose preview states a need.

Tests set `NEXT["needs"]` before they propose; the preview records the
preparer it saw and states that need. The commit records its preparer too,
so the path of the preparer id can be seen end to end. It declares an amount,
so a plugin may list it in approval_amounts.
"""
from __future__ import annotations

from erpclaw_core.contracts import Input, Preview, Result, Shown, WriteContract

SEEN_PREPARERS: list = []
SEEN_COMMIT: list = []
COMMITTED: list = []
NEXT: dict = {"needs": None}


class _In(Input):
    note: str = ""


def _preview(ctx, inp) -> Preview:
    SEEN_PREPARERS.append(ctx.extra.get("preparer_id"))
    sh = Shown(ctx.currency)
    sh.title("Planted money move")
    sh.line("Note", inp.note or "none")
    return Preview(sh.card(), "t-" + (inp.note or "x"), needs=NEXT["needs"])


def _commit(ctx, inp, key: str) -> Result:
    SEEN_COMMIT.append(ctx.extra.get("preparer_id"))
    COMMITTED.append(key)
    return Result("Planted ok.", {"key": key})


def _by_key(ctx, key: str):
    return None


PLANTED = WriteContract("planted_money", "plantedmoney", "write", "Move planted money.", _In,
                        preview=_preview, commit=_commit, find_by_operation_key=_by_key,
                        read_set=lambda ctx, inp: [], moves_money=True, amounts=("total",))


def reset() -> None:
    SEEN_PREPARERS.clear()
    SEEN_COMMIT.clear()
    COMMITTED.clear()
    NEXT["needs"] = None
