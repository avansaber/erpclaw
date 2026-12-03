"""Check 3: the target's branch runs from nothing to its head and touches only its own tables.

A revision that holds books never goes down, so the check makes the nothing itself: books made again from empty, the
core at its head with one company, and the plugins the target depends on installed; the target's branch never run.
From there its branch goes up to its head one revision at a time: after each step the columns, the constraints and the
rows of every other table are the same, and at the head the branch has made exactly its owned tables, as seen in the
database. Each upgrade case starts from its own nothing: the books stop at the case's revision, the case writes its
rows, the branch goes on to its head, and the rows are there, the same. The check then leaves fresh books, as the
kit's run makes them, for the checks after it.
A plugin with no branch passes with the words "no tables" and touches nothing; with no upgrade case, the line says
"no upgrade case".
"""
from __future__ import annotations

import json
import os

from erpclaw_core import migrate, models as m
from erpclaw_core.administration import ensure_owner
from erpclaw_core.backup import VERSION_TABLE
from erpclaw_core.common import new_id, now
from erpclaw_core.db import create_all, mark_demo, owner as book_marks
from erpclaw_core.migrate import branch_scripts, config
from erpclaw_core.plugins import REGISTRY, install_into
from erpclaw_core.setup import _chart, create_company, open_year

from .books import _drop_everything
from .pictures import changed
from .target import Target

NUMBER = 3
TITLE = ("Its migrations run from nothing to the head, touch only its own tables, and upgrade the books of each "
         "released version with their data")

# the company of the books the kit's run makes (`books.fresh_books`), made again after the check
KIT_COMPANY = "Kit Books"
# the one company of the books at nothing: its rows in the core's tables are rows a branch must leave alone
NOTHING_COMPANY = "Kit Migrations"
NOTHING_YEAR = 2026


def passed_note(target: Target, engine) -> str | None:
    """The pass line's words when the branch or the upgrade cases are missing."""
    if target.plugin.migrations is None:
        return "no tables"
    if not target.upgrades:
        return "no upgrade case"
    return None


class _BranchProblem(Exception):
    """The branch is not one chain the check can walk."""


def chain(migrations) -> list[str]:
    """The branch's revisions, oldest first; anything but one chain refuses."""
    scripts = branch_scripts(migrations)
    heads = [s for s in scripts if s.is_head]
    if len(heads) != 1:
        raise _BranchProblem(f"its branch has {len(heads)} heads, not one")
    by_revision = {s.revision: s for s in scripts}
    ordered, revision = [], heads[0].revision
    while revision is not None:
        ordered.append(revision)
        down = by_revision[revision].down_revision
        down = tuple(d for d in (down if isinstance(down, tuple) else (down,)) if d is not None)
        if len(down) > 1:
            raise _BranchProblem(f"revision {revision} has more than one parent")
        parent = down[0] if down else None
        if parent is not None and parent not in by_revision:
            raise _BranchProblem(f"revision {revision} reaches outside its branch")
        revision = parent
    ordered.reverse()
    if set(ordered) != set(by_revision):
        raise _BranchProblem("its branch is not one chain")
    return ordered


def _alembic_config(conn, target: Target):
    """The engine's migration config, with the target's branch added when the registry does not hold it."""
    cfg = config(conn)
    here = str(target.plugin.migrations)
    if here not in cfg.get_main_option("version_locations").split(os.pathsep):
        cfg.set_main_option("version_locations",
                            os.pathsep.join([cfg.get_main_option("version_locations"), here]))
    return cfg


def table_names(engine) -> set[str]:
    """Every table the books hold, by name."""
    with engine.connect() as conn:
        return set(conn.exec_driver_sql(
            "SELECT tablename FROM pg_tables WHERE schemaname = current_schema()").scalars().all())


