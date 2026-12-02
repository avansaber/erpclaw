"""Switching on a recorded-but-off plugin by approved card, and listing which plugins are on and off.

New books start with the default-tier plugins switched on; every other loaded plugin is recorded switched off. The
owner never runs an install command: a card says what the plugin adds and where it connects, and one approval
switches it on.
"""
from __future__ import annotations

import hashlib
import json

from pydantic import Field
from sqlalchemy import select

from . import connector_keys
from . import models as m
from .common import Ctx, Refusal, audit
from .contracts import Contract, Input, Preview, Result, Shown, WriteContract
from .plugins import REGISTRY, enable_plugin


def _recorded(conn) -> dict[str, dict]:
    """Every recorded plugin install by name, in no particular order."""
    return {r["name"]: dict(r) for r in conn.execute(select(m.plugin_install)).mappings()}


def _norm(text: str) -> str:
    """A name with case and spacing set aside, the only matching the switch-on allows besides the exact name."""
    return "".join(text.split()).casefold()


def _resolve(conn, raw: str) -> str | None:
    """The recorded plugin `raw` names: its name, or its title with case and spacing set aside. None when neither."""
    rows = _recorded(conn)
    if raw in rows:
        return raw
    want = _norm(raw)
    for name in REGISTRY.order:
        if name not in rows or name == "core":
            continue
        title = REGISTRY.plugins[name].title
        if title and _norm(title) == want:
            return name
    return None


def _off_choices(conn) -> list[dict]:
    """Every recorded plugin that is off, by title, as the refusal's choices."""
    rows = _recorded(conn)
    names = [n for n in REGISTRY.order if n in rows and rows[n]["status"] != "installed" and n != "core"]
    names.sort(key=lambda n: (REGISTRY.plugins[n].title or n).casefold())
    return [{"label": REGISTRY.plugins[n].title or n, "ref": n} for n in names]


def _title(name: str) -> str:
    return REGISTRY.plugins[name].title or name


def _keys_line(name: str, key_names: list[str]) -> str:
    """Each key name in words, with whether the app gave it. Names only, never any part of a value."""
    have = connector_keys.given(name)
    return ", ".join(f"{key.replace('_', ' ')} (given by the ERPClaw app)" if key in have else
                     f"{key.replace('_', ' ')} (not given yet: add it in the ERPClaw app)"
                     for key in key_names)


def _check_can_enable(conn, name: str) -> None:
    """Every check `enable_plugin` runs, without writing: the books, the dependency and the mail-connector checks."""
    from .plugins import MESSAGE_SLOTS, check_books

    check_books(conn)
    p = REGISTRY.plugins[name]
    rows = _recorded(conn)
    for dep in p.manifest.depends:
        if rows.get(dep, {}).get("status") != "installed":
            raise Refusal(f"The {name} plugin needs {dep} installed and enabled in these books first.",
                          "plugin_dependency")
    if MESSAGE_SLOTS & set(p.slots):  # one message connector per set of books
        for other, row in rows.items():
            q = REGISTRY.plugins.get(other)
            if row["status"] == "installed" and q is not None and MESSAGE_SLOTS & set(q.slots):
                raise Refusal(f"These books already send messages through {other}; disable it first.",
                              "message_connector_installed")


class SwitchOnPlugin(Input):
    plugin: str = Field(min_length=1, max_length=120,
                        description="The plugin to switch on, as list_plugins names it.")

    def takes_no_date(self, ctx: Ctx) -> bool:
        """Switching on a plugin posts nothing, so it takes no date."""
        return True


def preview_switch_on(ctx: Ctx, inp: SwitchOnPlugin) -> Preview:
    from .core_contracts import NOTHING_POSTED

    name = _resolve(ctx.conn, inp.plugin)
    if name is None:
        raise Refusal(f"ERPClaw has no plugin called {inp.plugin}.", "plugin_unknown",
                      field="plugin", choices=_off_choices(ctx.conn))
    title = _title(name)
    if _recorded(ctx.conn)[name]["status"] == "installed":
        raise Refusal(f"{title} is already switched on.", "plugin_already_on",
                      field="plugin", choices=_off_choices(ctx.conn))
    _check_can_enable(ctx.conn, name)
    p = REGISTRY.plugins[name]
    sh = Shown(ctx.currency)
    sh.title(f"Switch on the {title} plugin")
    sh.line("Adds", p.adds)
    if p.manifest.setup_action is not None:
        sh.line("Set-up", p.manifest.setup_action)
    sh.line("Connects to", ", ".join(p.manifest.capabilities.network) or "Nothing outside this computer.")
    if p.manifest.key_names:
        sh.line("Keys", _keys_line(name, list(p.manifest.key_names)))
    sh.line("What is sent", p.sends or "Nothing.")
    sh.line("From", f"{p.manifest.publisher} {p.version}")
    sh.line("Your books", "Nothing that is already there changes.")
    sh.book(NOTHING_POSTED)
    recorded = _recorded(ctx.conn)[name]
    token = hashlib.sha256("|".join((name, recorded["version"], recorded["manifest_digest"])).encode()).hexdigest()
    return Preview(sh.card(), token)


