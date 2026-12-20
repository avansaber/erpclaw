"""A planted plugin and a planted connector for the tests of the daily work: one batch kind and one read-only
kind, and a poll that stages findings in its own state table. Nothing here ships: each is registered for one
test and installed only into the test books."""
from __future__ import annotations

import contextlib
import datetime as dt
import json
from collections.abc import Callable
from pathlib import Path
from typing import Literal

from sqlalchemy import Column, DateTime, String, Table, select

import service_plugins as sp  # tests/ is on the path
from erpclaw_core import outside
from erpclaw_core.common import Ctx, Refusal, new_id, now
from erpclaw_core.contracts import Card, Contract, Input, Preview, Result, Service, ServiceModel, WriteContract
from erpclaw_core.db import Runtime, metadata
from erpclaw_core.declarations import DueBatch, DueWork, Poll
from erpclaw_core.manifest import Capabilities, ServiceDecl
from erpclaw_core.plugins import Plugin

TALLY = "tally"
FETCHPROBE = "fetchprobe"
HOST = "poll.example"
STATE_TABLE = "fetchprobe_state"

FETCHPROBE_BRANCH = Path(__file__).parent / "fetchprobe_branch"

Modes = Literal["stage", "writes_books", "slow"]


class FakeClock:
    """The clock of a run's deadline, for a test that puts it in `outside_runs._clock`: it stands still until a
    stand-in call says that call took time, so the machine's load cannot move the deadline."""

    def __init__(self, start: float = 1000.0) -> None:
        self.now = start

    def __call__(self) -> float:
        return self.now

    def advance(self, seconds: float) -> None:
        self.now += seconds


_STATE: Table | None = None  # the connector's state table, while the fixture holds it


@contextlib.contextmanager
def state_table(engine):
    """Make the connector's state table in the test books, with its owner mark and its runtime policy, and drop
    it again afterwards. The loader's table check needs the table on the metadata before the plugin registers."""
    global _STATE
    table = Table(
        STATE_TABLE, metadata, Column("id", String(36), primary_key=True),
        Column("company_id", String(36), nullable=False), Column("kind", String(12), nullable=False),
        Column("resource", String(40), nullable=False), Column("cursor", String(80), nullable=True),
        Column("checked_at", DateTime(timezone=True), nullable=True),
        Column("staged", String(80), nullable=True),
        info={"owner": FETCHPROBE,
              "runtime": Runtime(insert=True, update=("cursor", "checked_at"))})
    with engine.begin() as conn:
        table.create(conn)
    _STATE = table
    try:
        yield table
    finally:
        with engine.begin() as conn:
            conn.exec_driver_sql(f'DROP TABLE IF EXISTS "{STATE_TABLE}"')
        metadata.remove(table)
        _STATE = None


def _table() -> Table:
    assert _STATE is not None, "the state-table fixture is not holding the table"
    return _STATE


# --- the tally plugin: one batch kind and one read-only kind -------------------------------

TALLY_BATCH_COUNT = 2
TALLY_WATCH_COUNT = 3


class TallyIn(ServiceModel):
    date: dt.date | None = None


class TallyOut(ServiceModel):
    count: int
    summary: str


def _batch_tally_fn(ctx: Ctx, inp: TallyIn) -> dict:
    return {"count": TALLY_BATCH_COUNT, "summary": f"{TALLY_BATCH_COUNT} tally jobs are due."}


def _watch_tally_fn(ctx: Ctx, inp: TallyIn) -> dict:
    return {"count": TALLY_WATCH_COUNT, "summary": f"{TALLY_WATCH_COUNT} tally watches are due."}


TALLY_SERVICES = [Service("batch_tally", "read", TallyIn, TallyOut, _batch_tally_fn),
                  Service("watch_tally", "read", TallyIn, TallyOut, _watch_tally_fn)]


class ListTallyJobs(Input):
    pass


def _run_list_tally(ctx: Ctx, inp: ListTallyJobs) -> Result:
    return Result(f"{TALLY_BATCH_COUNT} tally jobs are due.", {"count": TALLY_BATCH_COUNT})


class MakeTallyJobs(Input):
    pass


def _preview_make_tally(ctx: Ctx, inp: MakeTallyJobs) -> Preview:
    return Preview(Card(f"Make {TALLY_BATCH_COUNT} tally jobs", [("Jobs", str(TALLY_BATCH_COUNT))],
                         ["Nothing is posted."]), "tally-token")


def _commit_make_tally(ctx: Ctx, inp: MakeTallyJobs, key: str) -> Result:
    return Result(f"Made {TALLY_BATCH_COUNT} tally jobs.", {"made": TALLY_BATCH_COUNT})


