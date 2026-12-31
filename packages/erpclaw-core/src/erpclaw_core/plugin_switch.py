"""Switching a recorded plugin on or off by approved card, and listing which plugins are on and off.

New books start with the default-tier plugins switched on; every other loaded plugin is recorded switched off. The
owner never runs an install command: a card says what the plugin adds and where it connects, and one approval
switches it on. Switching off is the same kind of card: it counts the open work only that plugin can close, and one
approval switches it off. Its records stay in the books and stay readable.
A connector whose manifest allows it takes one host the person names on its card: the card shows
it, the approval stores it on the install record of these books, and a later card shows it again until a new one
replaces it.
"""
from __future__ import annotations

import hashlib
import json
import re

from packaging.utils import canonicalize_name
from packaging.version import Version
from pydantic import Field
from sqlalchemy import select, update

from . import admission, connector_keys, dialect
from . import models as m
from .common import Ctx, Refusal, audit, company_ctx, now
from .contracts import Contract, Input, Preview, Result, Shown, WriteContract, state_token
from .db import demo_from_birth
from .manifest import PUBLISHER
from .plugins import REGISTRY, _dependents, disable_plugin, enable_plugin, signed_maker

OPEN_WORK_LOCK_CLASS = 0x4F50454E


def _recorded(conn) -> dict[str, dict]:
    """Every recorded plugin install by name, in no particular order."""
    return {r["name"]: dict(r) for r in conn.execute(select(m.plugin_install)).mappings()}


def recorded_host(conn, name: str) -> str | None:
    """The person's host these books record for the app, when one was named on its card."""
    return conn.execute(select(m.plugin_install.c.person_host).where(m.plugin_install.c.name == name)).scalar()


def _norm(text: str) -> str:
    """A name with case and spacing set aside, the only matching the switch-on allows besides the exact name."""
    return "".join(text.split()).casefold()


def _resolve(conn, raw: str) -> str | None:
    """The recorded plugin `raw` names: its name, or its title with case and spacing set aside. None when neither."""
    rows = _recorded(conn)
    if raw in rows:
        return raw
    return _resolve_title(raw, rows)


def _resolve_title(raw: str, names) -> str | None:
    want = _norm(raw)
    for name in REGISTRY.order:
        if name not in names or name == "core":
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


def _the_app(name: str) -> str:
    """The plugin's title followed by "app", said once when the title already ends in it."""
    title = _title(name)
    return title if title.casefold().split()[-1] == "app" else f"{title} app"


def _unknown_app(raw: str, choices: list[dict]) -> Refusal:
    if raw == "core":
        return Refusal("The core of ERPClaw is always on.", "plugin_is_core", field="plugin", choices=choices)
    shipped = raw if raw in REGISTRY.plugins else _resolve_title(raw, REGISTRY.plugins)
    text = (f"The {_the_app(shipped)} ships with ERPClaw and is not set up in these books."
            if shipped is not None else f"ERPClaw has no app called {raw}.")
    return Refusal(text, "plugin_unknown", field="plugin", choices=choices)


def _keys_line(name: str, key_names: list[str]) -> str:
    """Each key name in words, with whether the app gave it. Names only, never any part of a value."""
    have = connector_keys.given(name)
    return ", ".join(f"{key.replace('_', ' ')} (given by the ERPClaw app)" if key in have else
                     f"{key.replace('_', ' ')} (not given yet: add it in the ERPClaw app)"
                     for key in key_names)


def _check_can_enable(conn, name: str) -> None:
    """Every check `enable_plugin` runs, without writing: the books, the dependency and the filled-slot checks (one
    message connector, and at most one enabled app for each one-filler slot)."""
    from .plugins import _check_filler_slots, check_books

    check_books(conn)
    p = REGISTRY.plugins[name]
    rows = _recorded(conn)
    for dep in p.manifest.depends:
        if rows.get(dep, {}).get("status") != "installed":
            raise Refusal(f"The {name} app needs {dep} installed and enabled in these books first.",
                          "plugin_dependency")
    _check_filler_slots(rows, p)