def commit_switch_on(ctx: Ctx, inp: SwitchOnPlugin, key: str) -> Result:
    name = _resolve(ctx.conn, inp.plugin)
    if name is None:
        raise Refusal(f"ERPClaw has no plugin called {inp.plugin}.", "plugin_unknown",
                      field="plugin", choices=_off_choices(ctx.conn))
    title = _title(name)
    if _recorded(ctx.conn)[name]["status"] == "installed":
        raise Refusal(f"{title} is already switched on.", "plugin_already_on",
                      field="plugin", choices=_off_choices(ctx.conn))
    enable_plugin(ctx.conn, name)
    audit(ctx, "switch_on_plugin", "plugin_install", name, detail={"status": "on"})
    return Result(f"{title} is on.", {"plugin": name, "status": "on"})


def read_set_switch_on(ctx: Ctx, inp: SwitchOnPlugin) -> list[tuple[str, str]]:
    """The install row of every recorded plugin: the card depends on each status it lists as a choice."""
    return [("plugin_install", name) for name in sorted(_recorded(ctx.conn))]


def find_switch_on(ctx: Ctx, key: str) -> Result | None:
    """A committed switch-on by its operation key, from its outcome row."""
    o = ctx.conn.execute(select(m.operation_outcome).where(m.operation_outcome.c.key == key,
                                                           m.operation_outcome.c.company_id == ctx.company_id,
                                                           m.operation_outcome.c.status == "committed")).mappings().first()
    if o is None:
        return None
    r = json.loads(o["result_json"])
    return Result(r.get("text") or "", r.get("data") or {})


SWITCH_ON_PLUGIN = WriteContract(
    "switch_on_plugin", "core", "write",
    "Switch on a plugin that ships with ERPClaw but is off in these books. When the owner asks for something no other tool does, check the plugins listed in the field plugin: one of them may add it. list_plugins lists what each adds and where it connects. The owner approves a card first. Calling this only prepares a card for the owner; nothing is switched on until the owner approves it, and declining changes nothing. The card shows what the plugin adds and where it connects. So when a switched-off plugin adds what the owner asked for, prepare this card at once instead of asking the owner whether to.",
    SwitchOnPlugin, preview=preview_switch_on, commit=commit_switch_on,
    find_by_operation_key=find_switch_on, read_set=read_set_switch_on,
    plain="switch on plugins", planned_name="switching on a plugin", moves_money=False,
    no_date_reason={"en": "switching on a plugin posts nothing."})


class ListPlugins(Input):
    pass


def run_list_plugins(ctx: Ctx, inp: ListPlugins) -> Result:
    """Every recorded plugin, on titles then off ones with what each adds, in title order."""
    rows = _recorded(ctx.conn)
    entries = []
    for name in REGISTRY.order:
        if name not in rows or name == "core":
            continue
        p = REGISTRY.plugins[name]
        entries.append({"name": name, "title": _title(name),
                        "status": "on" if rows[name]["status"] == "installed" else "off",
                        "adds": p.adds, "connects_to": list(p.manifest.capabilities.network)})
    entries.sort(key=lambda e: e["title"].casefold())
    on = [e["title"] for e in entries if e["status"] == "on"]
    off = [f"{e['title']} ({e['adds']})" if e["adds"] else e["title"] for e in entries if e["status"] == "off"]
    text = f"Switched on: {', '.join(on) if on else 'nothing'}.\nSwitched off: {', '.join(off) if off else 'nothing'}."
    return Result(text, {"rows": entries})


LIST_PLUGINS = Contract(
    "list_plugins", "core", "read", "List the plugins that ship with ERPClaw, on and off, with what each adds and where it connects. A plugin that is off can be switched on with switch_on_plugin.",
    ListPlugins, run=run_list_plugins,
    plain="list plugins", planned_name="the plugin list")