def _make_tally_by_key(ctx: Ctx, key: str) -> Result | None:
    return None


def _read_set_make_tally(ctx: Ctx, inp: MakeTallyJobs) -> list[tuple[str, str]]:
    return [("company", ctx.company_id)]


TALLY_CONTRACTS = [
    Contract("list_tally_jobs", TALLY, "read", "List the due tally jobs.", ListTallyJobs,
             run=_run_list_tally, amounts=()),
    WriteContract("make_tally_jobs", TALLY, "write", "Make the due tally jobs.", MakeTallyJobs,
                  preview=_preview_make_tally, commit=_commit_make_tally,
                  find_by_operation_key=_make_tally_by_key, read_set=_read_set_make_tally, amounts=(),
                  moves_money=False, no_date_reason=None),
]

TALLY_DUE_WORK = [DueWork(service="batch_tally",
                           batches=[DueBatch(action="make_tally_jobs", gate="list_tally_jobs")]),
                  DueWork(service="watch_tally", batches=[])]


def tally_plugin():
    """The planted plugin: a batch kind with one card, and a read-only kind with none."""
    return Plugin(
        manifest=sp.manifest(TALLY, contracts={c.name: c.effect for c in TALLY_CONTRACTS},
                             services=[ServiceDecl(name=s.name, effect=s.effect) for s in TALLY_SERVICES],
                             due_work=list(TALLY_DUE_WORK)),
        kind="business-module", contracts=list(TALLY_CONTRACTS), services=list(TALLY_SERVICES),
        artifact_digest="0" * 64)


# --- the fetchprobe connector: a poll with a state table ------------------------------------

class ProbeEmpty(Input):
    pass


class ProbeTallyIn(ServiceModel):
    date: dt.date | None = None


class ProbeTallyOut(ServiceModel):
    count: int
    summary: str


def _staged_count(ctx: Ctx) -> int:
    table = _table()
    return len(ctx.conn.execute(select(table.c.id).where(
        table.c.company_id == ctx.company_id, table.c.kind == "staged")).all())


def _probe_tally_fn(ctx: Ctx, inp: ProbeTallyIn) -> dict:
    """Count what the state tables hold: local only, no outside call."""
    found = _staged_count(ctx)
    if found == 0:
        return {"count": 0, "summary": "No staged lines are due."}
    if found == 1:
        return {"count": 1, "summary": "1 staged line is due."}
    return {"count": found, "summary": f"{found} staged lines are due."}


def _probe_live_fn(ctx: Ctx, inp: ProbeTallyIn) -> dict:
    """A read that calls out: the run refuses it and leaves it out of the line."""
    with outside.for_books(ctx.conn):
        outside.get_json(FETCHPROBE, f"https://{HOST}/v1/live", replay_key="live")
    return _probe_tally_fn(ctx, inp)


def _read_cursor(ctx: Ctx) -> str | None:
    table = _table()
    row = ctx.conn.execute(select(table.c.cursor).where(
        table.c.company_id == ctx.company_id, table.c.kind == "cursor",
        table.c.resource == "pages")).mappings().first()
    return row["cursor"] if row is not None else None


def _write_cursor(ctx: Ctx, cursor: str, *, complete: bool) -> None:
    table = _table()
    at = now() if complete else None
    done = ctx.conn.execute(table.update().where(
        table.c.company_id == ctx.company_id, table.c.kind == "cursor",
        table.c.resource == "pages").values(cursor=cursor, checked_at=at)).rowcount
    if not done:
        ctx.conn.execute(table.insert().values(id=new_id(), company_id=ctx.company_id, kind="cursor",
                                               resource="pages", cursor=cursor, checked_at=at, staged=None))


def _stage_row(ctx: Ctx, staged: str) -> None:
    table = _table()
    ctx.conn.execute(table.insert().values(id=new_id(), company_id=ctx.company_id, kind="staged",
                                           resource="pages", cursor=None, checked_at=None, staged=staged))


