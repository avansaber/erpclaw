"""The capability catalogue and request outcomes.

The catalogue is generated, never kept by hand: the contracts and metrics of
the plugins installed in these books (installed), those of first-party plugins
these books have not installed (available), and the planned product areas in
`planned.json`, which is generated outside the engine.
It also holds what ERPClaw never offers (unsupported), so such a request is
answered with the reason and the way to get the same result.
The engine decides the outcome, and the replies to
a planned, available, unsupported, unmatched or unsure request are composed
here from fixed text, so no figure can appear in them. Each refusal names the
catalogue id of what it refused (`Decision.capability`).
"""
from __future__ import annotations

import json
from dataclasses import dataclass, field
from pathlib import Path

from sqlalchemy.engine import Connection

from ..common import check_capability
from ..contracts import FIGURES_ID, figures_planned_text, planned_capability, planned_reply, planned_text
from ..plugins import REGISTRY, _recorded_and_enabled, enabled_plugins, load_plugins

PLANNED = Path(__file__).with_name("planned.json")
MAX_CHOICES = 3
NO_MATCH = "unsupported.no_match"  # outcome d with no entry: the request matched nothing ERPClaw has or plans
SETUP = "set_up_company"  # the one operation of books not set up yet: never something to ask for instead


def __getattr__(name: str):
    # Core contracts imports this catalogue; resolve its text binding after initialization.
    if name == "say":
        from ..core_contracts import say
        globals()[name] = say
        return say
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")


@dataclass(frozen=True)
class Unsupported:
    """Something ERPClaw never offers, by design: its reply gives the reason and the way to the same result, and
    `remedy` names the operation that way runs through, so the reply can say when it is not switched on."""
    id: str
    name: str
    reply: str
    remedy: str


UNSUPPORTED = (
    Unsupported("unsupported.edit_posted", "editing a posted document in place",
                "A posted document can't be edited in place: the books never change a posted entry. To correct an "
                "invoice, cancel it and issue a new one.", "cancel_invoice"),
)


@dataclass(frozen=True)
class Entry:
    id: str
    kind: str  # operation | metric | area
    name: str
    description: str
    state: str  # installed | available | planned | unsupported
    plugin: str | None = None
    wave: str | None = None
    target: str | None = None  # the contract or metric name an installed entry runs
    reply: str = ""  # an unsupported entry's fixed reply, for these books; a planned area's own answer, if any
    instead_of: tuple[str, ...] = ()  # a planned area's: the operations it answers in place of, when its words are said
    unresolved_area: Entry | None = None  # area to use when a bound planned operation was not picked
    except_exact_phrases: tuple[str, ...] = ()
    matched: tuple[str, ...] = field(default=(), compare=False)


def capability(entry: Entry) -> str:
    """The catalogue id a refusal of this entry carries: planned.*, unsupported.* or available.*."""
    if entry.state == "unsupported" or entry.kind == "area":  # their own ids are planned.* and unsupported.*
        return entry.id
    if entry.state == "planned":
        if entry.kind == "metric":
            return FIGURES_ID
        return planned_capability(REGISTRY.contracts[entry.target])
    return f"{entry.state}.{entry.id}"


def operation_label(name: str) -> str:
    return " ".join({"plugin": "app", "plugins": "apps"}.get(word, word) for word in name.split("_"))


def _on(contract, enabled: set[str]) -> bool:
    return REGISTRY.contract_plugin[contract.name] in enabled and not contract.planned


def stock_item_creation_on(enabled: set[str]) -> bool:
    """The item kind question and catalogue share the registered stock setup's availability."""
    contract = REGISTRY.contracts.get("add_item")
    return (contract is not None and _on(contract, enabled) and "stock" in enabled
            and "stock.make_stock_item" in REGISTRY.services)


def switched_on_names(conn: Connection) -> list[str]:
    """The plain names of the operations switched on in these books, in registry order, each once."""
    from ..core_contracts import TEXT, LANGUAGE
    load_plugins()
    enabled = enabled_plugins(conn)
    names = []
    metrics = [m for n, m in REGISTRY.metrics.items() if REGISTRY.metric_plugin[n] in enabled]
    for c in REGISTRY.contracts.values():
        if not _on(c, enabled) or c.name in (SETUP, "consent_hosted_model"):
            continue
        if c.name == "get_metric" and (any(m.planned for m in REGISTRY.metrics.values()) or
                                       len(metrics) != len(REGISTRY.metrics)):
            names.extend(TEXT[LANGUAGE].get("metric_" + m.name + "_plain", m.title.lower())
                         for m in metrics if not m.planned)
        else:
            names.append(c.plain or operation_label(c.name))
    return list(dict.fromkeys(names))


def switched_on(conn: Connection) -> str:
    """One sentence listing what is switched on in these books, from the enabled operations' plain names (no figure
    can appear in it): what the owner can ask for instead."""
    names = switched_on_names(conn)
    if not names:
        return "Nothing is switched on in these books yet."
    listed = names[0] if len(names) == 1 else (" and ".join(names) if len(names) == 2
                                               else ", ".join(names[:-1]) + ", and " + names[-1])
    return f"Right now I can {listed}."


def _unsupported_reply(u: Unsupported, enabled: set[str]) -> str:
    remedy = REGISTRY.contracts.get(u.remedy)
    if remedy is None or _on(remedy, enabled):
        return u.reply
    if remedy.planned:
        return f"{u.reply} {planned_reply(remedy)}"
    name = remedy.planned_name or operation_label(remedy.name)
    return f"{u.reply} {name[0].upper()}{name[1:]} is not switched on in these books."


