"""Check 8: switch off and on with data.

After the target's scenarios played, switch it off (its dependents first, as a person must): the books open, its
tools are gone from the tool list for the owner, no table is dropped and its rows are the same. Then switch it on
through the switch-on card, and its dependents after it: the tools are back and the rows the same. A plugin that is
off in the books is first switched on through the card. A connector whose declaration takes a person's host gets
one on its card there: the host these books record, else the card's own example.
"""
from __future__ import annotations

from erpclaw_core import dialect, door, plugin_switch
from erpclaw_core.common import Refusal
from erpclaw_core.plugins import REGISTRY, BooksRefused, check_books, disable_plugin

from .pictures import changed, picture
from .play import CardProblem, play
from .target import Target

NUMBER = 8
TITLE = "Switch off and on with data: the books open, the tools go and come back, no table is dropped"

SWITCH_ON = "switch_on_plugin"  # the core's card that switches a recorded plugin on
HOST_EXAMPLE = "shop.example.com"  # the host the switch-on card names as its example, for a connector that takes one


def install_rows(engine) -> dict[str, str]:
    """Each recorded plugin's status, by name."""
    with engine.connect() as conn:
        return {name: status for name, status in
                conn.exec_driver_sql("SELECT name, status FROM plugin_install").all()}


def dependents(name: str, rows: dict[str, str]) -> set[str]:
    """The installed plugins that depend on `name`, transitively."""
    found, queue = set(), [name]
    while queue:
        current = queue.pop()
        for other, plugin in REGISTRY.plugins.items():
            if current in plugin.manifest.depends and other not in found and rows.get(other) == "installed":
                found.add(other)
                queue.append(other)
    return found


def switch_on(engine, name: str) -> None:
    """Switch the recorded plugin on through its card; anything else is a `CardProblem`."""
    play(engine, SWITCH_ON, card_fields(engine, name))


def card_fields(engine, name: str) -> dict:
    """The fields the switch-on card takes for the app: its name, and for a connector whose declaration asks for
    a person's host one host — the host these books record for it, else the card's own example."""
    fields = {"plugin": name}
    plugin = REGISTRY.plugins.get(name)
    if plugin is not None and plugin.manifest.person_host:
        fields["host"] = recorded_host(engine, name) or HOST_EXAMPLE
    return fields


def recorded_host(engine, name: str) -> str | None:
    """The person's host these books record for the app, when one was named on its card."""
    with engine.connect() as conn:
        if dialect.is_sqlite(conn):
            return plugin_switch.recorded_host(conn, name)
        return conn.exec_driver_sql("SELECT person_host FROM plugin_install WHERE name = %s", (name,)).scalar()


def tool_names(engine) -> set[str]:
    """The tool list's action names for the owner."""
    return {t["function"]["name"] for t in door.tools(engine, door.person(engine))}


def table_names(engine) -> set[str]:
    """Every table the books hold, by name."""
    with engine.connect() as conn:
        return dialect.user_table_names(conn)


def owned_rows(engine, owned: list[str]) -> dict[str, list[str]]:
    """The rows of the target's own tables."""
    return {name: rows for name, rows in picture(engine).items() if name in set(owned)}


def run(target: Target, engine) -> list[str]:
    """Play the target's scenarios, then switch it off and on with its data kept."""
    if target.load_error:
        return [target.load_error]
    if target.scenarios_error:
        return [target.scenarios_error]
    name, owned = target.plugin.name, list(target.plugin.manifest.owned_tables)
    rows = install_rows(engine)
    if name not in rows:
        return [f"The {name} app is not installed in these books."]
    if name not in REGISTRY.plugins:
        return [f"The {name} app is not loaded here."]
    problems = []
    for action in sorted(target.scenarios):
        contract = REGISTRY.contracts.get(action)
        if contract is None or contract.effect == "read":
            continue
        try:
            args, _words = target.scenarios[action](engine)
        except Exception as e:  # noqa: BLE001 - one scenario's setup never stops the next
            problems.append(f"{action}: its scenario failed: {e}")
            continue
        try:
            play(engine, action, args)
        except CardProblem as e:
            problems.append(str(e))
    if problems:
        return problems
    if rows[name] != "installed":
        try:
            switch_on(engine, name)
        except CardProblem as e:
            return [str(e)]
        rows = install_rows(engine)
    tools_before, tables_before, data_before = tool_names(engine), table_names(engine), owned_rows(engine, owned)
    down = dependents(name, rows)
    off = [n for n in reversed(REGISTRY.order) if n == name or n in down]
    try:
        with engine.begin() as conn:
            for other in off:
                disable_plugin(conn, other)
    except Refusal as r:
        return [f"switching off {name} refused: {r.message}"]
    with engine.connect() as conn:
        try:
            check_books(conn)
        except BooksRefused as e:
            problems.append(f"with {name} switched off the books do not open: {e}")
    tools_off = tool_names(engine)
    gone = tools_before - tools_off
    own = ({c.name for c in target.plugin.contracts}
           | {c.name for n in off if n in REGISTRY.plugins for c in REGISTRY.plugins[n].contracts})
    expected = own & tools_before
    if gone - expected:
        problems.append(f"switching off {name} took {', '.join(sorted(gone - expected))} beyond its own tools")
    if expected - gone:
        problems.append(f"switching off {name} left {', '.join(sorted(expected - gone))} still offered")
    tables_off = table_names(engine)
    dropped = sorted(tables_before - tables_off)
    if dropped:
        problems.append(f"switching off {name} dropped {', '.join(dropped)}")
    if not dropped:  # a dropped table has no rows to read; its drop above is the problem
        rows_off = owned_rows(engine, owned)
        if rows_off != data_before:
            moved = changed(data_before, rows_off)
            problems.append(f"switching off {name} changed its rows in {', '.join(moved)}")
    for other in [n for n in REGISTRY.order if n in set(off)]:
        try:
            switch_on(engine, other)
        except CardProblem as e:
            return problems + [str(e)]
    tools_on = tool_names(engine)
    if tools_on != tools_before:
        problems.append(f"switching {name} back on left the tools changed: "
                        f"missing {', '.join(sorted(tools_before - tools_on)) or 'none'}, "
                        f"added {', '.join(sorted(tools_on - tools_before)) or 'none'}")
    tables_on = table_names(engine)
    dropped_on = sorted(tables_before - tables_on)
    if dropped_on:
        problems.append(f"switching {name} back on dropped {', '.join(dropped_on)}")
    if not dropped_on:  # a dropped table has no rows to read; its drop above is the problem
        rows_on = owned_rows(engine, owned)
        if rows_on != data_before:
            moved = changed(data_before, rows_on)
            problems.append(f"switching {name} back on changed its rows in {', '.join(moved)}")
    return problems