_UNUSABLE_HOST = "That host cannot be used. Name the shop host, for example shop.example.com."
_HOST_LABEL = re.compile(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?")


def _usable_host(host: str) -> bool:
    """A host name a person may name: lower case ASCII letters, digits, dots and dashes, at least one dot, no empty
    part, no address made of numbers, not the local host, no dot at the end, at most 253 characters."""
    if not 0 < len(host) <= 253 or host == "localhost" or host.endswith(".localhost"):
        return False
    labels = host.split(".")
    return (len(labels) > 1 and all(_HOST_LABEL.fullmatch(label) for label in labels)
            and labels[-1][0].isalpha())


def _card_host(conn, name: str, given: str | None) -> str | None:
    """The host the card shows and stores: the one named, else the one these books store; None for an app that
    takes no host. Refuses a host sent for such an app, and a host that cannot be used or is missing."""
    p = REGISTRY.plugins[name]
    if not p.manifest.person_host:
        if given is not None:
            raise Refusal(f"{_title(name)} connects only to its own hosts, so it takes no host you name.",
                          "host_not_for_app", field="host")
        return None
    host = given if given is not None else _recorded(conn)[name].get("person_host")
    if host is None or not _usable_host(host):
        raise Refusal(_UNUSABLE_HOST, "host_not_usable", field="host")
    return host


def _connects_to(name: str, host: str | None) -> list[str]:
    """The manifest's hosts, then the person's host when there is one."""
    hosts = list(REGISTRY.plugins[name].manifest.capabilities.network)
    return hosts + [host] if host is not None and host not in hosts else hosts


class SwitchOnPlugin(Input):
    plugin: str = Field(min_length=1, max_length=120,
                        description="The app to switch on, as list_plugins names it.")
    host: str | None = Field(default=None, max_length=300,
                             description="For an app that connects to the person's own shop: the shop's host, "
                                         "as shop.example.com. Leave it out for every other app.")

    def takes_no_date(self, ctx: Ctx) -> bool:
        """Switching on a plugin posts nothing, so it takes no date."""
        return True


def preview_switch_on(ctx: Ctx, inp: SwitchOnPlugin) -> Preview:
    from .core_contracts import NOTHING_POSTED

    name = _resolve(ctx.conn, inp.plugin)
    if name is None:
        raise _unknown_app(inp.plugin, _off_choices(ctx.conn))
    title = _title(name)
    if _recorded(ctx.conn)[name]["status"] == "installed":
        raise Refusal(f"{title} is already switched on.", "plugin_already_on",
                      field="plugin", choices=_off_choices(ctx.conn))
    _check_can_enable(ctx.conn, name)
    host = _card_host(ctx.conn, name, inp.host)
    p = REGISTRY.plugins[name]
    sh = Shown(ctx.currency)
    sh.title(f"Switch on the {_the_app(name)}")
    sh.line("Adds", p.adds)
    if p.manifest.setup_action is not None:
        sh.line("Set-up", p.manifest.setup_action)
    sh.line("Connects to", ", ".join(_connects_to(name, host)) or "Nothing outside this computer.")
    if host is not None:
        sh.line("Host", f"{host}, the host you named. The app's key is sent there.")
    if p.manifest.key_names:
        sh.line("Keys", _keys_line(name, list(p.manifest.key_names)))
    sh.line("What is sent", p.sends or "Nothing.")
    maker = signed_maker(name)
    if maker is not None:
        sh.line("From", f"{maker} {p.version}, reviewed by AvanSaber")
    elif p.manifest.publisher != PUBLISHER and demo_from_birth(ctx.conn):
        sh.line("From", f"{p.manifest.publisher} {p.version}, not signed, not reviewed by AvanSaber")
    else:
        sh.line("From", f"{p.manifest.publisher} {p.version}")
    sh.line("Your books", "Nothing that is already there changes.")
    sh.book(NOTHING_POSTED)
    recorded = _recorded(ctx.conn)[name]
    parts = (name, recorded["version"], recorded["manifest_digest"], recorded["artifact_digest"]) \
        + ((host,) if host is not None else ())
    token = hashlib.sha256("|".join(parts).encode()).hexdigest()
    return Preview(sh.card(), token)


def commit_switch_on(ctx: Ctx, inp: SwitchOnPlugin, key: str) -> Result:
    name = _resolve(ctx.conn, inp.plugin)
    if name is None:
        raise _unknown_app(inp.plugin, _off_choices(ctx.conn))
    title = _title(name)
    if _recorded(ctx.conn)[name]["status"] == "installed":
        raise Refusal(f"{title} is already switched on.", "plugin_already_on",
                      field="plugin", choices=_off_choices(ctx.conn))
    host = _card_host(ctx.conn, name, inp.host)
    stored = _recorded(ctx.conn)[name].get("person_host")
    enable_plugin(ctx.conn, name)
    if host is not None and host != stored:
        ctx.conn.execute(update(m.plugin_install).where(m.plugin_install.c.name == name).values(person_host=host))
    audit(ctx, "switch_on_plugin", "plugin_install", name,
          detail={"status": "on"} if host is None else {"status": "on", "host": host})
    return Result(f"The {_the_app(name)} is on.", {"plugin": name, "status": "on"})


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


def _staged_candidate(candidate_id: str) -> admission.StagedCandidate:
    """The staged candidate the ID names, checked as data; else a refusal naming what failed."""
    try:
        return admission.read_staged_candidate(candidate_id)
    except admission.AdmissionRefused as exc:
        raise Refusal(str(exc), "candidate_refused", field="candidate_id") from exc


def _candidate_title(candidate: admission.StagedCandidate) -> str:
    return candidate.card.get("title") or candidate.name


class _CheckAgain(Refusal):
    """The add card cannot take a checked app until it is checked again."""


def _replaced_record(ctx: Ctx, candidate: admission.StagedCandidate, title: str) -> dict | None:
    """The install record these books hold for the candidate's app, None for an app new to them, once the books
    can take it: not already approved at this version, not older than a version they hold, and checked beside
    every other app they have approved."""
    approvals = admission.read_approvals(ctx.conn)
    distribution = canonicalize_name(candidate.distribution)
    checked = {tuple(entry) for entry in candidate.card.get("beside", [])}
    held = []
    unchecked = False  # told only when nothing else stands in the way
    for approval in approvals:
        if canonicalize_name(approval.distribution) != distribution:
            if (canonicalize_name(approval.distribution), approval.name, approval.version,
                    approval.files_digest) not in checked:
                unchecked = True
            continue
        if approval.name != candidate.name:
            raise Refusal(f"These books already hold this app under the name {approval.name}, so {title} cannot "
                          "replace it.", "candidate_refused", field="candidate_id")
        if approval.version == candidate.version:
            raise Refusal(f"{title} is already recorded for these books.", "app_already_added",
                          field="candidate_id")
        held.append(approval.version)
    record = _recorded(ctx.conn).get(candidate.name)
    if record is not None:
        held.append(record["version"])
    newest = max(held, key=Version, default=None)
    if newest is not None and Version(newest) > Version(candidate.version):
        raise Refusal(f"These books already hold {title} {newest}. An older version is not added.",
                      "app_version_older", field="candidate_id")
    if unchecked:
        raise _CheckAgain(f"Another app was approved for these books after {title} was checked. Check {title} "
                          "again before adding it.", "candidate_refused", field="candidate_id")
    return record


def _your_books(record: dict | None, version: str) -> str:
    """What approving does to these books: a new app is added switched off by the owner update (the start of the
    server alone records no app); a new version of an app they record replaces the old one and keeps that record's
    on or off."""
    if record is None:
        return ("Nothing changes now. When the owner runs erpclaw-books-update, the app is added switched off; its "
                "own switch-on card turns it on.")
    stays = ("The app is on now and stays on, with no new switch-on card." if record["status"] == "installed"
             else "The app is off now and stays off; its own switch-on card turns it on.")
    return (f"Nothing changes now. When ERPClaw starts again and the owner update runs, version {version} "
            f"replaces version {record['version']}. {stays}")


def _adds_connections(card: dict, record: dict | None) -> list[str]:
    """The new app's own hosts, then the person's: the one these books already record, when they record one."""
    connects = list(card["network_hosts"])
    if not card["person_host"]:
        return connects
    host = record.get("person_host") if record is not None else None
    if host is not None:
        if host not in connects:
            connects.append(f"{host}, the host you named")
    elif record is not None and record["status"] == "installed":  # stays on, so no switch-on card follows
        connects.append("a host of your own, which you name by switching the app off and on again")
    else:
        connects.append("a host you name on its switch-on card")
    return connects


def offered_candidates(ctx: Ctx, candidates: tuple) -> tuple:
    """The candidates to offer for the add card: those it would take from these books, and those it would take once
    checked again, so that its words say so. One they already approve, or would refuse for another reason, is not."""
    offered = []
    for candidate in candidates:
        try:
            _replaced_record(ctx, candidate, _candidate_title(candidate))
        except _CheckAgain:
            pass
        except Refusal:
            continue
        offered.append(candidate)
    return tuple(offered)


class AddApp(Input):
    candidate_id: str = Field(min_length=1, max_length=120,
                              description="The staged candidate ID of the checked app, as the tool list names it.")

    def takes_no_date(self, ctx: Ctx) -> bool:
        """Adding an app posts nothing, so it takes no date."""
        return True


def preview_add_app(ctx: Ctx, inp: AddApp) -> Preview:
    from .core_contracts import NOTHING_POSTED

    candidate = _staged_candidate(inp.candidate_id)
    card = candidate.card
    title = _candidate_title(candidate)
    record = _replaced_record(ctx, candidate, title)
    connects = _adds_connections(card, record)
    sh = Shown(ctx.currency)
    sh.title(f"Add the {title} app {candidate.version}")
    sh.line("Adds", card["adds"] or "Nothing.")
    sh.line("Connects to", ", ".join(connects) or "Nothing outside this computer.")
    if card["key_names"]:
        sh.line("Keys", ", ".join(key.replace("_", " ") for key in card["key_names"]))
    sh.line("What is sent", card["sends"] or "Nothing.")
    sh.line("Made by", candidate.statement.maker)
    sh.line("Reviewed by", f"AvanSaber ({candidate.signature_id})")
    sh.line("Your books", _your_books(record, candidate.version))
    sh.book(NOTHING_POSTED)
    token = state_token(candidate.candidate_id, candidate.distribution, candidate.name, candidate.version,
                        candidate.manifest_digest, candidate.files_digest, candidate.signature_id,
                        candidate.statement.maker, candidate.trial_backup_digest,
                        _your_books(record, candidate.version), json.dumps(connects),
                        json.dumps(card, sort_keys=True, separators=(",", ":")))
    return Preview(sh.card(), token)


def commit_add_app(ctx: Ctx, inp: AddApp, key: str) -> Result:
    candidate = _staged_candidate(inp.candidate_id)
    title = _candidate_title(candidate)
    record = _replaced_record(ctx, candidate, title)
    root = admission.approved_root()
    if root is None:
        raise Refusal("ERPClaw has no approved apps folder, so it cannot record this app for these books.",
                      "candidate_refused", field="candidate_id")
    from types import MappingProxyType

    files = {}
    for parent, _, names in candidate.folder.walk():
        for name in names:
            path = parent / name
            files[path.relative_to(candidate.folder).as_posix()] = path.read_bytes()
    wheel = admission.InspectedWheel(candidate.distribution, candidate.name, candidate.version,
                                     candidate.files_digest, MappingProxyType(files))
    try:
        admission.unpack_approved(wheel, candidate.statement_bytes, candidate.signature,
                                  approved_apps=root)
    except admission.AdmissionRefused as exc:
        raise Refusal(str(exc), "candidate_refused", field="candidate_id") from exc
    from . import approvals

    person = approvals.approver(ctx)
    ctx.conn.execute(m.app_approval.insert().values(
        distribution=candidate.distribution, name=candidate.name, version=candidate.version,
        manifest_digest=candidate.manifest_digest, files_digest=candidate.files_digest,
        signature_id=candidate.signature_id,
        approver=person["name"] if person is not None else ctx.actor,
        approved_at=now(), card_key=key))
    status = "on" if record is not None and record["status"] == "installed" else "off"
    after = ("When the owner runs erpclaw-books-update, the app is added switched off." if record is None else
             f"When ERPClaw starts again and the owner update runs, it replaces version {record['version']} and "
             f"stays {status}.")
    return Result(f"{title} is recorded for these books. {after}",
                  {"app": candidate.name, "distribution": candidate.distribution,
                   "version": candidate.version, "status": status})


def read_set_add_app(ctx: Ctx, inp: AddApp) -> list[tuple[str, str]]:
    """The install row of every recorded plugin: the card depends on each status it lists beside the candidate."""
    return [("plugin_install", name) for name in sorted(_recorded(ctx.conn))]


ADD_APP = WriteContract(
    "add_app", "core", "write",
    "Add a checked outside app for these books. Calling this only prepares a card for the owner; nothing is "
    "added until the owner approves it, and declining changes nothing. The card shows what the app adds, where "
    "it connects, its key names, what is sent, who made it and who reviewed it. Approval records the exact "
    "checked package for these books. A new app is added switched off when the owner runs erpclaw-books-update; "
    "list_plugins then lists it, and switch_on_plugin switches it on. A new version of an app these books record "
    "replaces the old one after the owner update and stays on or off as recorded; an older version is refused.",
    AddApp, preview=preview_add_app, commit=commit_add_app,
    find_by_operation_key=find_switch_on, read_set=read_set_add_app,
    plain="add apps", planned_name="adding an app", moves_money=False,
    no_date_reason={"en": "Adding an app posts nothing."}, policy_class="ask")


SWITCH_ON_PLUGIN = WriteContract(
    "switch_on_plugin", "core", "write",
    "Switch on an app in ERPClaw, shipped or added, that is set up in these books and switched off. When the person asks for something no other "
    "tool does, check the apps listed in the field 'plugin': one may add it. list_plugins lists what each adds and "
    "where it connects. Calling this only prepares a card. The owner approves a card first. Someone else can "
    "approve it in the owner's place only if they have permission to approve, post and manage apps. "
    "Declining records the decision and leaves the app switched off. "
    "The card shows what the app adds and where it connects. When one of the apps offered here adds what the person "
    "asked for, prepare this card at once.",
    SwitchOnPlugin, preview=preview_switch_on, commit=commit_switch_on,
    find_by_operation_key=find_switch_on, read_set=read_set_switch_on,
    plain="switch on apps", planned_name="switching on an app", moves_money=False,
    no_date_reason={"en": "switching on an app posts nothing."}, policy_class="ask")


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
        stored = rows[name].get("person_host") if p.manifest.person_host else None
        entries.append({"name": name, "title": _title(name),
                        "status": "on" if rows[name]["status"] == "installed" else "off",
                        "adds": p.adds, "connects_to": _connects_to(name, stored)})
    entries.sort(key=lambda e: e["title"].casefold())
    on = [e["title"] for e in entries if e["status"] == "on"]
    off = [f"{e['title']} ({e['adds']})" if e["adds"] else e["title"] for e in entries if e["status"] == "off"]
    text = f"Switched on: {', '.join(on) if on else 'nothing'}.\nSwitched off: {', '.join(off) if off else 'nothing'}."
    unrecorded = sorted((_title(name) for name in REGISTRY.order if name not in rows and name != "core"),
                        key=str.casefold)
    if unrecorded:
        text += f"\nNot set up in these books: {', '.join(unrecorded)}."
    return Result(text, {"rows": entries})


LIST_PLUGINS = Contract(
    "list_plugins", "core", "read", "List the apps in ERPClaw, on and off in these books, including added apps, "
    "with what each adds and where it connects. The list also names shipped apps that are not set up in these books. "
    "Use the current choices in switch_on_plugin to see which apps to offer.",
    ListPlugins, run=run_list_plugins,
    plain="list apps", planned_name="the app list")


def _on_choices(conn) -> list[dict]:
    """Every recorded plugin that is on, by title, as the switch-off refusal's choices."""
    rows = _recorded(conn)
    names = [n for n in REGISTRY.order if n in rows and rows[n]["status"] == "installed" and n != "core"]
    names.sort(key=lambda n: (REGISTRY.plugins[n].title or n).casefold())
    return [{"label": REGISTRY.plugins[n].title or n, "ref": n} for n in names]


def _check_can_disable(conn, raw: str) -> str:
    """The plugin `raw` names, once every switch-off check passes; else the first refusal: unknown, the core, already
    off, posted documents of its voucher types, then plugins that are on and need it."""
    name = "core" if raw == "core" else _resolve(conn, raw)
    if name is None or name not in REGISTRY.plugins:
        raise _unknown_app(raw, _on_choices(conn))
    if name == "core":
        raise Refusal("The core of ERPClaw is always on; it cannot be switched off.", "plugin_is_core",
                      field="plugin", choices=_on_choices(conn))
    title = _title(name)
    rows = _recorded(conn)
    if rows[name]["status"] != "installed":
        raise Refusal(f"{title} is already switched off.", "plugin_already_off",
                      field="plugin", choices=_on_choices(conn))
    types = list(REGISTRY.plugins[name].manifest.voucher_types)
    kinds = types + [t + ":reversal" for t in types]
    if kinds and conn.execute(select(m.posting.c.id).where(m.posting.c.voucher_type.in_(kinds)).limit(1)).first():
        raise Refusal(f"{title} cannot be switched off: documents it posted are in these books.",
                      "plugin_has_postings", field="plugin")
    dependents = _dependents(rows, name, ("installed",))
    if dependents:
        raise Refusal(f"{title} cannot be switched off while {', '.join(_title(n) for n in dependents)} "
                      f"{'needs' if len(dependents) == 1 else 'need'} it; switch "
                      f"{'that' if len(dependents) == 1 else 'those'} off first.",
                      "plugin_has_dependents", field="plugin", dependents=dependents)
    return name


def _words(service: str, count: int) -> str:
    """A count in words from the open-work service's name: "2 draft invoices", "1 draft invoice"."""
    noun = service.replace("_", " ")
    return f"{count} {noun[:-1] if count == 1 and noun.endswith('s') else noun}"


def _work_line(kind: str, count: int, closed_by: tuple[str, ...]) -> str:
    tools = f" (finish each with {' or '.join(closed_by)})" if closed_by else ""
    return f"{_words(kind, count)}{tools}"


def _open_work_service(name: str):
    service = REGISTRY.plugins[name].manifest.open_work
    return REGISTRY.services.get(f"{name}.{service}") if service else None


def _counts_by_company(service) -> bool:
    """Counts by record kind can be collected from each company. List-shaped services use the card company."""
    return service is not None and service.effect == "read" and "open_counts" in service.output_model.model_fields


def uses_books_open_work(name: str | None) -> bool:
    return name in REGISTRY.plugins and _counts_by_company(_open_work_service(name))


def books_view_needed(conn, action: str, args: dict) -> bool:
    if action != "switch_off_plugin":
        return False
    return uses_books_open_work(_resolve(conn, args["plugin"]))


def lock_books_open_work(conn, action: str, app: str, args: dict) -> bool:
    """Exclude app writes while a books-wide switch-off recounts and commits.

    App approvals take a shared transaction lock before checking enablement.
    Switch-off takes the exclusive lock in the same order, before the chain lock.
    """
    switching_off = action == "switch_off_plugin"
    name = _resolve(conn, args["plugin"]) if switching_off else app
    if not uses_books_open_work(name):
        return False
    dialect.named_lock(conn, OPEN_WORK_LOCK_CLASS, name, exclusive=switching_off)
    return switching_off


def holds_books_view(conn, principal: dict) -> bool:
    grant = m.principal_grant.c
    visible = select(grant.company_id).where(grant.principal_id == principal["id"], grant.permission == "view")
    missing = select(m.company.c.id).where(m.company.c.id.not_in(visible)).exists()
    return not principal["disabled"] and not conn.execute(select(missing)).scalar_one()


def require_books_view(conn, principal: dict) -> None:
    if not holds_books_view(conn, principal):
        raise Refusal("Your view permissions do not cover these books.", "forbidden")


def _books_open_work(ctx: Ctx, service) -> list[str]:
    """Read each company through the app's per-company service and keep its counts together."""
    companies = ctx.conn.execute(select(m.company.c.id, m.company.c.name).order_by(m.company.c.name)).all()
    inp = service.input_model.model_validate({})
    closed_by = getattr(service.output_model, "closed_by_kind", {})
    lines = []
    for company_id, name in companies:
        company = ctx if company_id == ctx.company_id else company_ctx(ctx.conn, company_id=company_id)
        counts = service.output_model.model_validate(service.fn(company, inp)).open_counts
        work = [_work_line(kind, count, closed_by.get(kind, ())) for kind, count in counts.items() if count]
        if len(companies) > 1:
            lines.extend(f"{name} — {line}" for line in work)
        elif work:
            lines.append("; ".join(work))
    return lines


def _open_work(ctx: Ctx, name: str) -> list[str]:
    """Render older reads alongside the work due today. A read that refuses shows its count as unavailable."""
    p = REGISTRY.plugins[name]
    lines = []
    open_work = p.manifest.open_work
    svc = _open_work_service(name)
    if svc is not None and svc.effect == "read":
        try:
            out = svc.output_model.model_validate(svc.fn(ctx, svc.input_model.model_validate({})))
        except Refusal:
            lines.append(f"{open_work.replace('_', ' ')} (count unavailable)")
            out = None
        if out is not None:
            data = out.model_dump()
            count = sum(len(v) for v in data.values() if isinstance(v, list))
            if count:
                lines.append(_work_line(open_work, count, getattr(svc.output_model, "closed_by", ())))
    for decl in p.manifest.due_work:
        svc = REGISTRY.services.get(f"{name}.{decl.service}")
        if svc is None or svc.effect != "read":
            continue
        try:
            out = svc.output_model.model_validate(svc.fn(ctx, svc.input_model.model_validate({"date": ctx.today})))
        except Refusal:
            lines.append(f"{decl.service.replace('_', ' ')} (count unavailable)")
            continue
        if out.count:
            actions = [b.action for b in decl.batches]
            tools = f" (finish with {' or '.join(actions)})" if actions else ""
            lines.append(f"{(out.summary or '').strip() or out.count}{tools}")
    return lines


class SwitchOffPlugin(Input):
    plugin: str = Field(min_length=1, max_length=120,
                        description="The app to switch off, as list_plugins names it.")

    def takes_no_date(self, ctx: Ctx) -> bool:
        """Switching off a plugin posts nothing, so it takes no date."""
        return True


def preview_switch_off(ctx: Ctx, inp: SwitchOffPlugin) -> Preview:
    from .core_contracts import NOTHING_POSTED

    name = _check_can_disable(ctx.conn, inp.plugin)
    title = _title(name)
    service = _open_work_service(name)
    by_company = _counts_by_company(service)
    work = _books_open_work(ctx, service) if by_company else _open_work(ctx, name)
    lines = (work if by_company else ["; ".join(work)]) or ["None."]
    if by_company and "shown_lines" in ctx.extra:
        approved_work = [value for label, value in ctx.extra["shown_lines"] if label == "Open work"]
        if lines != approved_work:
            raise Refusal("Open work changed since this card; ask again.", "open_work_changed")
    sh = Shown(ctx.currency)
    sh.title(f"Switch off the {_the_app(name)}")
    for line in lines:
        sh.line("Open work", line or "None.")
    sh.line("Your books", "Nothing is deleted: its records stay readable, and a card can switch it on again.")
    sh.book(NOTHING_POSTED)
    recorded = _recorded(ctx.conn)[name]
    token = hashlib.sha256("|".join((name, recorded["status"], recorded["version"], recorded["manifest_digest"],
                                     *work)).encode()).hexdigest()
    return Preview(sh.card(), token)


def commit_switch_off(ctx: Ctx, inp: SwitchOffPlugin, key: str) -> Result:
    name = _check_can_disable(ctx.conn, inp.plugin)
    disable_plugin(ctx.conn, name)
    audit(ctx, "switch_off_plugin", "plugin_install", name, detail={"status": "off"})
    return Result(f"The {_the_app(name)} is off.", {"plugin": name, "status": "off"})


SWITCH_OFF_PLUGIN = WriteContract(
    "switch_off_plugin", "core", "write",
    "Switch off an app that is on in these books. The card shows available counts of open work only that app can "
    "close and names tools where the app declares them. It shows when a count is unavailable. Switching off is "
    "refused while documents the app posted are in the books, or while an app that is on needs it. Its records "
    "stay readable, and switch_on_plugin can switch it on again.",
    SwitchOffPlugin, preview=preview_switch_off, commit=commit_switch_off,
    find_by_operation_key=find_switch_on, read_set=read_set_switch_on,
    plain="switch off apps", planned_name="switching off an app", moves_money=False,
    no_date_reason={"en": "switching off an app posts nothing."}, policy_class="ask")