def _planned_data() -> dict:
    data = json.loads(PLANNED.read_text())
    if not isinstance(data.get("entries"), list):
        raise ValueError("catalogue entries must be a list")
    return data


def _planned() -> list[dict]:
    data = _planned_data()
    entries = data["entries"]
    if count := data.get("customer_count"):
        entries.append(count)
    return entries


def _off_app_reply(plugin: str, recorded: set[str]) -> str:
    status = ("is switched off" if plugin in recorded else "ships with ERPClaw and is not set up")
    return f"That needs the {plugin} app, which {status} in these books."


def catalogue(conn: Connection) -> list[Entry]:
    """Every entry for these books, sorted by id."""
    from ..core_contracts import say
    load_plugins()
    recorded, enabled = _recorded_and_enabled(conn)
    stock_on = stock_item_creation_on(enabled)
    planned = _planned()
    delivered = {area for name in enabled if name in REGISTRY.plugins
                 for area in REGISTRY.plugins[name].manifest.planned_areas}
    out: list[Entry] = []
    for c in REGISTRY.contracts.values():
        if c.name in ("get_metric", "consent_hosted_model"):  # metrics are entries of their own; get_metric is how they run
            continue
        plugin = REGISTRY.contract_plugin[c.name]
        out.append(Entry(f"op.{c.name}", "operation", operation_label(c.name), c.description,
                         "planned" if c.planned else "installed" if plugin in enabled else "available", plugin,
                         wave=c.planned, target=c.name,
                         reply=_off_app_reply(plugin, recorded) if not c.planned and plugin not in enabled else ""))
    for mt in REGISTRY.metrics.values():
        plugin = REGISTRY.metric_plugin[mt.name]
        out.append(Entry(f"metric.{mt.name}", "metric", mt.title, mt.definition,
                         "planned" if mt.planned else "installed" if plugin in enabled else "available", plugin,
                         wave=mt.planned, target=mt.name,
                         reply=_off_app_reply(plugin, recorded) if not mt.planned and plugin not in enabled else ""))
    for a in planned:
        if a["id"] == "planned.stock_item" and stock_on:
            continue  # these requests now go through add_item
        if a["id"] in delivered or (a.get("installed_as") and all(p in enabled for p in a["installed_as"])):
            continue  # delivered by plugins installed in these books
        out.append(Entry(a["id"], "area", a["name"], a["name"], "planned", wave=a["wave"],
                         reply=(say("customer_count_reply") if a["id"] == "planned.customer_counts" else a.get("reply", "")),
                         instead_of=tuple(a.get("instead_of", ())),
                         except_exact_phrases=tuple(a.get("except_exact_phrases", ()))))
    for u in UNSUPPORTED:
        out.append(Entry(u.id, "operation", u.name, u.name, "unsupported",
                         reply=_unsupported_reply(u, enabled)))
    return sorted(out, key=lambda e: e.id)


@dataclass(frozen=True)
class Decision:
    outcome: str  # a | c | d | e (b lands when installs go through cards)
    entry: Entry | None
    text: str | None  # the fixed reply for c, d and e; None for a, which runs
    choices: tuple[str, ...] = ()
    capability: str | None = None  # the catalogue id a refusal (b, c or d) names; one cannot be made without it

    def __post_init__(self):
        if self.outcome in ("b", "c", "d"):
            check_capability(self.capability)


def decide(candidates: list[Entry], pick: str, on_now: str = "") -> Decision:
    """The engine's outcome for the model's pick among the candidates. `on_now` is the sentence listing what is
    switched on in these books (`switched_on`), which a reply to a request ERPClaw does not do ends with."""
    chosen = next((e for e in candidates if e.id == pick), None)
    tail = f" {on_now}" if on_now else ""
    if pick == "none":
        return Decision("d", None, "ERPClaw does not do that yet. If you need it, just say so: requests like this "
                                   "are recorded, so it is clear what to build next." + tail, capability=NO_MATCH)
    if pick == "unsure" or chosen is None:
        return _unsure(candidates, on_now)
    if chosen.state == "installed":
        return Decision("a", chosen, None)
    if chosen.state == "available":
        return Decision("c", chosen, chosen.reply or f"That needs the {chosen.plugin} app, which is not switched "
                                     "on in these books.", capability=capability(chosen))
    if chosen.state == "unsupported":
        return Decision("d", chosen, chosen.reply + tail, capability=capability(chosen))
    if chosen.kind == "metric":  # a figure is named as figures and reports, never by its own title
        text = figures_planned_text(chosen.wave)
    elif chosen.kind == "operation":
        text = planned_reply(REGISTRY.contracts[chosen.target])
    else:  # an area's own planned answer, if it has one
        text = chosen.reply or planned_text(chosen.name, chosen.wave)
    return Decision("c", chosen, text, capability=capability(chosen))


def _unsure(candidates: list[Entry], on_now: str) -> Decision:
    """No single pick: one that ERPClaw lacks gives its own outcome; otherwise a choice, never of one."""
    pool = list(candidates)
    if len(pool) == 1:
        if pool[0].state == "installed":
            pool = []  # never a choice of one: nothing to choose between
        else:
            return decide(pool, pool[0].id, on_now)
    names = tuple(e.name for e in pool[:MAX_CHOICES])
    if not names:  # nothing to choose between: ask, and claim nothing about support or demand
        return Decision("e", None, "I'm not sure what you would like me to do. Could you say it another way?")
    return Decision("e", None, "Which did you mean? " + "; ".join(f"({i}) {n}" for i, n in enumerate(names, 1)) + ".",
                    names)