def schema_picture(engine, skip: set[str]) -> dict:
    """Each table but the skipped ones: its columns, its constraints and its indexes, as the database catalog holds
    them."""

    def flat(value) -> str:
        return json.dumps(value, sort_keys=True, separators=(",", ":"), default=str)

    columns = """SELECT c.relname, a.attname, format_type(a.atttypid, a.atttypmod), a.attnotnull,
        pg_get_expr(d.adbin, d.adrelid), a.attidentity, a.attgenerated
        FROM pg_attribute a JOIN pg_class c ON c.oid = a.attrelid JOIN pg_namespace n ON n.oid = c.relnamespace
        LEFT JOIN pg_attrdef d ON d.adrelid = a.attrelid AND d.adnum = a.attnum
        WHERE n.nspname = current_schema() AND c.relkind IN ('r', 'p') AND a.attnum > 0 AND NOT a.attisdropped"""
    constraints = """SELECT c.relname, k.conname, k.contype, pg_get_constraintdef(k.oid), k.condeferrable,
        k.condeferred, k.convalidated FROM pg_constraint k JOIN pg_namespace n ON n.oid = k.connamespace
        JOIN pg_class c ON c.oid = k.conrelid WHERE n.nspname = current_schema()"""
    indexes = """SELECT tablename, indexname, indexdef FROM pg_indexes WHERE schemaname = current_schema()"""
    out: dict[str, dict[str, list]] = {}
    with engine.connect() as conn:
        for table, *rest in conn.exec_driver_sql(columns).all():
            out.setdefault(table, {"columns": [], "constraints": [], "indexes": []})["columns"].append(flat(rest))
        for table, *rest in conn.exec_driver_sql(constraints).all():
            out.setdefault(table, {"columns": [], "constraints": [], "indexes": []})["constraints"].append(flat(rest))
        for table, *rest in conn.exec_driver_sql(indexes).all():
            out.setdefault(table, {"columns": [], "constraints": [], "indexes": []})["indexes"].append(flat(rest))
    for table in out:
        out[table] = {key: sorted(values) for key, values in out[table].items()}
    return {table: shape for table, shape in out.items() if table not in skip}


def table_rows(engine, tables: set[str]) -> dict[str, list[str]]:
    """The named tables' rows, as sorted row texts, read from the database itself: a branch between two revisions
    holds only some of its models' tables, so no model is read."""
    out: dict[str, list[str]] = {}
    with engine.connect() as conn:
        for table in sorted(tables):
            quoted = '"' + table.replace('"', '""') + '"'
            result = conn.exec_driver_sql(f"SELECT * FROM {quoted}")
            columns = list(result.keys())
            out[table] = sorted(json.dumps(dict(zip(columns, row)), sort_keys=True, default=str)
                                for row in result.all())
    return out


def owned_rows(engine, owned: set[str]) -> dict[str, list[str]]:
    """The owned tables' rows, those the books hold."""
    return table_rows(engine, table_names(engine) & set(owned))


def rows_picture(engine, skip: set[str]) -> dict[str, list[str]]:
    """The rows of every table but the skipped ones and the migration runner's own version rows, which each step
    moves by design."""
    return table_rows(engine, table_names(engine) - set(skip) - {VERSION_TABLE})


def _snapshot(engine, owned: set[str]) -> tuple[dict, dict[str, list[str]]]:
    """The other tables' shapes and rows, in one pair."""
    return schema_picture(engine, owned), rows_picture(engine, owned)


def _upgrade(engine, target: Target, dest: str) -> None:
    """The target's branch up to `dest`, in one transaction, by the engine's own migration runner (alembic ships
    with the engine; the kit adds no dependency)."""
    with engine.begin() as conn:
        migrate.command.upgrade(_alembic_config(conn, target), f"{target.plugin.name}@{dest}")


def _step(engine, target: Target, owned: set[str], dest: str,
          before: tuple[dict, dict[str, list[str]]]) -> tuple[list[str], tuple[dict, dict[str, list[str]]]]:
    """Run one revision up and name the other tables it touched, if any; return the problems and the new pair."""
    name = target.plugin.name
    _upgrade(engine, target, dest)
    schema_before, rows_before = before
    schema_after, rows_after = _snapshot(engine, owned)
    problems = []
    shaped = sorted(t for t in set(schema_before) | set(schema_after) if schema_before.get(t) != schema_after.get(t))
    if shaped:
        problems.append(f"{name}: upgrade to {dest} changed the shape of {', '.join(shaped)}")
    moved = changed(rows_before, rows_after)
    if moved:
        problems.append(f"{name}: upgrade to {dest} changed rows of {', '.join(moved)}")
    return problems, (schema_after, rows_after)


def depends(target: Target) -> list[str]:
    """The loaded plugins the target depends on, transitively, in the registry's order (dependencies first)."""
    found, queue = set(), list(target.plugin.manifest.depends)
    while queue:
        name = queue.pop()
        if name in found or name not in REGISTRY.plugins:
            continue
        found.add(name)
        queue += list(REGISTRY.plugins[name].manifest.depends)
    return [n for n in REGISTRY.order if n in found]


def nothing(engine, target: Target) -> None:
    """Books made again from empty with the target's branch never run: the core at its head, one company with its
    chart, one open year and the owner, and each plugin the target depends on installed."""
    _drop_everything(engine)
    create_all(engine)
    with engine.begin() as conn:
        company_id = new_id()
        conn.execute(m.company.insert().values(id=company_id, name=NOTHING_COMPANY, functional_currency="USD",
                                               fiscal_year_start_month=1, time_zone="UTC", status="ready",
                                               created_at=now()))
        _chart(conn, company_id)
        open_year(conn, company_id, NOTHING_YEAR, 1)
        ensure_owner(conn, company_id)
        for name in depends(target):
            install_into(conn, REGISTRY.plugins[name])


