"""The outside-call budget of the current run.

A due-work read makes no outside call: the shared daily run collects it with calls closed, and a call is
refused. A connector's poll runs with a budget: a bounded number of calls before a deadline, for one
plugin. Outside every run, calls behave as they always did. After a poll's run, `state_only` proves the
run changed no table but the connector's own state tables.
"""
from __future__ import annotations

import contextlib
import time
from contextvars import ContextVar
from dataclasses import dataclass

from sqlalchemy import text

from .common import Refusal


@dataclass
class _Run:
    """One poll's run: its plugin, its kind ("tick" or "asked"), the calls left, and the deadline."""

    plugin: str
    kind: str
    left: int
    calls: int
    seconds: int
    deadline: float


class _Closed:
    """Outside calls are closed for the current run."""


_CLOSED = _Closed()

_run: ContextVar[_Run | _Closed | None] = ContextVar("erpclaw_outside_run", default=None)


@dataclass(frozen=True)
class RunInfo:
    """The current budgeted run, as the poll sees it: its kind, its calls left, and its deadline in
    `time.monotonic` seconds."""

    kind: str
    calls_left: int
    deadline: float


def _budget_text(calls: int) -> str:
    calls_word = "1 outside call" if calls == 1 else f"{calls} outside calls"
    return (f"This check used its {calls_word} for this run; it goes on from here next time. "
            "Nothing more was sent.")


def _time_text(seconds: int) -> str:
    time_word = "1 second" if seconds == 1 else f"{seconds} seconds"
    return (f"This check used its {time_word} for this run; it goes on from here next time. "
            "Nothing more was sent.")


_CLOSED_TEXT = ("Outside calls are closed for this check; it runs them in the daily tick or when asked. "
                "Nothing was sent.")


def take(plugin: str, host: str) -> None:
    """Spend one outside call of the current run for `plugin` to `host`, or refuse.

    Outside every run, calls pass as they always did. In a closed run, and a call of another plugin than
    the run's, refuses `outside_closed`; past the deadline, `outside_time`; past the calls, `outside_budget`.
    The host rule has already passed when this runs: `host` is where the call goes.
    """
    run = _run.get()
    if run is None:
        return
    if run is _CLOSED or run.plugin != plugin:
        raise Refusal(_CLOSED_TEXT, "outside_closed")
    if time.monotonic() > run.deadline:
        raise Refusal(_time_text(run.seconds), "outside_time")
    if run.left <= 0:
        raise Refusal(_budget_text(run.calls), "outside_budget")
    run.left -= 1


def current() -> RunInfo | None:
    """The current budgeted run, for the poll: its kind, its calls left and its deadline. None outside a
    budgeted run."""
    run = _run.get()
    if run is None or run is _CLOSED:
        return None
    return RunInfo(kind=run.kind, calls_left=run.left, deadline=run.deadline)


@contextlib.contextmanager
def budget(plugin: str, kind: str, calls: int, seconds: int):
    """Run with a budget of `calls` outside calls before `seconds` pass, for one plugin."""
    run = _Run(plugin=plugin, kind=kind, left=calls, calls=calls, seconds=seconds,
               deadline=time.monotonic() + seconds)
    token = _run.set(run)
    try:
        yield RunInfo(kind=run.kind, calls_left=run.left, deadline=run.deadline)
    finally:
        _run.reset(token)


@contextlib.contextmanager
def closed():
    """Run with outside calls closed: every call is refused."""
    token = _run.set(_CLOSED)
    try:
        yield
    finally:
        _run.reset(token)


def poll_baseline(conn) -> dict[str, tuple[int, int, int]]:
    """Per-table row counts of the current transaction, now: what the poll's run adds to them is what the
    run itself changed. The poll paths snapshot this when their transaction starts."""
    rows = conn.execute(text("SELECT relname, n_tup_ins, n_tup_upd, n_tup_del "
                             "FROM pg_stat_xact_user_tables")).all()
    return {relname: (ins or 0, upd or 0, deleted or 0) for relname, ins, upd, deleted in rows}


def state_only(conn, plugin: str, baseline: dict[str, tuple[int, int, int]] | None = None) -> None:
    """Prove the poll's run changed only the plugin's state tables; refused otherwise.

    Reads what the current transaction inserted, updated or deleted, from the database's own
    per-transaction counts, and counts only what grew past `baseline` (taken when the transaction
    started; without one, every counted row). When any table outside the plugin's `state_tables`
    changed, refuses `state_only`: the caller rolls the transaction back and nothing is saved. When the
    database does not count rows, the check could prove nothing, so the poll is refused all the same.
    """
    from .plugins import REGISTRY

    allowed = set(REGISTRY.plugins[plugin].manifest.state_tables)
    counts = conn.execute(text("SHOW track_counts")).scalar()
    if str(counts).strip().lower() in ("off", "false", "0", "no"):
        raise Refusal("That check could not prove it left the books alone; nothing was saved.", "state_only")
    rows = conn.execute(text("SELECT relname, n_tup_ins, n_tup_upd, n_tup_del "
                             "FROM pg_stat_xact_user_tables")).all()
    for relname, ins, upd, deleted in rows:
        grown = (ins or 0) + (upd or 0) + (deleted or 0)
        if baseline is not None:
            base = baseline.get(relname, (0, 0, 0))
            grown -= base[0] + base[1] + base[2]
        if grown <= 0:
            continue
        if relname not in allowed:
            raise Refusal("That check tried to change the books; nothing was saved.", "state_only")