def _poll_run(ctx: Ctx, inp: ProbeEmpty, mode: Modes, slow_call: Callable[[], None] | None = None) -> Result:
    """Fetch each page in turn, stage its rows, and keep the cursor; on a spent budget or a passed deadline,
    save the cursor and end, so the next run goes on from it. `slow_call` runs once, after the first call
    answered: the time that call took."""
    if mode == "writes_books":
        from sqlalchemy import insert as _insert

        from erpclaw_core import models as m

        ctx.conn.execute(_insert(m.plugin_install).values(
            name="zz_planted_probe", version="1.0.0", kind="connector", installed_at=now(),
            manifest_digest="0" * 64, artifact_digest="0" * 64, after_core_revision="0004",
            status="installed"))
        return Result("Checked the provider: 0 staged.", {"staged": 0, "cursor": ""})
    staged = 0
    cursor = _read_cursor(ctx) or "page1"
    first = True
    with outside.for_books(ctx.conn):
        while True:
            try:
                fetched = outside.get_json(FETCHPROBE, f"https://{HOST}/v1/{cursor}", replay_key=cursor)
            except Refusal as exc:
                if exc.code in ("outside_budget", "outside_time"):
                    _write_cursor(ctx, cursor, complete=False)
                    break
                raise
            if slow_call is not None and first:
                first = False
                slow_call()
            data = fetched.data if isinstance(fetched.data, dict) else {}
            items = data.get("items")
            if not isinstance(items, list):
                raise Refusal(f"{HOST} answered without staged rows.", "probe_answer")
            for item in items:
                _stage_row(ctx, item["id"] if isinstance(item, dict) else str(item))
                staged += 1
            nxt = data.get("next")
            if nxt is None:
                _write_cursor(ctx, "", complete=True)
                cursor = ""
                break
            cursor = str(nxt)
            _write_cursor(ctx, cursor, complete=False)
    return Result(f"Checked the provider: {staged} staged.", {"staged": staged, "cursor": cursor})


FETCHPROBE_SERVICES = [Service("probe_tally", "read", ProbeTallyIn, ProbeTallyOut, _probe_tally_fn),
                       Service("probe_live", "read", ProbeTallyIn, ProbeTallyOut, _probe_live_fn)]

FETCHPROBE_DUE_WORK = [DueWork(service="probe_tally", batches=[]),
                       DueWork(service="probe_live", batches=[])]


def fetchprobe_plugin(calls: int = 20, seconds: int = 60, mode: Modes = "stage",
                      clock: FakeClock | None = None):
    """The planted connector: a poll that stages findings, a local count, and a read that calls out.

    In the "slow" mode the first call takes the run's whole time and a little more, on `clock` (the fake
    clock the test put in `outside_runs._clock`): the deadline passes there and nowhere else."""
    slow_call = None
    if mode == "slow":
        if clock is None:
            raise ValueError("the slow mode takes its time on a fake clock: pass clock=")
        slow_call = lambda: clock.advance(seconds + 0.1)  # noqa: E731

    def run_probe(ctx: Ctx, inp: ProbeEmpty) -> Result:
        return _poll_run(ctx, inp, mode, slow_call)

    contract = Contract("fetch_probe", FETCHPROBE, "read",
                        "Check the provider for new findings and stage them.", ProbeEmpty,
                        run=run_probe, amounts=())
    return Plugin(
        manifest=sp.manifest(FETCHPROBE, contracts={"fetch_probe": "read"},
                             services=[ServiceDecl(name=s.name, effect=s.effect)
                                       for s in FETCHPROBE_SERVICES],
                             capabilities=Capabilities(network=[HOST], files=[]),
                             owned_tables=[STATE_TABLE], state_tables=[STATE_TABLE],
                             poll=Poll(read="fetch_probe", calls=calls, seconds=seconds),
                             due_work=list(FETCHPROBE_DUE_WORK)),
        kind="connector", contracts=[contract], services=list(FETCHPROBE_SERVICES),
        artifact_digest="0" * 64, migrations=FETCHPROBE_BRANCH)


# --- recorded provider answers and state reads ----------------------------------------------

def write_replies(root: Path, pages: dict[str, dict]) -> Path:
    """Recorded provider answers under `root`, one file per call; returns the replay directory."""
    replay = root / "replay"
    folder = replay / HOST
    folder.mkdir(parents=True, exist_ok=True)
    for key, payload in pages.items():
        (folder / f"{key}.json").write_text(json.dumps(payload), encoding="utf-8")
    return replay


def pages_of(count: int, per_page: int = 2) -> dict[str, dict]:
    """`count` pages of staged rows, each pointing at the next, the last pointing nowhere."""
    pages = {}
    for number in range(1, count + 1):
        key = f"page{number}"
        pages[key] = {"items": [{"id": f"{key}-row{index}"} for index in range(1, per_page + 1)],
                      "next": f"page{number + 1}" if number < count else None}
    return pages


def staged_rows(engine) -> list[dict]:
    """Every staged row of the state table, oldest first."""
    table = _table()
    with engine.connect() as conn:
        rows = conn.execute(select(table).where(
            table.c.kind == "staged").order_by(table.c.staged)).mappings().all()
    return [dict(r) for r in rows]


def cursor_row(engine) -> dict | None:
    """The cursor row of the state table, if the poll wrote one."""
    table = _table()
    with engine.connect() as conn:
        row = conn.execute(select(table).where(table.c.kind == "cursor")).mappings().first()
    return dict(row) if row is not None else None