def fresh_again(engine, kept_marks: set[str]) -> None:
    """Fresh books again, as the kit's run makes them, with the marks the books had."""
    _drop_everything(engine)
    create_company(engine, KIT_COMPANY)
    for mark in sorted(kept_marks):
        mark_demo(engine, mark)


def _marks(engine) -> set[str]:
    """The marks the books carry (the engine's own, and the demo or test mark)."""
    with engine.connect() as conn:
        return set(conn.execute(book_marks.select()).scalars())


def _case_equal(written: dict[str, list[str]], kept: dict[str, list[str]]) -> list[str]:
    """The owned tables whose written rows are not there, the same, at the head (a new empty column aside: only the
    written columns are compared)."""
    differing = []
    for table in sorted(set(written) | set(kept)):
        before = [json.loads(line) for line in written.get(table, [])]
        if not before:
            continue  # the case wrote nothing here: only written rows are compared
        columns = {key for row in before for key in row}
        after = [{key: row.get(key) for key in columns} for line in kept.get(table, [])
                 for row in [json.loads(line)]]
        if sorted(before, key=lambda r: json.dumps(r, sort_keys=True)) != sorted(
                after, key=lambda r: json.dumps(r, sort_keys=True)):
            differing.append(table)
    return differing


def _walk(engine, target: Target, ordered: list[str]) -> list[str]:
    """From nothing to the head, one revision at a time; then the tables it made against its owned tables."""
    name, owned = target.plugin.name, set(target.plugin.manifest.owned_tables)
    nothing(engine, target)
    tables_at_nothing = table_names(engine)
    pair = _snapshot(engine, owned)
    problems = []
    for revision in ordered:
        try:
            step_problems, pair = _step(engine, target, owned, revision, pair)
        except Exception as e:  # noqa: BLE001 - the step's own words are the problem
            return problems + [f"{name}: upgrade to {revision} failed: {e}"]
        problems += step_problems
    made = table_names(engine) - tables_at_nothing
    if made != owned:
        problems.append(f"{name}: its branch made {', '.join(sorted(made)) or 'no tables'}, "
                        f"not exactly its owned tables {', '.join(sorted(owned)) or 'none'}")
    return problems


def _case(engine, target: Target, ordered: list[str], revision: str, write) -> list[str]:
    """One upgrade case from its own nothing: the books at its revision, its rows written, then the head."""
    name, owned = target.plugin.name, set(target.plugin.manifest.owned_tables)
    if revision not in ordered:
        return [f"{name}: its upgrade case names {revision}, which its branch does not have"]
    nothing(engine, target)
    try:
        _upgrade(engine, target, revision)
    except Exception as e:  # noqa: BLE001 - the step's own words are the problem
        return [f"{name}: its upgrade case at {revision} cannot stand there: {e}"]
    try:
        write(engine)
    except Exception as e:  # noqa: BLE001 - the case's own words are the problem
        return [f"{name}: its upgrade case at {revision} failed to write: {e}"]
    written = owned_rows(engine, owned)
    try:
        _upgrade(engine, target, "head")
    except Exception as e:  # noqa: BLE001 - the step's own words are the problem
        return [f"{name}: its upgrade case at {revision} cannot reach the head: {e}"]
    lost = _case_equal(written, owned_rows(engine, owned))
    if lost:
        return [f"{name}: its upgrade case at {revision} lost rows at the head: {', '.join(lost)}"]
    return []


def run(target: Target, engine) -> list[str]:
    """The branch from nothing to its head, touching only its own tables, with its upgrade cases kept; then fresh
    books again."""
    if target.load_error:
        return [target.load_error]
    name = target.plugin.name
    if target.plugin.migrations is None:
        return []
    try:
        ordered = chain(target.plugin.migrations)
    except _BranchProblem as e:
        return [f"{name}: {e}"]
    kept_marks = _marks(engine)
    problems = []
    try:
        problems += _walk(engine, target, ordered)
        for revision, write in target.upgrades:
            problems += _case(engine, target, ordered, revision, write)
    except Exception as e:  # noqa: BLE001 - books that cannot be made are the problem, in their own words
        problems.append(f"{name}: the books at nothing could not be made: {e}")
    finally:
        try:
            fresh_again(engine, kept_marks)
        except Exception as e:  # noqa: BLE001 - books that cannot be made are the problem, in their own words
            problems.append(f"{name}: fresh books could not be made again after the check: {e}")
    return problems
