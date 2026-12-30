"""Plugin loader, registry, slots and per-books installs.

Bundled plugins are found through the `erpclaw.plugins` entry-point group,
and approved outside apps in the approved apps folder. Each one exposes a
PLUGIN object: its manifest (`manifest.py`) plus the contracts, metrics, slot
callbacks and services the manifest declares. All load in process; this is not
a sandbox. The loader fails closed: a plugin that breaks a rule stops the
engine from starting, with the rule and the fix. One case goes on: an approved
outside app that is revoked, or whose folder fails its check before its code is
imported, is left out, and the books that record it do not open.
"""
from __future__ import annotations

import importlib
import logging
import re
import sys
import types
import typing
from dataclasses import dataclass, field, replace
from datetime import date
from functools import lru_cache
from importlib.metadata import EntryPoint, entry_points, version
from decimal import Decimal
from pathlib import Path
from typing import Callable

from pydantic import AliasChoices, AliasPath, BaseModel, ValidationError

from packaging.specifiers import SpecifierSet
from packaging.utils import canonicalize_name
from packaging.version import InvalidVersion, Version
from sqlalchemy import String, inspect, literal, select
from sqlalchemy.engine import Connection, Engine

from . import approval_scope
from .common import Ctx
from .contracts import Contract, Money, Service, WriteContract, no_date_reason_problem, policy_class_problem
from .declarations import ExportFile, OwedSource, Poll, PostingType, Report
from .manifest import (EFFECTS, PUBLISHER, SERVICE_EFFECTS, BuildRecord, BuildRecordBad, Manifest, artifact_digest,
                       build_record, parse_use)
from .manifest import DISCOVERED_SERVICE
from .plugin_text import say

log = logging.getLogger(__name__)

# The plugin interface this engine offers: the manifest schema (with services, uses and the declarations), the
# loader's refusals, Contract's fields, the service declaration and registration, call_service and
# Ctx.register_check. The names it freezes are in tests/contracts/plugin/v6/; a change that breaks a plugin is a
# new version.
PLUGIN_CONTRACT = "plugin/6"
GROUP = "erpclaw.plugins"
MESSAGE_SLOTS = {"deliver_message", "send_message"}
# Core's slots and their cardinality; a plugin fills only these.
SLOTS = {"deliver_message": "one",
         # plugin/2: a mail connector that sends under core's data mark, and the company's sender
         "send_message": "one", "message_sender": "one",
         # connector slots of the integration kernel: one accounting and one
         # payroll system per set of books; masters and journals may come from several
         "post_journal": "one", "import_journal": "many", "sync_parties": "many", "sync_items": "many",
         "import_payroll": "one", "fetch_balances": "one",
         # the approver group for an approval amount, by amount and preparer
         "approval_rules": "one",
         # an invoice's pay link from a payment provider
         "payment_link": "one",
         # a country pack's seed for new books of the country it serves
         "seed_country_books": "many"}
SLOT_WORDS = {"deliver_message": "delivers messages", "send_message": "sends email",
              "message_sender": "gives the company's email sender", "post_journal": "posts journals to an external system",
              "import_journal": "imports journals", "sync_parties": "syncs customers and suppliers",
              "sync_items": "syncs items", "import_payroll": "imports payroll",
              "fetch_balances": "fetches balances from an external system",
              "approval_rules": "names the approver group for an approval amount",
              "payment_link": "gives an invoice's pay link",
              "seed_country_books": "seeds new books for its country"}


class PluginRefused(RuntimeError):
    """A plugin broke a loading rule; the engine does not start."""


class EmptySlot(LookupError):
    """No enabled plugin fills the slot in these books."""


class SlotFilledTwice(RuntimeError):
    """Two or more enabled apps fill a one-filler slot in these books, a state no switch-on path makes: none of them
    is called, and the caller fails instead of taking one of them."""

    def __init__(self, slot: str, fillers: list[str]):
        self.slot, self.fillers = slot, sorted(fillers)
        names = ", ".join(self.fillers[:-1]) + " and " + self.fillers[-1]
        super().__init__(f"Two apps are switched on for one job in these books: {names} each {SLOT_WORDS[slot]}. "
                         "Switch one off.")


class BooksRefused(RuntimeError):
    """The books' plugin installs do not match this engine."""


@dataclass
class Plugin:
    manifest: Manifest
    kind: str  # "core" | "business-module" | "connector" | "country-pack"
    contracts: list[Contract] = field(default_factory=list)
    metrics: list = field(default_factory=list)
    slots: dict[str, Callable] = field(default_factory=dict)
    artifact_digest: str | None = None  # set by the loader from the files on disk
    migrations: Path | None = None  # its branch's versions folder, set by the loader
    services: list[Service] = field(default_factory=list)  # registered for the manifest's `services`
    reports: list = field(default_factory=list)  # Report objects, named by the manifest's `reports`
    exports: list = field(default_factory=list)  # ExportFile objects, named by the manifest's `export_files`
    title: str = ""  # the owner's name for it, on the switch-on card and the plugin list
    adds: str = ""  # what switching it on adds, in the owner's words
    sends: str = ""  # what leaves these books through it, in the owner's words; empty when nothing does
    # apps it does not depend on whose tables its migrations use: theirs run first. It decides the order of the
    # migrations only, never what must be loaded or what can be switched on or off
    migrates_after: tuple[str, ...] = ()

    @property
    def name(self) -> str:
        return self.manifest.name

    @property
    def version(self) -> str:
        return self.manifest.version


class Registry:
    def __init__(self):
        self.plugins: dict[str, Plugin] = {}
        self.order: list[str] = []
        self.contracts: dict[str, Contract] = {}
        self.metrics: dict = {}
        self.slots: dict[str, dict[str, Callable]] = {}  # slot -> {plugin name: callback}
        self.contract_plugin: dict[str, str] = {}
        self.metric_plugin: dict[str, str] = {}
        self.report_plugin: dict[str, str] = {}
        self.export_plugin: dict[str, str] = {}
        self.services: dict[str, Service] = {}  # "<plugin>.<service>" -> its registration
        self.reports: dict = {}
        self.exports: dict = {}

    def fill(self, plugins: list[Plugin]) -> None:
        """Validate each plugin and the whole set, then register it in dependency order."""
        for p in plugins:
            _check_plugin(p)
        by_name = _check_set(plugins)
        self.__init__()
        for name in _dependency_order(by_name):
            p = by_name[name]
            self.plugins[name] = p
            self.order.append(name)
            for c in p.contracts:
                # Core registration covers reads/previews dispatched by the assistant
                # without changing its paths or any frozen Contract fields.
                for callback in ("run", "preview", "commit", "read_set", "find_by_operation_key"):
                    fn = getattr(c, callback)
                    if fn is not None:
                        setattr(c, callback, approval_scope._wrap_contract(fn, name, c.name, callback))
                if c.schema_hook is not None:
                    c.schema_hook = approval_scope._wrap_callback(c.schema_hook, name)
                c.tool_schema = approval_scope._wrap_callback(c.tool_schema, name)
                self.contracts[c.name] = c
                self.contract_plugin[c.name] = name
            for mt in p.metrics:
                mt.run = approval_scope._wrap_metric(mt.run, name)
                self.metrics[mt.name] = mt
                self.metric_plugin[mt.name] = name
            for rp in getattr(p, "reports", []):
                rp.build = approval_scope._wrap_callback(rp.build, name)
                self.reports[rp.name] = rp
                self.report_plugin[rp.name] = name
            for ex in getattr(p, "exports", []):
                ex.build = approval_scope._wrap_callback(ex.build, name)
                self.exports[ex.file] = ex
                self.export_plugin[ex.file] = name
            for slot, fn in p.slots.items():
                self.slots.setdefault(slot, {})[name] = fn
            for sv in p.services:
                self.services[f"{name}.{sv.name}"] = replace(sv, fn=approval_scope._wrap_callback(sv.fn, name))

    def slot_filler(self, slot: str, enabled: set[str]) -> tuple[str, Callable]:
        """The enabled filler of the slot. A one-filler slot with two enabled fillers raises SlotFilledTwice before
        either is called; a many slot answers its first filler."""
        fillers = [(n, fn) for n, fn in self.slots.get(slot, {}).items() if n in enabled]
        if not fillers:
            raise EmptySlot(f"No app {SLOT_WORDS.get(slot, 'fills the ' + slot + ' slot')} in these books.")
        if SLOTS.get(slot) == "one" and len(fillers) > 1:
            raise SlotFilledTwice(slot, [n for n, _ in fillers])
        owner, fn = fillers[0]
        return owner, approval_scope._running_as(owner)(fn)


REGISTRY = Registry()
# The object `load_plugins` fills, kept apart from the name REGISTRY: what changes an amount owed is the loaded
# plugins' declaration for the whole engine, also where a caller binds REGISTRY to a registry of its own.
_ENGINE_REGISTRY = REGISTRY
_loaded = False
# Outside apps this process let in from approved folders: whether unsigned code ran, each verified
# statement's maker, signature id and signing key, each revoked app skipped at load, and the approvals
# and mark of the books the first load read (a new approval takes effect at the next start).
UNSIGNED_WORDS = "This ERPClaw ran an app that is not signed, so it opens only demo books."
_unsigned_loaded = False
_makers: dict[str, str] = {}
_verified_signatures: dict[str, str] = {}
_verified_key_ids: dict[str, str] = {}
_revoked_apps: dict[tuple[str, str], str] = {}
# Approved apps this load left out because their folder failed its check, by (name, version): what failed.
_failed_apps: dict[tuple[str, str], str] = {}
# The same for an approval whose app name a bundled app holds, by (name, files digest): the bundled app's own record
# has other files, so it is not taken for that approval's.
_claimed_apps: dict[tuple[str, str], str] = {}
_process_approvals: tuple = ()
_process_marked = False


def unsigned_loaded() -> bool:
    """Whether this process has let unsigned outside code run."""
    return _unsigned_loaded


def signed_maker(name: str) -> str | None:
    """The maker a verified signing statement names for a loaded outside app, or None."""
    return _makers.get(name)


def verified_signature(name: str) -> str | None:
    """The signature id verified at load for a loaded outside app (empty for
    an unsigned one), or None when this process verified none for it."""
    return _verified_signatures.get(name)


def verified_key_id(name: str) -> str | None:
    """The signing key id verified at load for a loaded outside app, or None."""
    return _verified_key_ids.get(name)


def _remember_approvals(approvals: tuple, marked: bool) -> None:
    global _process_approvals, _process_marked
    _process_approvals, _process_marked = approvals, marked


def _usable_approval(p: Plugin, approvals, marked: bool):
    """The approval among `approvals` binding exactly this loaded app's files
    to the signature verified at its load, still usable, or None. An approval
    in other books stands only through that verified signature: its row alone
    proves nothing."""
    from . import admission

    return admission.find_usable_approval(
        approvals, distribution=p.manifest.distribution, name=p.name, version=p.version,
        manifest_digest=p.manifest.digest(), files_digest_value=p.artifact_digest, marked=marked,
        verified_signature_id=_verified_signatures.get(p.name),
        verified_key_id=_verified_key_ids.get(p.name))


def _process_approval_matches(p: Plugin) -> bool:
    """Whether the approvals this process read bind exactly this loaded app's files, still usable."""
    return _usable_approval(p, _process_approvals, _process_marked) is not None


def _refuse(plugin: str, rule: str, fix: str) -> PluginRefused:
    return PluginRefused(f"app {plugin}: {rule}. {fix}")


def _contract_version(value: str) -> int:
    """The N of a "plugin/N" contract version."""
    return int(value.partition("/")[2])


def _engine_version() -> Version:
    return Version(version("erpclaw-core"))


def _core_revisions() -> set[str]:
    from .migrate import core_revisions

    return set(core_revisions())


def _check_branch(p: Plugin) -> None:
    """A plugin with tables ships its own branch: one base labelled with its name,
    no depends_on, and its revisions together create exactly its owned tables,
    each once (each revision declares `creates`)."""
    from .migrate import branch_scripts

    name, owned = p.name, list(p.manifest.owned_tables)
    if p.migrations is None:
        if owned:
            raise _refuse(name, "owns tables but ships no migrations", "Add migrations/versions/ with its branch.")
        return
    outside = "An app's branch has its own base and no depends_on; the engine checks the core order."
    try:  # read alone: a revision naming one outside the branch does not resolve
        scripts = branch_scripts(p.migrations)
    except Exception as e:  # noqa: BLE001  (any unreadable branch is refused, never loaded)
        raise _refuse(name, f"its migrations reach outside its branch or cannot be read ({type(e).__name__}: {e})",
                      outside) from e
    ids = {sc.revision for sc in scripts}
    bases = [sc for sc in scripts if sc.down_revision is None]
    if len(bases) != 1 or set(bases[0].branch_labels) != {name}:
        raise _refuse(name, "its migrations need exactly one base, labelled with the app's name",
                      f"Give the first revision down_revision = None and branch_labels = ('{name}',).")
    created: list[str] = []
    for sc in scripts:
        downs = sc.down_revision if isinstance(sc.down_revision, tuple) else (sc.down_revision,)
        if sc.dependencies or any(d is not None and d not in ids for d in downs):
            raise _refuse(name, f"revision {sc.revision} reaches outside its branch", outside)
        creates = getattr(sc.module, "creates", None)
        if not isinstance(creates, tuple):
            raise _refuse(name, f"revision {sc.revision} does not declare the tables it creates",
                          "Set creates = (...) in the revision, () if none.")
        created += list(creates)
    twice = sorted({t for t in created if created.count(t) > 1})
    if twice:
        raise _refuse(name, f"table {twice[0]} is created by more than one of its revisions", "Create each once.")
    if set(created) != set(owned):
        missing, extra = sorted(set(owned) - set(created)), sorted(set(created) - set(owned))
        raise _refuse(name, f"owns table {missing[0]}, which none of its revisions creates" if missing else
                      f"a revision creates table {extra[0]}, which it does not own",
                      "Make its revisions create exactly its owned tables.")


def _check_plugin(p: Plugin) -> None:
    m, name = p.manifest, p.manifest.name
    if _engine_version() not in SpecifierSet(m.engine):
        raise _refuse(name, f"needs engine {m.engine}, this engine is {_engine_version()}", "Install a matching version.")
    if m.after_core_revision not in _core_revisions():
        raise _refuse(name, f"needs core revision {m.after_core_revision}, which this engine does not have",
                      "Install a matching engine.")
    if _contract_version(m.plugin_contract) > _contract_version(PLUGIN_CONTRACT):
        raise _refuse(name, f"needs plugin contract {m.plugin_contract}, this engine offers {PLUGIN_CONTRACT}",
                      "Install a newer engine.")
    declared = {c.name: c.effect for c in p.contracts}
    for c in p.contracts:
        if c.effect not in EFFECTS:
            raise _refuse(name, f"contract {c.name} has effect {c.effect!r}, not one of {', '.join(EFFECTS)}",
                          "Classify every operation.")
        if c.plugin != name:
            raise _refuse(name, f"contract {c.name} claims app {c.plugin}", "Fix the contract's 'plugin' field.")
        if c.effect in ("write", "destructive") and not (c.preview and c.commit and c.find_by_operation_key
                                                          and c.read_set):
            raise _refuse(name, f"{c.effect} contract {c.name} needs preview, commit, operation-key read-back and "
                                "a read set", "Add them.")
        if c.effect == "draft" and not (c.preview and c.commit):
            raise _refuse(name, f"draft contract {c.name} needs preview and commit", "Add them.")
        if c.effect == "read" and not c.run:
            raise _refuse(name, f"read contract {c.name} needs run", "Add it.")
        if isinstance(c, WriteContract) and c.effect == "read":
            raise _refuse(name, f"read contract {c.name} is built as a WriteContract", "Build it as a Contract.")
        if problem := no_date_reason_problem(c):
            raise _refuse(name, f"write {c.name} {problem}", "Declare one sentence per language on its contract.")
    if len(declared) != len(p.contracts) or declared != dict(m.contracts):
        raise _refuse(name, "its contracts differ from its manifest", "Make the manifest list exactly its contracts.")
    metric_names = [mt.name for mt in p.metrics]
    if len(set(metric_names)) != len(metric_names) or set(metric_names) != set(m.metrics) \
            or len(set(m.metrics)) != len(m.metrics):
        raise _refuse(name, "its metrics differ from its manifest", "Make the manifest list exactly its metrics.")
    report_names = [rp.name for rp in getattr(p, "reports", [])]
    if len(set(report_names)) != len(report_names) or set(report_names) != set(m.reports) \
            or len(set(m.reports)) != len(m.reports):
        raise _refuse(name, "its reports differ from its manifest", "Make the manifest list exactly its reports.")
    export_names = [ex.file for ex in getattr(p, "exports", [])]
    if len(set(export_names)) != len(export_names) or set(export_names) != set(m.export_files) \
            or len(set(m.export_files)) != len(m.export_files):
        raise _refuse(name, "its export files differ from its manifest",
                      "Make the manifest list exactly its export files.")
    _check_services(p)
    _check_due_work(p)
    _check_poll(p)
    if set(p.slots) != set(m.slots):
        raise _refuse(name, "its slot callbacks differ from its manifest", "Make the manifest list exactly its slots.")
    for slot, decl in m.slots.items():
        if slot not in SLOTS:
            raise _refuse(name, f"fills unknown slot {slot}", f"Core's slots are {', '.join(SLOTS)}.")
        if decl.cardinality != SLOTS[slot]:
            raise _refuse(name, f"declares slot {slot} as {decl.cardinality!r}, core defines it as {SLOTS[slot]!r}",
                          "Use core's cardinality.")
    _check_declarations(p)
    _check_approval_amounts(p)
    _check_policy_classes(p)
    _check_key_names(p)
    _check_key_header(p)
    _check_owed_sources(p)
    _check_cancel_check(p)
    _check_countries(p)
    _check_name_columns(p)


def _models_in(annotation) -> list[type[BaseModel]]:
    """The Pydantic models an annotation names, through list, dict, Optional, Annotated and unions."""
    if isinstance(annotation, type) and issubclass(annotation, BaseModel):
        return [annotation]
    if typing.get_origin(annotation) is None and not isinstance(annotation, types.UnionType):
        return []
    return [mdl for arg in typing.get_args(annotation) for mdl in _models_in(arg)]


def _open_model(model: type[BaseModel], seen: set | None = None) -> type[BaseModel] | None:
    """The first model, this one or one nested in its fields, that does not refuse unknown fields."""
    seen = set() if seen is None else seen
    if model in seen:
        return None
    seen.add(model)
    if model.model_config.get("extra") != "forbid":
        return model
    for f in model.model_fields.values():
        for inner in _models_in(f.annotation):
            found = _open_model(inner, seen)
            if found is not None:
                return found
    return None


def _check_services(p: Plugin) -> None:
    """Every declared service is registered once, with the declared effect, Pydantic input and output models that
    refuse unknown fields, and a function; nothing is registered that the manifest does not declare."""
    name = p.name
    declared = {d.name: d.effect for d in p.manifest.services}
    registered: dict[str, Service] = {}
    for sv in p.services:
        if not isinstance(sv, Service):
            raise _refuse(name, f"registers {sv!r} as a service, which is not a Service", "Register a Service.")
        if sv.name in registered:
            raise _refuse(name, f"registers service {sv.name} twice", "Register each service once.")
        registered[sv.name] = sv
        if sv.name not in declared:
            raise _refuse(name, f"registers service {sv.name}, which its manifest does not declare",
                          "Declare it in the manifest's services, or remove the registration.")
        if sv.effect not in SERVICE_EFFECTS or sv.effect != declared[sv.name]:
            raise _refuse(name, f"service {sv.name} is registered as {sv.effect!r}, its manifest declares "
                                f"{declared[sv.name]!r}", "Make the registration and the manifest agree.")
        if sv.read_when_disabled and sv.effect != "read":
            raise _refuse(name, f"write service {sv.name} sets read_when_disabled",
                          "Use read_when_disabled only on a read service.")
        for role, model in (("input", sv.input_model), ("output", sv.output_model)):
            if not (isinstance(model, type) and issubclass(model, BaseModel)):
                raise _refuse(name, f"service {sv.name} has no Pydantic {role} model", "Register its models.")
            open_model = _open_model(model)
            if open_model is not None:
                raise _refuse(name, f"service {sv.name}'s {role} model {open_model.__name__} accepts unknown fields",
                              "Base it on ServiceModel, or set extra='forbid'.")
        if not callable(sv.fn):
            raise _refuse(name, f"service {sv.name} has no function", "Register its function.")
    left_out = _stand_in_core_services(p)
    for svc in declared:
        if svc not in registered and svc not in left_out:
            raise _refuse(name, f"declares service {svc}, which it does not register",
                          "Register it in the app's services, or remove it from the manifest.")


def _stand_in_core_services(p: Plugin) -> set[str]:
    """The shipped core's services, for a stand-in core: one that keeps core's declarations with only some of its
    contracts may leave core's services out, as it leaves out the contracts. Empty for any other plugin and for the
    shipped core itself, which registers every service it declares."""
    if p.name != "core":
        return set()
    try:
        from .core_contracts import MANIFEST as _shipped
    except Exception:  # noqa: BLE001 (shipped manifest unavailable: every declared service must be registered)
        return set()
    if dict(p.manifest.contracts) == dict(_shipped.contracts):
        return set()
    return {d.name for d in _shipped.services}


def _check_declarations(p: Plugin) -> None:
    """Every declaration names the plugin's own contracts, services and voucher types: a set-up action is one of its
    write contracts, an open-work read and a document model one of its read services, a tool place and a right one
    of its contracts, a posting type one of its voucher types with an undo action that is one of its contracts, and
    a right one of the engine's permissions. A connector is never a default plugin, and only our own apps are default
    or send the books' email."""
    from .models import PERMISSIONS

    m, name = p.manifest, p.manifest.name
    if p.kind == "connector" and m.tier == "default":
        raise _refuse(name, 'declares tier "default", but it is a connector',
                      'A connector is never a default app; declare tier "optional".')
    if m.publisher != PUBLISHER and m.tier == "default":
        raise _refuse(name, f'declares tier "default", but only {PUBLISHER} apps may be default',
                      'Declare tier "optional".')
    if m.publisher != PUBLISHER and "send_message" in {*m.slots, *p.slots}:
        # The owner update records no mail sender, so an add card could not keep its promise for one.
        raise _refuse(name, f"sends email through the slot send_message, but only {PUBLISHER} apps may fill that slot",
                      "Remove send_message from its slots.")
    contracts: dict[str, str] = dict(m.contracts)
    reads = {d.name for d in m.services if d.effect == "read"}
    vouchers = set(m.voucher_types)
    relaxed_core = False
    if name == "core":
        # A stand-in core keeps the full declarations with only some contracts; read core's entries against its
        # shipped contracts as well, so only a truly foreign name refuses.
        try:
            from .core_contracts import MANIFEST as _shipped
        except Exception:  # noqa: BLE001 (shipped manifest unavailable: read only the loaded entries)
            _shipped = None  # type: ignore[assignment]
        if _shipped is None:
            relaxed_core = True
        else:
            for key, effect in _shipped.contracts.items():
                contracts.setdefault(key, effect)
            reads |= {d.name for d in _shipped.services if d.effect == "read"}
            vouchers |= set(_shipped.voucher_types)
    if m.setup_action is not None and contracts.get(m.setup_action) != "write" and not relaxed_core:
        raise _refuse(name, f"setup action {m.setup_action} is not one of its write contracts",
                      "Declare one of its write contracts, or none.")
    if m.open_work is not None and m.open_work not in reads and not relaxed_core:
        raise _refuse(name, f"open work {m.open_work} is not one of its read services",
                      "Declare one of its read services, or none.")
    for contract in m.tool_areas:
        if contract not in contracts and not relaxed_core:
            raise _refuse(name, f"places contract {contract}, which is not one of its contracts",
                          "Place only its own contracts.")
    for vtype, decl in m.posting_types.items():
        if vtype not in vouchers and not relaxed_core:
            raise _refuse(name, f"posting type {vtype} is not one of its voucher types",
                          "Declare only its own voucher types.")
        if decl.undo_action is not None and decl.undo_action not in contracts and not relaxed_core:
            raise _refuse(name, f"undo action {decl.undo_action} is not one of its contracts",
                          "Declare one of its contracts, or none.")
    for contract, right in m.rights.items():
        if contract not in contracts and not relaxed_core:
            raise _refuse(name, f"declares a right for {contract}, which is not one of its contracts",
                          "Declare rights only for its own contracts.")
        if right not in PERMISSIONS:
            raise _refuse(name, f"declares right {right} for {contract}, which is not a permission",
                          f"Declare one of {', '.join(PERMISSIONS)}.")
    for doc in m.documents:
        if doc.model not in reads and not relaxed_core:
            raise _refuse(name, f"document {doc.kind} reads {doc.model}, which is not one of its read services",
                          "Declare one of its read services.")


def _check_approval_amounts(p: Plugin) -> None:
    """Each contract listed in approval_amounts is one of the plugin's own write contracts, and declares an
    amount its card can require approval for."""
    m, name = p.manifest, p.manifest.name
    by_name = {c.name: c for c in p.contracts}
    for listed in m.approval_amounts:
        target = by_name.get(listed)
        if target is None or target.effect not in ("write", "destructive"):
            raise _refuse(name, f"approval_amounts lists {listed!r}, which is not one of its write contracts",
                          "List only its own write contracts.")
        if not target.amounts:
            raise _refuse(name, f"approval_amounts lists {listed!r}, which declares no amount",
                          "List only contracts that declare an amount.")


def _check_countries(p: Plugin) -> None:
    """Countries belong to a country pack: only a country-pack declares the countries it serves."""
    if p.manifest.countries and p.kind != "country-pack":
        raise _refuse(p.name, "declares countries but is not a country-pack",
                      "Declare countries on a country-pack only.")


def _check_policy_classes(p: Plugin) -> None:
    """Each write's policy class, when it declares one, is one of the five the posting limit knows."""
    name = p.manifest.name
    for c in p.contracts:
        if problem := policy_class_problem(c):
            raise _refuse(name, f"write {c.name} {problem}", "Declare one of the five classes on its contract.")


def _check_key_names(p: Plugin) -> None:
    """A plugin that declares key names is a connector and names the hosts it connects to, or takes a host the
    person names on its card."""
    m, name = p.manifest, p.manifest.name
    if not m.key_names:
        return
    if p.kind != "connector":
        raise _refuse(name, "declares key names but is not a connector", "Declare key names on a connector only.")
    if not m.capabilities.network and not m.person_host:
        raise _refuse(name, "declares key names but names no network host",
                      "Name the hosts it connects to in capabilities.network.")


# One plain header name (the token of RFC 9110), and the names the request itself sets, which a key never replaces.
_HEADER_NAME = re.compile(r"[!#$%&'*+.^_`|~0-9A-Za-z-]+")
_REQUEST_HEADERS = frozenset({"host", "content-length", "content-type", "cookie", "transfer-encoding"})


def _check_key_header(p: Plugin) -> None:
    """The key header is one plain header name that the request does not set itself; a person host is a
    connector's."""
    m, name = p.manifest, p.manifest.name
    header = m.key_header
    if not _HEADER_NAME.fullmatch(header) or header.lower() in _REQUEST_HEADERS:
        raise _refuse(name, f"declares key header {header!r}, which is not one plain header name it may set",
                      "Name one header such as Authorization or X-Api-Key.")
    if m.person_host and p.kind != "connector":
        raise _refuse(name, "allows a person host but is not a connector", "Allow a person host on a connector only.")


REVERSAL = ":reversal"


def _own_voucher_types(p: Plugin) -> set[str] | None:
    """The plugin's voucher types; for a stand-in core, also the shipped core's. None when a stand-in core cannot
    read the shipped manifest (its entries are then not checked against its types)."""
    vouchers = set(p.manifest.voucher_types)
    if p.name == "core":
        try:
            from .core_contracts import MANIFEST as _shipped
        except Exception:  # noqa: BLE001 (shipped manifest unavailable: read only the loaded entries)
            return None
        vouchers |= set(_shipped.voucher_types)
    return vouchers


def _check_owed_sources(p: Plugin) -> None:
    """Each owed source is one of the plugin's voucher types, or one of them with ":reversal", declared once for
    its side; only a payable type that is not a reversal opens an item."""
    name = p.name
    vouchers = _own_voucher_types(p)
    seen: set[tuple[str, str]] = set()
    for decl in p.manifest.owed_sources:
        vtype = decl.voucher_type
        base = vtype[:-len(REVERSAL)] if vtype.endswith(REVERSAL) else vtype
        if vouchers is not None and base not in vouchers:
            raise _refuse(name, f"owed source {vtype} is not one of its voucher types",
                          'Declare one of its voucher types, or one of them with ":reversal".')
        if decl.item and (decl.side != "payable" or vtype.endswith(REVERSAL)):
            raise _refuse(name, f"owed source {vtype} ({decl.side}) opens an item",
                          "Only a payable type that is not a reversal opens an item.")
        if (vtype, decl.side) in seen:
            raise _refuse(name, f"declares owed source {vtype} ({decl.side}) twice", "Declare each once.")
        seen.add((vtype, decl.side))


def _check_name_columns(p: Plugin) -> None:
    """Each name column is a text column of one of the plugin's own tables that hold a company_id, declared once."""
    from .db import metadata

    name, seen = p.name, set()
    for entry in p.manifest.name_columns:
        table, column = entry.split(".")
        found = metadata.tables.get(table) if table in p.manifest.owned_tables else None
        if (found is None or "company_id" not in found.c or column not in found.c
                or not isinstance(found.c[column].type, String)):
            raise _refuse(name, f"name column {entry} is not a text column of its own company tables",
                          "Declare a text column of an owned table that has a company_id.")
        if entry in seen:
            raise _refuse(name, f"declares name column {entry} twice", "Declare each once.")
        seen.add(entry)


CANCEL_CHECK_INPUT = {"kind": "supplier_bill", "document_id": "0" * 36, "number": "BILL-2026-00001"}


def _check_cancel_check(p: Plugin) -> None:
    """A cancel check is one of the plugin's own read services, whose input takes the document's kind, id and
    number and whose output answers `allow`, a yes or no, and `text`."""
    m, name = p.manifest, p.manifest.name
    if m.cancel_check is None:
        return
    reads = {sv.name: sv for sv in p.services if sv.effect == "read"}
    sv = reads.get(m.cancel_check)
    if sv is None or m.cancel_check not in {d.name for d in m.services if d.effect == "read"}:
        raise _refuse(name, f"cancel check {m.cancel_check} is not one of its read services",
                      "Declare one of its read services, or none.")
    try:
        with approval_scope._running_as(name):
            sv.input_model.model_validate(CANCEL_CHECK_INPUT)
    except ValidationError:
        raise _refuse(name, f"cancel check {m.cancel_check} does not take a document's kind, id and number",
                      "Take kind, document_id and number in its input.") from None
    fields = sv.output_model.model_fields
    allow, text = fields.get("allow"), fields.get("text")
    if allow is None or allow.annotation is not bool or text is None or text.annotation is not str:
        raise _refuse(name, f"cancel check {m.cancel_check} answers no allow and text",
                      "Answer allow, a yes or no, and text, in its output.")


def _takes_date_alone(model: type[BaseModel]) -> bool:
    """Whether the model takes a date alone: exactly the field `date`, a date or an optional date."""
    fields = model.model_fields
    if set(fields) != {"date"}:
        return False
    annotation = fields["date"].annotation
    if annotation is date:
        return True
    args = typing.get_args(annotation)
    return len(args) == 2 and date in args and type(None) in args


def _has_count_summary(model: type[BaseModel]) -> bool:
    """Whether the model answers a count and a summary: `count`, an integer, and `summary`, text."""
    fields = model.model_fields
    count, summary = fields.get("count"), fields.get("summary")
    return (count is not None and count.annotation is int
            and summary is not None and summary.annotation is str)


def _check_due_work(p: Plugin) -> None:
    """Every due-work kind names one of the plugin's own read services, once, whose input takes a date alone and
    whose output answers a count and a summary; every batch names one of its own write contracts, gated by one of
    its own read contracts."""
    name = p.name
    reads = {sv.name: sv for sv in p.services if sv.effect == "read"}
    seen: set[str] = set()
    for decl in p.manifest.due_work:
        if decl.service in seen:
            raise _refuse(name, f"declares due work for service {decl.service} twice", "Declare each service once.")
        seen.add(decl.service)
        sv = reads.get(decl.service)
        if sv is None:
            raise _refuse(name, f"declares due work for service {decl.service}, which is not one of its read "
                                "services", "Declare one of its read services.")
        if not _takes_date_alone(sv.input_model):
            raise _refuse(name, f"due-work service {decl.service} does not take a date alone",
                          "Take a date alone in its input.")
        if not _has_count_summary(sv.output_model):
            raise _refuse(name, f"due-work service {decl.service} answers no count and summary",
                          "Answer count, an integer, and summary, text, in its output.")
        for batch in decl.batches:
            if p.manifest.contracts.get(batch.action) != "write":
                raise _refuse(name, f"due-work batch action {batch.action} is not one of its write contracts",
                              "Declare one of its write contracts.")
            if p.manifest.contracts.get(batch.gate) != "read":
                raise _refuse(name, f"due-work gate {batch.gate} is not one of its read contracts",
                              "Declare one of its read contracts.")


def _check_poll(p: Plugin) -> None:
    """A poll and state tables belong to a connector that names a network host; the poll names one of its own read
    contracts whose input takes an empty call, and a poll needs a state table from its own owned tables."""
    m, name = p.manifest, p.manifest.name
    if m.poll is None and not m.state_tables:
        return
    if p.kind != "connector":
        raise _refuse(name, "declares a poll or state tables, but it is not a connector",
                      "Only a connector declares a poll or state tables.")
    if not m.capabilities.network and not m.person_host:
        raise _refuse(name, "declares a poll or state tables, but it names no network host",
                      "Name each host it reaches in its capabilities.")
    owned = set(m.owned_tables)
    for table in m.state_tables:
        if table not in owned:
            raise _refuse(name, f"state table {table} is not one of its owned tables",
                          "Declare tables it owns.")
    if m.poll is None:
        return
    if not m.state_tables:
        raise _refuse(name, "declares a poll with no state table", "Declare at least one state table.")
    if m.contracts.get(m.poll.read) != "read":
        raise _refuse(name, f"poll read {m.poll.read} is not one of its read contracts",
                      "Declare one of its read contracts.")
    contract = next((c for c in p.contracts if c.name == m.poll.read), None)
    if contract is None:
        raise _refuse(name, f"poll read {m.poll.read} is not one of its read contracts",
                      "Declare one of its read contracts.")
    try:
        with approval_scope._running_as(name):
            contract.input_model.model_validate({})
    except ValidationError:
        raise _refuse(name, f"poll read {m.poll.read} takes more than an empty call",
                      "Give its input no required field.") from None


def _check_set(plugins: list[Plugin]) -> dict[str, Plugin]:
    by_name: dict[str, Plugin] = {}
    for p in plugins:
        if p.name in by_name:
            raise _refuse(p.name, "is loaded twice", "Remove the duplicate entry point.")
        by_name[p.name] = p
    # An outside app may not wear another loaded app's name or title: with
    # case and spacing set aside, either of its words matching either of
    # another app's refuses, so a person is never shown one app for another.
    def _squashed(text: str) -> str:
        return "".join(text.split()).casefold()

    for p in plugins:
        if p.manifest.publisher == PUBLISHER:
            continue
        mine = {_squashed(p.name), _squashed(p.title)} - {""}
        for other in plugins:
            if other is p:
                continue
            if mine & {_squashed(other.name), _squashed(other.title)} - {""}:
                raise _refuse(p.name, f"its name or title matches {other.name}'s name or title",
                              "Give the app its own name and title.")
    _check_unique(plugins, lambda p: [c.name for c in p.contracts], "contract")
    _check_unique(plugins, lambda p: [mt.name for mt in p.metrics], "metric")
    _check_unique(plugins, lambda p: [rp.name for rp in getattr(p, "reports", [])], "report")
    _check_unique(plugins, lambda p: [ex.file for ex in getattr(p, "exports", [])], "export file")
    _check_unique(plugins, lambda p: p.manifest.voucher_types, "voucher type")
    _check_unique(plugins, lambda p: p.manifest.attachment_types, "attachment type")
    _check_unique(plugins, lambda p: [f"{d.voucher_type} ({d.side})" for d in p.manifest.owed_sources],
                  "owed source")
    _check_unique(plugins, lambda p: p.manifest.owned_tables, "table")
    _check_unique(plugins, lambda p: list(p.manifest.series), "series")
    _check_unique(plugins, lambda p: [a.key for a in p.manifest.areas], "area")
    _check_unique(plugins, lambda p: p.manifest.planned_areas, "planned area")
    _check_unique(plugins, lambda p: [r.name for r in p.manifest.account_roles], "account role")
    _check_unique(plugins, lambda p: [d.kind for d in p.manifest.documents], "document kind")
    _check_unique(plugins, lambda p: [d.series for d in p.manifest.documents], "document series")
    served: dict[str, str] = {}
    for p in plugins:
        for code in p.manifest.countries:
            if code in served and served[code] != p.name:
                raise _refuse(p.name, f"Country {code} is already served by {served[code]}; "
                                      f"{p.name} declares it too", "Install only one pack per country.")
            served[code] = p.name
    declared_series = {s for p in plugins for s in p.manifest.series}
    from .catalogue import _planned

    planned_ids = {entry["id"] for entry in _planned()}
    for p in plugins:
        m = p.manifest
        for area in m.planned_areas:
            if area not in planned_ids:
                raise _refuse(p.name, f"planned area {area} is unknown", "Declare an area from the catalogue.")
        for dep, spec in m.depends.items():
            if dep not in by_name:
                raise _refuse(p.name, f"depends on {dep}, which is not loaded", f"Install {dep}.")
            if Version(by_name[dep].version) not in SpecifierSet(spec):
                raise _refuse(p.name, f"needs {dep} {spec}, loaded is {by_name[dep].version}", f"Install a matching {dep}.")
        for other in m.conflicts:
            if other in by_name:
                raise _refuse(p.name, f"conflicts with {other}, which is loaded", f"Remove one of {p.name} and {other}.")
        for use, optional in map(parse_use, m.uses):
            dep, _, svc = use.partition(".")
            if dep == "*":  # the discovered use: whichever loaded plugin declares it, so no dependency to check
                continue
            if optional:  # checked only when its plugin is loaded; never a dependency
                if dep in m.depends:
                    raise _refuse(p.name, f"{dep} is both a dependency and an optional use",
                                  f"List {dep} in one of them.")
                if dep in by_name and svc not in {d.name for d in by_name[dep].manifest.services}:
                    raise _refuse(p.name, f"optionally uses {use}, which {dep} does not declare",
                                  f"Use a service {dep} declares.")
                continue
            if dep not in m.depends:
                raise _refuse(p.name, f"uses {use} but does not depend on {dep}", f"Add {dep} to its depends.")
            if svc not in {d.name for d in by_name[dep].manifest.services}:
                raise _refuse(p.name, f"uses {use}, which {dep} does not declare", f"Use a service {dep} declares.")
        reachable = {d for d in m.depends}
        callable_contracts = {c.name for d in reachable for c in by_name[d].contracts}
        for call in m.calls:
            if call not in callable_contracts:
                raise _refuse(p.name, f"calls {call}, which no declared dependency provides", "Declare the dependency.")
        emitted = {e for d in reachable for e in by_name[d].manifest.events.emits}
        for event in m.events.consumes:
            if event not in emitted:
                raise _refuse(p.name, f"consumes event {event}, which no declared dependency emits",
                              "Declare the dependency.")
        for doc in m.documents:
            if doc.series not in declared_series:
                raise _refuse(p.name, f"document {doc.kind} is on series {doc.series}, which no loaded app declares",
                              "Declare the series in a loaded app.")
    for p in plugins:
        after = p.migrates_after
        if not isinstance(after, (tuple, list)) or not all(isinstance(n, str) for n in after):
            raise _refuse(p.name, "migrates_after is not a list of app names", 'Write it as ("sales",).')
    _check_tables(by_name)
    for p in plugins:  # after the table marks: each plugin's branch creates exactly its owned tables
        _check_branch(p)
    _dependency_order(by_name)  # raises on a cycle
    _migration_order(by_name, sorted(by_name))  # raises on a circle through migrates_after
    return by_name


def _check_unique(plugins: list[Plugin], items: Callable[[Plugin], list[str]], what: str) -> None:
    seen: dict[str, str] = {}
    for p in plugins:
        for x in items(p):
            if x in seen:
                raise _refuse(p.name, f"{what} {x} is already declared by {seen[x]}", f"Each {what} has one owner.")
            seen[x] = p.name


def _check_tables(by_name: dict[str, Plugin]) -> None:
    """Every table carries its owner; each plugin's marked tables equal its declaration."""
    from .db import metadata
    from .models import CORE_TABLES

    marked: dict[str, set[str]] = {}
    for t in metadata.tables.values():
        owner = t.info.get("owner")
        if owner is None:
            raise PluginRefused(f"table {t.name} has no owner mark: every table declares core or its app")
        if (owner == "core") != (t.name in CORE_TABLES):
            raise PluginRefused(f"table {t.name} is marked {owner!r}, but it is not one of core's tables"
                                if owner == "core" else f"core table {t.name} is marked for app {owner}")
        if owner != "core" and owner not in by_name:
            raise PluginRefused(f"table {t.name} belongs to app {owner}, which is not loaded")
        marked.setdefault(owner, set()).add(t.name)
    for name, p in by_name.items():
        if name == "core":
            continue
        claimed = set(p.manifest.owned_tables)
        core_claimed = claimed & CORE_TABLES
        if core_claimed:
            raise _refuse(name, f"claims core table {sorted(core_claimed)[0]}", "Core tables belong to core.")
        if claimed != marked.get(name, set()):
            raise _refuse(name, f"declares tables {sorted(claimed)} but defines {sorted(marked.get(name, set()))}",
                          "Make owned_tables list exactly the tables it defines.")


def _dependency_order(by_name: dict[str, Plugin]) -> list[str]:
    order: list[str] = []
    state: dict[str, str] = {}

    def visit(name: str, path: list[str]) -> None:
        if state.get(name) == "done":
            return
        if state.get(name) == "visiting":
            cycle = path[path.index(name):] + [name]
            raise _refuse(name, f"is in a dependency cycle: {' -> '.join(cycle)}", "Break the cycle.")
        state[name] = "visiting"
        for dep in sorted(by_name[name].manifest.depends):
            visit(dep, path + [name])
        state[name] = "done"
        order.append(name)

    for name in sorted(by_name):
        visit(name, [])
    if "core" in order:
        order.remove("core")
        order.insert(0, "core")
    return order


def _migration_order(by_name: dict[str, Plugin], names: list[str]) -> list[str]:
    """`names` in the order their migrations run: each after every app it depends on or names in migrates_after,
    and otherwise in the order given. A named app that is not loaded holds nothing back; an app between two of
    `names` still does, though it is not among them."""
    wanted, order = set(names), []
    state: dict[str, str] = {}

    def visit(name: str, path: list[str]) -> None:
        if state.get(name) == "done":
            return
        if state.get(name) == "visiting":
            circle = path[path.index(name):] + [name]
            raise _refuse(name, f"cannot be put in order, as their migrations wait for each other: "
                                f"{' -> '.join(circle)}", "Take one of these names out of migrates_after.")
        state[name] = "visiting"
        app = by_name[name]
        for first in sorted({*app.manifest.depends, *app.migrates_after}):
            if first in by_name:
                visit(first, path + [name])
        state[name] = "done"
        if name in wanted:
            order.append(name)

    for name in names:
        visit(name, [])
    return order


def migration_order(names) -> list[str]:
    """The loaded apps among `names`, in the order their migrations run."""
    return _migration_order(REGISTRY.plugins, [n for n in REGISTRY.order if n in names])


def _build_record() -> BuildRecord:
    """The build record that decides which apps may load, read once; a bad one refuses every load."""
    try:
        return build_record()
    except BuildRecordBad as e:
        raise PluginRefused(f"{e}, so no app loads. Build or install the engine again.") from e


def _load_entry_point(ep) -> Plugin:
    dist = canonicalize_name(ep.dist.name) if ep.dist is not None else None
    record = _build_record()
    if dist not in record.bundled:  # before any of the app's code is imported
        if record.store_build:
            raise PluginRefused(f"entry point {ep.name} comes from {dist or 'an unknown distribution'}; the Store "
                                f"build runs only its bundled apps, so the app {ep.name} does not load")
        raise PluginRefused(f"entry point {ep.name} comes from {dist or 'an unknown distribution'}, which this build "
                            "did not bundle; apps outside the bundle do not run in this build")
    try:
        obj = ep.load()
    except Exception as e:  # a plugin that cannot even import is refused, never skipped
        raise PluginRefused(f"entry point {ep.name} ({dist}) failed to load: {type(e).__name__}: {e}") from e
    if not isinstance(obj, Plugin) or not isinstance(getattr(obj, "manifest", None), Manifest):
        raise PluginRefused(f"entry point {ep.name} ({dist}) is not a Plugin object with a manifest")
    if obj.name == "core":
        raise _refuse(obj.name, "uses the reserved name core", "Rename the app.")
    if obj.manifest.publisher != PUBLISHER:
        raise _refuse(obj.name, f"publisher {obj.manifest.publisher!r} is not {PUBLISHER!r}",
                      "Only first-party apps run: fix the manifest's publisher.")
    if canonicalize_name(obj.manifest.distribution) != dist:
        raise _refuse(obj.name, f"manifest names distribution {obj.manifest.distribution}, but it comes from {dist}",
                      "Fix the manifest's distribution.")
    top = ep.module.split(".")[0]
    package = Path(importlib.import_module(top).__file__).parent
    obj.artifact_digest = artifact_digest(package)
    versions = package / "migrations" / "versions"
    obj.migrations = versions if versions.is_dir() else None
    return obj


def _load_approved_folder(folder: Path, approval, verified) -> Plugin:
    """Load one verified approved folder: the folder joins the import path only
    now, after its check, and the loaded app must still name the approved
    distribution, version and manifest digest. Its whole-folder files digest
    is its artifact digest, compared at books open as every app's is."""
    global _unsigned_loaded

    top = verified.target.partition(":")[0].split(".")[0]
    folder_text = str(folder.resolve())
    if folder_text not in sys.path:
        sys.path.insert(0, folder_text)
    ep = EntryPoint(name=verified.name, value=verified.target, group=GROUP)
    # An unsigned folder's code runs from the import below, whatever happens
    # after it: the process flag is set before the import is attempted, so a
    # failed import or a manifest refused afterwards still taints the process.
    if not verified.signature_id:
        _unsigned_loaded = True
    _verified_signatures[verified.name] = verified.signature_id
    _verified_key_ids[verified.name] = verified.key_id
    never_write_bytecode()
    try:
        obj = ep.load()
    except Exception as e:  # noqa: BLE001 (an approved app that cannot import is refused, never skipped)
        raise PluginRefused(f"entry point {verified.name} ({verified.distribution}) failed to load: "
                            f"{type(e).__name__}: {e}") from e
    if not isinstance(obj, Plugin) or not isinstance(getattr(obj, "manifest", None), Manifest):
        raise PluginRefused(f"entry point {verified.name} ({verified.distribution}) is not a Plugin object with a manifest")
    if obj.name == "core":
        raise _refuse(obj.name, "uses the reserved name core", "Rename the app.")
    if obj.name != approval.name or canonicalize_name(obj.manifest.distribution) != verified.distribution:
        raise _refuse(obj.name, f"manifest names app {obj.name} from distribution "
                                f"{obj.manifest.distribution}, but its approval binds {verified.distribution}",
                      "Fix the manifest's distribution.")
    if Version(obj.version) != Version(verified.version):
        raise _refuse(obj.name, f"manifest is version {obj.version}, its approval binds {verified.version}",
                      "Install the approved version.")
    if obj.manifest.digest() != approval.manifest_digest:
        raise _refuse(obj.name, "its manifest does not match the digest its approval binds",
                      "Install the approved files.")
    if obj.manifest.publisher == PUBLISHER:
        raise _refuse(obj.name, f"publisher {obj.manifest.publisher!r} is ours",
                      "Only our bundled apps carry our publisher.")
    obj.artifact_digest = verified.files_digest
    package = folder / top
    versions = package / "migrations" / "versions"
    obj.migrations = versions if versions.is_dir() else None
    if verified.statement is not None:
        _makers[obj.name] = verified.statement.maker
    return obj


def _normal_version(version: str) -> str:
    """The version in its one spelling, as an approval and its folder name it."""
    try:
        return str(Version(version))
    except InvalidVersion:
        return version


def never_write_bytecode() -> None:
    """For the rest of this process's life, write no bytecode cache. A cache file written into an approved
    or staged app folder would change the files digest its signature and approval bind, and a migration
    or a late import reads those folders long after the load."""
    sys.dont_write_bytecode = True


def _approved_plugins(record: BuildRecord, bundled_names: frozenset[str]) -> list[Plugin]:
    """The outside apps this process's books approve, each checked as data
    before its folder joins the import path. A folder with no row in these
    books is ignored; a revoked app or a folder that fails its check is left
    out, and books that record it refuse at open. An app that fails a check
    made after its import refuses the load, naming the app."""
    from . import admission

    _failed_apps.clear()
    _claimed_apps.clear()
    root = admission.approved_root()
    if root is None:
        return []
    never_write_bytecode()
    approvals, marked = admission.process_books_approvals()
    _remember_approvals(approvals, marked)
    return [_load_approved_folder(folder, approval, verified) for folder, approval, verified
            in _verified_approved_folders(record, bundled_names, root, approvals, marked)]


def _newer(version: str, than: Version) -> bool:
    """Whether a version that was left out is newer than `than`; one that cannot be read counts as newer."""
    try:
        return Version(version) > than
    except InvalidVersion:
        return True


def _verified_approved_folders(record: BuildRecord, bundled_names: frozenset[str], root: Path,
                               approvals: tuple, marked: bool, *, strict: bool = False) -> list[tuple]:
    """Each approved folder a load of these approvals imports, as (folder, approval, what its check
    proved). Data only: nothing is imported here. A folder that fails its check is left out and what
    failed is kept; with `strict` it refuses instead. When one of them is not signed, the other
    databases of the books' server are looked at first, and books there that are not demo books refuse."""
    from . import admission

    if not root.is_dir():
        return []
    found: list[tuple] = []
    for dist_dir in sorted((p for p in root.iterdir() if p.is_dir()), key=lambda p: p.name):
        # Every approved version is checked as data; only the newest that passes is
        # imported, since two versions of one package cannot both be in a process.
        passed: list[tuple] = []
        left_out: list[str] = []
        for version_dir in sorted((p for p in dist_dir.iterdir() if p.is_dir()), key=lambda p: p.name):
            candidates = [a for a in approvals
                          if canonicalize_name(a.distribution) == canonicalize_name(dist_dir.name)
                          and a.version == version_dir.name]
            if not candidates:
                continue
            if record.store_build:
                raise PluginRefused(f"app {candidates[0].name}: the Store build runs only its bundled "
                                    f"apps, so the app {candidates[0].name} does not load")
            # Several approvals may stand for one folder version (changed files
            # under one version): only the one binding these exact files passes.
            chosen = None
            refusal = None
            revoked = False
            for approval in candidates:
                try:
                    verified = admission.verify_approved(version_dir, approval, marked=marked,
                                                         bundled_names=bundled_names)
                except admission.RevokedApp as exc:
                    _revoked_apps[(approval.name, _normal_version(approval.version))] = str(exc)
                    revoked = True
                except admission.AdmissionRefused as exc:
                    refusal = exc
                else:
                    chosen = (approval, verified)
                    break
            if chosen is None:
                if not revoked:
                    if strict:
                        raise PluginRefused(str(refusal)) from refusal
                    log.warning("%s It was not loaded.", refusal)
                    for approval in candidates:
                        if canonicalize_name(approval.name) in bundled_names:
                            _claimed_apps[(approval.name, approval.files_digest)] = str(refusal)
                        else:
                            _failed_apps[(approval.name, _normal_version(approval.version))] = str(refusal)
                left_out.append(version_dir.name)
                continue
            passed.append((Version(chosen[1].version), version_dir, *chosen))
        if not passed:
            continue
        pick = max(passed, key=lambda item: item[0])
        if any(_newer(version, pick[0]) for version in left_out):
            # An older version stands in for a newer one only when these books record that very version.
            recorded = admission.process_books_versions()
            pick = next((item for item in passed
                         if _normal_version(recorded.get(item[2].name, "")) == str(item[0])), None)
        if pick is not None:
            _, version_dir, approval, verified = pick
            found.append((version_dir, approval, verified))
    if any(not approval.signature_id for _folder, approval, _verified in found):
        from . import demo_books

        try:
            demo_books.refuse_beside_real_books(admission.books_servers())
        except demo_books.NeighbourRefused as exc:
            raise PluginRefused(str(exc)) from None
    return found


def load_plugins() -> Registry:
    global _loaded
    if _loaded:
        return REGISTRY
    from . import core_contracts  # core's own contracts and metrics, from code

    found = [core_contracts.PLUGIN]
    record = _build_record()  # read before any app loads, so a bad record refuses even with no entry point
    eps = sorted(entry_points(group=GROUP), key=lambda e: e.name)
    for ep in eps:
        found.append(_load_entry_point(ep))
    bundled_names = frozenset({"core", *(canonicalize_name(p.name) for p in found),
                               *(canonicalize_name(ep.name) for ep in eps)})
    found += _approved_plugins(record, bundled_names)
    REGISTRY.fill(found)
    _loaded = True
    return REGISTRY


def load_only(found: list[Plugin]) -> Registry:
    """Fill the registry with the core's plugin and exactly `found`, for a process that tests one plugin.

    The engine's own starts never call it.
    """
    global _loaded
    if _loaded:
        raise PluginRefused("the registry is already loaded")
    from . import core_contracts  # core's own contracts and metrics, from code

    REGISTRY.fill([core_contracts.PLUGIN, *found])
    _loaded = True
    return REGISTRY


def manifest_of(name: str) -> Manifest | None:
    """The loaded app's manifest, or None."""
    plugin = REGISTRY.plugins.get(name)
    return plugin.manifest.model_copy(deep=True) if plugin is not None else None


def loaded_order() -> tuple[str, ...]:
    """Loaded app names in registry order."""
    return tuple(REGISTRY.order)


def services_of(name: str) -> tuple[str, ...]:
    """Qualified service names in the loaded app's declaration order."""
    plugin = REGISTRY.plugins.get(name)
    return tuple(f"{name}.{s.name}" for s in plugin.manifest.services) if plugin is not None else ()


def reports_of(name: str) -> tuple[Report, ...]:
    """The loaded app's report objects in registry order."""
    plugin = REGISTRY.plugins.get(name)
    return tuple(replace(report) for report in plugin.reports) if plugin is not None else ()


def exports_of(name: str) -> tuple[ExportFile, ...]:
    """The loaded app's export file objects in registry order."""
    plugin = REGISTRY.plugins.get(name)
    return tuple(replace(export) for export in plugin.exports) if plugin is not None else ()


def documents_of(name: str) -> tuple[str, ...]:
    """Document kinds in the loaded app's declaration order."""
    plugin = REGISTRY.plugins.get(name)
    return tuple(document.kind for document in plugin.manifest.documents) if plugin is not None else ()


def owner_of_contract(contract: str) -> str | None:
    """The loaded app that declares this contract, or None."""
    return REGISTRY.contract_plugin.get(contract)


def owner_of_voucher_type(voucher_type: str) -> tuple[str | None, PostingType | None]:
    """The loaded app that declares this voucher type and its posting declaration, if any."""
    for name, plugin in REGISTRY.plugins.items():
        if voucher_type in plugin.manifest.voucher_types:
            posting = plugin.manifest.posting_types.get(voucher_type)
            return name, posting.model_copy(deep=True) if posting is not None else None
    return None, None


def title_of(name: str) -> str | None:
    """The loaded app's title, or None if it is not loaded."""
    plugin = REGISTRY.plugins.get(name)
    return plugin.title if plugin is not None else None


# --- per set of books -------------------------------------------------------


def _install_rows(conn: Connection) -> dict[str, dict]:
    if not inspect(conn).has_table("plugin_install"):
        return {}
    return {r["name"]: dict(r) for r in conn.execute(select(*_install_columns())).mappings()}


def _install_columns() -> list:
    """The install record's columns that every core revision's books hold: the reads that may run before the books
    update (the books check at open, the update's own check) name these and leave out the person's host."""
    from . import models as m

    return [m.plugin_install.c[name] for name in ("name", "version", "kind", "installed_at", "manifest_digest",
                                                  "artifact_digest", "after_core_revision", "status")]


def _recorded_and_enabled(conn: Connection) -> tuple[set[str], set[str]]:
    rows = _install_rows(conn)
    enabled = {"core"} | {name for name, row in rows.items()
                          if row["status"] == "installed" and name in REGISTRY.plugins}
    return set(rows), enabled


def enabled_plugins(conn: Connection) -> set[str]:
    """Core plus every plugin installed and enabled in these books and loaded here."""
    return _recorded_and_enabled(conn)[1]


def is_enabled(conn: Connection, name: str) -> bool:
    """Whether a loaded app is switched on in these books."""
    return name in REGISTRY.plugins and name in enabled_plugins(conn)


def pack_for_country(country: str | None) -> str | None:
    """The loaded pack serving `country`: the code upper-cased, then the one pack whose declared countries
    hold it. None when no country is given or no loaded pack serves it. The loader refuses two packs for
    one country, so at most one pack answers."""
    if not country or not country.strip():
        return None
    code = country.strip().upper()
    for name, p in REGISTRY.plugins.items():
        if code in p.manifest.countries:
            return name
    return None


def seed_country_pack(ctx: Ctx, pack: str) -> None:
    """Run `pack`'s seed slot filler once, on the caller's transaction: the pack's own seed of new books.
    Like a write service, the seed runs only inside an approved commit; outside one it refuses and the
    filler never runs."""
    from .common import Refusal

    fn = REGISTRY.slots.get("seed_country_books", {}).get(pack)
    if fn is None:
        raise RuntimeError(f"app {pack} declares no seed for new books")
    if approval_scope.committing(ctx) is None:
        log.warning("Seed of %s refused (service_outside_commit): outside approved commit", pack)
        raise Refusal(say("plugin_boundary_failed"), "service_outside_commit")
    with approval_scope._running_as(pack):
        fn(ctx)


def attachment_types() -> set[str]:
    """Every document type the loaded plugins declare may carry files."""
    return {t for p in REGISTRY.plugins.values() for t in p.manifest.attachment_types}


def enabled_upload_types(conn: Connection) -> set[str]:
    """The held-upload types the plugins enabled in these books declare they read, beyond PDF, PNG and JPEG."""
    loaded = REGISTRY.plugins
    return {t for n in enabled_plugins(conn) if n in loaded for t in loaded[n].manifest.upload_types}


def check_installed(engine: Engine) -> None:
    """Opening books: every installed plugin is loaded with the recorded
    version and digests, and every enabled plugin's dependencies are
    installed and enabled here. Otherwise the books do not open."""
    from .db import read_only

    with read_only(engine) as conn:
        check_books(conn)


@lru_cache(maxsize=None)
def _branch_ids(versions: Path) -> frozenset[str]:
    from .migrate import branch_scripts

    return frozenset(sc.revision for sc in branch_scripts(versions))


def missing_app_message(name: str, version: str) -> str:
    return f"These books use the app {name} {version}, which this engine does not have."


def left_out_words(name: str, version: str, artifact_digest: str = "", approvals: tuple = ()) -> str | None:
    """Why books with this install record do not open, when the record is of an approved app that was left out: the
    app, what failed and the way out; else None. `approvals` are the ones held beside the record. A record of one of
    them under a name that a bundled app holds is never taken for the bundled app's own."""
    p = REGISTRY.plugins.get(name)
    claim = _claimed_apps.get((name, artifact_digest))
    if claim is None and p is not None and p.manifest.publisher == PUBLISHER \
            and any(a.name == name and a.files_digest == artifact_digest for a in approvals):
        claim = f"The app {name}: it claims a bundled app name."  # its folder is gone, or was not looked at
    recorded = _normal_version(version)
    newer = ""
    if claim is not None:
        why = f"which this engine does not run. {claim}"
        way_out = "Use the ERPClaw that ran this app, or restore a backup from before the app was approved."
    else:
        if p is not None and _normal_version(p.version) == recorded:
            return None
        if (name, recorded) in _revoked_apps:
            why = "whose signing approval was revoked, so this engine does not run it."
            way_out = "Restore a backup from before the app was approved."
        elif (name, recorded) in _failed_apps:
            why = f"which this engine does not run. {_failed_apps[(name, recorded)]}"
            way_out = ("If its approved folder was changed, put it back as it was approved, or restore a backup "
                       "from before the app was approved.")
        else:
            return None
        if p is not None and Version(p.version) > Version(recorded):
            newer = f"Run `erpclaw-books-update` as the owner to move these books to {p.version}. Otherwise: "
    return f"These books use the app {name} {version}, {why} {newer}{way_out} Nothing was changed."


def _refuse_left_out(conn: Connection, rows: dict) -> None:
    from . import admission

    approvals = admission.read_approvals(conn) if rows else ()
    for name, r in sorted(rows.items()):
        words = left_out_words(name, r["version"], r["artifact_digest"], approvals)
        if words is not None:
            raise BooksRefused(words)


def check_left_out(engine: Engine) -> None:
    """Refuse books that record a left-out app, and check nothing else. Such an app's tables have no policy in this
    process, so a server whose role check fails asks this for the words that come first."""
    from .db import read_only

    with read_only(engine) as conn:
        _refuse_left_out(conn, _install_rows(conn))


def check_books(conn: Connection) -> None:
    """check_installed on an open connection; lifecycle changes run it first."""
    from .db import demo_from_birth
    from .migrate import applied_revisions

    if _unsigned_loaded and not demo_from_birth(conn):
        raise BooksRefused(UNSIGNED_WORDS)
    rows = _install_rows(conn)
    _refuse_left_out(conn, rows)
    present, applied = set(inspect(conn).get_table_names()), applied_revisions(conn)
    for name, p in sorted(REGISTRY.plugins.items()):
        if p.migrations is not None and present & set(p.manifest.owned_tables) and not applied & _branch_ids(p.migrations):
            raise BooksRefused(f"These books have tables for app {name}, but their migration history for that "
                               "app is missing, so the engine cannot update them. Nothing was changed.")
    for name, r in sorted(rows.items()):
        p = REGISTRY.plugins.get(name)
        if p is None:
            raise BooksRefused(missing_app_message(name, r["version"]))
        differs = [what for what, rec, now in (("version", r["version"], p.version),
                                               ("manifest", r["manifest_digest"], p.manifest.digest()),
                                               ("code", r["artifact_digest"], p.artifact_digest)) if rec != now]
        if differs:
            raise BooksRefused(f"These books were set up with the {name} app {r['version']}; this engine has "
                               f"{p.version} with a different {' and '.join(differs)}. Run `erpclaw-books-update` "
                               "as the owner to update these books. Nothing was changed.")
        if r["status"] == "installed":
            for dep in p.manifest.depends:
                if rows.get(dep, {}).get("status") != "installed":
                    raise BooksRefused(f"The {name} app needs {dep}, which is not installed and enabled in these books.")


def _not_enabled(plugin: str, operation: str | None):
    from .common import Refusal

    return Refusal(f"The {plugin} app is not enabled in these books.", "plugin_not_enabled",
                   capability=f"available.op.{operation}" if operation else None, plugin=plugin)


def ensure_enabled(conn: Connection, plugin: str, operation: str | None = None) -> None:
    """Refuse unless the plugin is enabled in these books. Asked for one of its operations, the refusal names that
    operation's catalogue entry as available (in a plugin these books have not enabled)."""
    if plugin not in enabled_plugins(conn):
        raise _not_enabled(plugin, operation)


def operation_enabled(enabled: set[str], operation: str) -> None:
    """Refuse an operation whose plugin is not in `enabled` (these books' enabled_plugins, read once by the caller),
    with the same refusal as ensure_enabled."""
    plugin = REGISTRY.contract_plugin[operation]
    if plugin not in enabled:
        raise _not_enabled(plugin, operation)


PLAIN_TYPES = (dict, list, str, int, bool, type(None), Decimal)  # by exact type: no subclass is plain


def _diagnostic_step(schemas: tuple, key) -> tuple[str | int, tuple]:
    """Keep only fields at this schema location; mapping keys are always private."""
    pending, children = list(schemas), []
    field_name = list_index = dynamic_key = False
    while pending:
        schema = pending.pop()
        origin, args = typing.get_origin(schema), typing.get_args(schema)
        if origin is typing.Annotated:
            pending.append(args[0])
        elif origin in (typing.Union, types.UnionType):
            pending.extend(args)
        elif isinstance(schema, type) and issubclass(schema, BaseModel):
            for name, info in schema.model_fields.items():
                names = (name, info.alias, info.validation_alias, info.serialization_alias)
                if type(key) is str and any(type(n) is str and key == n for n in names):
                    field_name = True
                    children.append(info.annotation)
        elif origin is dict or schema is dict:
            dynamic_key = True
            if len(args) == 2:
                children.append(args[1])
        elif (origin in (list, tuple) or schema in (list, tuple)) and type(key) is int:
            list_index = True
            if args:
                child = args[0] if origin is list or args[-1] is Ellipsis else (
                    args[key] if 0 <= key < len(args) else None)
                children.append(child)
    safe = key if (field_name or list_index) and not dynamic_key else "<key>"
    return safe, tuple(children)


def _diagnostic_path(path: str, segment: str | int) -> str:
    if type(segment) is int:
        return f"{path}[{segment}]"
    return f"{path}.{segment}" if path else segment


def _not_plain(value, schemas: tuple = (), path: str = "") -> str | None:
    """Where a value is not plain JSON-shaped data; None when it is all plain. Plain is, by exact type: a dict whose
    keys are exactly text, a list, text, an integer, a bool, None and a Decimal. Anything else is not: a float, a
    tuple, a set, bytes, a model instance, an iterator, and every subclass (an enum member, an OrderedDict, a str
    or dict subclass). Nothing but type() and iteration of an exact dict or list touches the value."""
    where = path or "the value"
    kind = type(value)
    if kind is float:
        return f"{where} is a floating-point number; amounts are exact decimals"
    if kind not in PLAIN_TYPES:
        return f"{where} is a {kind.__name__}, not plain JSON-shaped data"
    if kind is dict:
        for k, v in value.items():
            if type(k) is not str:
                return f"{where} has a key that is not plain text"
            segment, child = _diagnostic_step(schemas, k)
            if (found := _not_plain(v, child, _diagnostic_path(path, segment))) is not None:
                return found
    elif kind is list:
        for i, v in enumerate(value):
            _, child = _diagnostic_step(schemas, i)
            if (found := _not_plain(v, child, _diagnostic_path(path, i))) is not None:
                return found
    return None


_MISSING = object()


def _bool_as_number(plain, validated: tuple, schemas: tuple = (), path: str = "",
                    chosen=_MISSING) -> str | None:
    """Where the model turned a bool into a number (an int field given true or false); None if nowhere.
    Pair each field's accepted input alias with its serialization alias and field name in the python-mode
    dumps. Keep the validated objects alongside them so union fields use only the variant Pydantic chose
    (by discriminator or smart-union validation). Mapping keys stay private."""
    by_alias, by_name = validated
    if type(plain) is bool:
        value = by_alias if by_alias is not _MISSING else by_name
        return None if type(value) is bool else f"{path or 'the value'} is true or false where a number is required"
    if type(plain) is dict:
        pending = [type(chosen)] if isinstance(chosen, BaseModel) else list(schemas)
        containers = []
        while pending:
            schema = pending.pop()
            origin, args = typing.get_origin(schema), typing.get_args(schema)
            if origin is typing.Annotated:
                pending.append(args[0])
            elif origin in (typing.Union, types.UnionType):
                pending.extend(args)
            elif isinstance(schema, type) and issubclass(schema, BaseModel):
                if not isinstance(chosen, schema):
                    continue
                for name, info in schema.model_fields.items():
                    alias = info.validation_alias if info.validation_alias is not None else info.alias
                    alias = name if alias is None else alias
                    choices = (alias.convert_to_aliases() if isinstance(alias, AliasChoices) else
                               [alias.path] if isinstance(alias, AliasPath) else [[alias]])
                    config = schema.model_config
                    by_alias_enabled = config.get("validate_by_alias", True)
                    by_name_enabled = config.get("validate_by_name")
                    # Pydantic's effective config preserves the legacy populate_by_name setting,
                    # otherwise disabling aliases implicitly enables names.
                    if by_name_enabled is None:
                        if config.get("populate_by_name") is not None:
                            by_alias_enabled = True
                            by_name_enabled = config["populate_by_name"]
                        else:
                            by_name_enabled = not by_alias_enabled
                    if not by_alias_enabled:
                        choices = []
                    if by_name_enabled:
                        choices = [*choices, [name]]
                    for choice in choices:
                        value = plain
                        for key in choice:
                            if type(value) is dict:
                                value = value.get(key, _MISSING)
                            elif type(value) is list and type(key) is int and -len(value) <= key < len(value):
                                value = value[key]
                            else:
                                value = _MISSING
                                break
                        if value is _MISSING:
                            continue
                        output_name = info.serialization_alias if info.serialization_alias is not None else info.alias
                        output_name = name if output_name is None else output_name
                        pair = (by_alias.get(output_name, _MISSING) if type(by_alias) is dict else _MISSING,
                                by_name.get(name, _MISSING) if type(by_name) is dict else _MISSING)
                        # A path alias is one model field, regardless of its input wrapper structure.
                        segment = choice[0] if len(choice) == 1 else name
                        if _diagnostic_step(schemas, name)[0] == "<key>":
                            segment = "<key>"
                        if not all(x is _MISSING for x in pair) and (
                                w := _bool_as_number(value, pair, (info.annotation,),
                                                     _diagnostic_path(path, segment),
                                                     getattr(chosen, name, _MISSING))):
                            return w
                        break  # Pydantic uses the first present validation alias.
            else:
                containers.append(schema)
        if schemas and not containers:
            return None
        schemas = tuple(containers)
        for k, v in plain.items():
            pair = (by_alias.get(k, _MISSING) if type(by_alias) is dict else _MISSING,
                    by_name.get(k, _MISSING) if type(by_name) is dict else _MISSING)
            segment, child = _diagnostic_step(schemas, k)
            child_chosen = chosen.get(k, _MISSING) if isinstance(chosen, dict) else _MISSING
            if not all(x is _MISSING for x in pair) and (
                    w := _bool_as_number(v, pair, child, _diagnostic_path(path, segment), child_chosen)):
                return w
    if type(plain) is list:
        for i, v in enumerate(plain):
            pair = tuple(x[i] if type(x) in (list, tuple) and i < len(x) else _MISSING for x in (by_alias, by_name))
            _, child = _diagnostic_step(schemas, i)
            child_chosen = chosen[i] if isinstance(chosen, (list, tuple)) and i < len(chosen) else _MISSING
            if not all(x is _MISSING for x in pair) and (
                    w := _bool_as_number(v, pair, child, _diagnostic_path(path, i), child_chosen)):
                return w
    return None


def _validation_text(e: ValidationError, model: type[BaseModel]) -> str:
    # Validator messages and context can repeat owner data; only paths and error types are diagnostic.
    errors = e.errors(include_input=False, include_context=False, include_url=False)
    details = []
    for err in errors[:4]:
        schemas, path = (model,), ""
        for key in err["loc"]:
            segment, schemas = _diagnostic_step(schemas, key)
            path = _diagnostic_path(path, segment)
        details.append(f"{path or 'the value'}: {err['type']}")
    return "; ".join(details)


def _validated(model: type[BaseModel], raw, what: str, code: str) -> BaseModel:
    """`raw` checked to be plain JSON-shaped data before anything else touches it, then validated by `model`
    (by alias, as model_validate does); a bool the model would read as a number is refused."""
    from .common import Refusal

    bad = f"it is a {type(raw).__name__}, not a dict" if type(raw) is not dict else _not_plain(raw, (model,))
    if bad is not None:
        log.warning("%s refused (%s): %s", what, code, bad)
        raise Refusal(say("plugin_boundary_failed"), code)
    try:
        validated = model.model_validate(raw)
    except ValidationError as e:
        log.warning("%s refused (%s): %s: %s", what, code, type(e).__name__, _validation_text(e, model))
        raise Refusal(say("plugin_boundary_failed"), code) from None
    dumps = (validated.model_dump(mode="python", by_alias=True, warnings=False),
             validated.model_dump(mode="python", by_alias=False, warnings=False))
    if (bad := _bool_as_number(raw, dumps, (model,), chosen=validated)) is not None:
        log.warning("%s refused (%s): %s", what, code, bad)
        raise Refusal(say("plugin_boundary_failed"), code)
    return validated


def _currencies(value) -> set[str]:
    """The currency of every Money in a validated model, nested ones included."""
    if isinstance(value, Money):
        return {value.currency}
    if isinstance(value, BaseModel):
        return set().union(*(_currencies(getattr(value, f)) for f in type(value).model_fields))
    if isinstance(value, (list, tuple)):
        return set().union(*(_currencies(v) for v in value))
    if isinstance(value, dict):
        return set().union(*(_currencies(v) for v in value.values()))
    return set()


def _known_currencies(ctx: Ctx, model: BaseModel, what: str) -> None:
    from . import models as m
    from .common import Refusal

    codes = _currencies(model)
    known = set(ctx.conn.execute(select(m.currency.c.code).where(m.currency.c.code.in_(codes))).scalars()) \
        if codes else set()
    if codes - known:
        currencies = ", ".join(sorted(codes - known))
        log.warning("%s refused (unknown_currency): %s", what, currencies)
        raise Refusal(say("plugin_boundary_currency_unknown", currencies=currencies), "unknown_currency")


def _service_uses(caller: str) -> list[tuple[str, bool]]:
    """The parsed uses of a loaded plugin; nothing for any other caller, but the core: a service that a loaded plugin
    declares as a document model, and its number lookup, count as optional uses of the core."""
    p = REGISTRY.plugins.get(caller)
    out = [parse_use(u) for u in p.manifest.uses] if p is not None else []
    if caller == "core":
        for plugin in REGISTRY.plugins.values():
            for doc in plugin.manifest.documents:
                out.append((f"{plugin.name}.{doc.model}", True))
            if f"{plugin.name}.voucher_numbers" in REGISTRY.services:  # the core names a document by its number
                out.append((f"{plugin.name}.voucher_numbers", True))
    return out


def use_matches(use: str, name: str) -> bool:
    """Whether one parsed use names the service `name` ("<plugin>.<service>", plain): the use itself, or, for the
    discovered use, a loaded plugin's service of that one name. A name no loaded plugin offers is never discovered,
    so it stays undeclared; the discovered use is never itself a service."""
    owner, _, service = use.partition(".")
    if owner != "*":
        return use == name
    return service == DISCOVERED_SERVICE and name.partition(".")[2] == service and name in REGISTRY.services


def declares_service(plugin: str, name: str) -> bool:
    """Whether the caller declares the service `name` ("<plugin>.<service>", plain), as a plain use or an optional one:
    the one answer every reader uses, so no plugin re-derives it."""
    return any(use_matches(use, name) for use, _ in _service_uses(plugin))


_DISABLED_TAX_READS = frozenset({"tax.rates_by_id", "tax.stored_lines", "tax.stored_lines_batch"})
# The optional-service refusal text is part of plugin/3.
_OPTIONAL_SERVICE_OFF = "The {name} plugin is not enabled in these books."


def call_service(ctx: Ctx, caller: str, name: str, input: dict) -> dict:
    """Call another plugin's service on the caller's `Ctx`: the same connection, transaction and company. Only plain
    JSON-shaped data crosses, both ways (_not_plain): the caller passes a dict, validated into the service's input
    model; the service returns a dict, never a model instance, validated by its output model; the caller receives
    that model's model_dump(mode="json", by_alias=True), checked to be plain again, since the dump runs the model's
    own serializers. Refused (each a Refusal, nothing written by the call): a service the caller's declaration does
    not list in `uses`, plain or optional (undeclared_service); a callee not enabled in these books, or an optional
    one not loaded here (plugin_not_enabled), except an opted-in tax history read recorded in these books; a write
    service on any `Ctx` but an approved card's commit (service_outside_commit); an input or an output that is not
    plain data or does not match its model (service_input, service_output); a `Money` in either whose currency is
    not one of the books' (unknown_currency). A Refusal the service raises reaches
    the caller unchanged: its code, message, options and data."""
    from .common import Refusal

    sv = REGISTRY.services.get(name)
    callee = name.partition(".")[0]
    optional = any(opt and use_matches(use, name) for use, opt in _service_uses(caller))
    owner = approval_scope._caller_owner(ctx)
    if (not declares_service(caller, name) or (sv is None and not optional)
            or (owner is not None and owner != caller)):
        log.warning("Service %s refused (undeclared_service): caller=%s, owner=%s", name, caller, owner)
        raise Refusal(say("plugin_boundary_failed"), "undeclared_service")
    try:
        if sv is None:  # an optional service whose plugin is not loaded here: as disabled, never a silent no-op
            raise _not_enabled(callee, None)
        if name in _DISABLED_TAX_READS and sv.effect == "read" and sv.read_when_disabled:
            if callee not in _install_rows(ctx.conn):
                raise _not_enabled(callee, None)
        else:
            ensure_enabled(ctx.conn, callee)
    except Refusal as refused:
        if optional and refused.code == "plugin_not_enabled":
            raise Refusal(_OPTIONAL_SERVICE_OFF.format(name=callee), "plugin_not_enabled", plugin=callee) from None
        raise
    if sv.effect == "write" and approval_scope.committing(ctx) is None:
        log.warning("Service %s refused (service_outside_commit): write outside approved commit", name)
        raise Refusal(say("plugin_boundary_failed"), "service_outside_commit")
    with approval_scope._service(ctx, caller, callee, "read"):
        inp = _validated(sv.input_model, input, f"The input to {name}", "service_input")
        _known_currencies(ctx, inp, f"The input to {name}")  # each Money's currency is a row of the books' currency table
    with approval_scope._service(ctx, caller, callee, sv.effect):
        raw = sv.fn(ctx, inp)
    what = f"The result the service {name} returned"
    with approval_scope._service(ctx, caller, callee, "read"):
        out = _validated(sv.output_model, raw, what, "service_output")
        _known_currencies(ctx, out, what)
        try:
            result = out.model_dump(mode="json", by_alias=True)
        except Exception as e:  # noqa: BLE001  (a serializer that fails is refused, never passed on)
            log.warning("%s refused (service_output): serialization failed (%s)", what, type(e).__name__)
            raise Refusal(say("plugin_boundary_failed"), "service_output") from None
    if (bad := _not_plain(result, (sv.output_model,))) is not None:  # the model's own serializers ran in the dump
        log.warning("%s refused (service_output): %s", what, bad)
        raise Refusal(say("plugin_boundary_failed"), "service_output")
    return result


def owed_sources(side: str) -> list[tuple[str, OwedSource]]:
    """Every declared owed source of one side ("payable" or "receivable") of the loaded plugins, as (owner,
    declaration), in registry order (core first), then any plugin added to the registry after it was filled, by
    name. The loaded set holds for all books, as the fixed lists did, and it is the engine's: a registry a caller
    binds to REGISTRY for its own contracts (a core-only one, say) neither narrows nor widens it."""
    loaded = _ENGINE_REGISTRY
    names = [n for n in loaded.order if n in loaded.plugins]
    names += sorted(set(loaded.plugins) - set(names))
    return [(name, decl) for name in names for decl in loaded.plugins[name].manifest.owed_sources
            if decl.side == side]


def name_columns() -> list[tuple[str, str]]:
    """Every declared name column of the loaded plugins, as (table, column). Like the owed sources, the set is the
    engine's and holds for all books: an app switched off keeps its records, so it stays in the set."""
    return [tuple(entry.split(".")) for plugin in _ENGINE_REGISTRY.plugins.values()
            for entry in plugin.manifest.name_columns]


def polls() -> list[tuple[str, Poll]]:
    """Every declared poll of the loaded plugins, in plugin-name order: [(plugin, poll)]."""
    return [(name, REGISTRY.plugins[name].manifest.poll) for name in sorted(REGISTRY.plugins)
            if REGISTRY.plugins[name].manifest.poll is not None]


def install_preview(p: Plugin) -> dict:
    """What installing the plugin adds to a set of books, shown before it does."""
    return {"plugin": p.name, "version": p.version, "tables": sorted(p.manifest.owned_tables),
            "operations": sorted(p.manifest.contracts.items()), "metrics": sorted(p.manifest.metrics),
            "slots": sorted(p.manifest.slots)}


def _check_filler_slots(rows: dict[str, dict], p: Plugin) -> None:
    """Switching `p` on leaves at most one enabled app filling each one-filler slot in these books: the install, the
    straight switch-on and the switch-on card each call this with the books' install rows. The mail pair first, the
    stricter rule with its own words: one message connector per set of books, whichever of the two message slots
    each fills. Then each one-filler slot `p` fills, in core's slot order. The enabled apps are read in name order,
    so a refusal names the same app on every run; `p` itself and an app this engine does not load are skipped."""
    from .common import Refusal

    on = [n for n in sorted(rows) if n != p.name and rows[n]["status"] == "installed" and n in REGISTRY.plugins]
    if MESSAGE_SLOTS & set(p.slots):
        for other in on:
            if MESSAGE_SLOTS & set(REGISTRY.plugins[other].slots):
                raise Refusal(f"These books already send messages through {other}; disable it first.",
                              "message_connector_installed")
    for slot, cardinality in SLOTS.items():
        if cardinality != "one" or slot not in p.slots:
            continue
        for other in on:
            if slot in REGISTRY.plugins[other].slots:
                raise Refusal(f"These books already have {other} switched on as the app that {SLOT_WORDS[slot]}; "
                              "disable it first.", "slot_already_filled")


def _install_checks(conn: Connection, p: Plugin) -> None:
    from .common import Refusal
    from .migrate import applied_core_revision, core_at_or_after

    rows = _install_rows(conn)
    if p.name in rows:
        if rows[p.name]["status"] == "disabled":
            title = p.title or p.name.capitalize()
            raise Refusal(f"{title} is not switched on in these books. A card can switch it on.",
                          "plugin_installed",
                          next_action="switch_on_plugin", next_fields={"plugin": p.name})
        raise Refusal(f"The {p.name} app is already installed in these books.", "plugin_installed")
    for dep in p.manifest.depends:
        if rows.get(dep, {}).get("status") != "installed":
            raise Refusal(f"The {p.name} app needs {dep} installed and enabled in these books first.",
                          "plugin_dependency")
    _check_filler_slots(rows, p)
    applied = applied_core_revision(conn)  # the books' core revision, not only the engine's
    if applied is None or not core_at_or_after(applied, p.manifest.after_core_revision):
        raise Refusal(f"The {p.name} app needs these books at core revision {p.manifest.after_core_revision} "
                      f"or later; they are at {applied or 'no core revision'}.", "plugin_core_revision")


def _lock_install_chains(conn: Connection) -> None:
    """An install changes availability in every company, including an absent read-set row.
    Lock all heads in a stable order before checks or writes, held to transaction end."""
    from . import ledger, models as m
    from .common import company_today

    columns = {column["name"] for column in inspect(conn).get_columns("company")}
    zone = m.company.c.time_zone if "time_zone" in columns else literal(None)
    companies = select(m.company.c.id, m.company.c.name, m.company.c.functional_currency, zone).order_by(m.company.c.id)
    for company_id, name, currency, time_zone in conn.execute(companies):
        # Only the required Ctx fields: no runtime or approval scope is needed.
        # Pending setup companies may have no name or currency yet, as in company_ctx.
        ledger.lock_chain(Ctx(conn, company_id, name, currency, company_today(time_zone)))


def install_into(conn: Connection, p: Plugin, runtime_role: str | None = None) -> None:
    """Install on the caller's transaction, as the owner: the chain locks, the checks, then the
    plugin's branch to its head, the install record and, when a runtime role
    is named, its grants. A failure at any step leaves none of them."""
    from .grants import apply_grants
    from .migrate import upgrade_plugin

    _lock_install_chains(conn)
    _install_checks(conn, p)
    if p.migrations is not None:
        upgrade_plugin(conn, p.name)  # a reinstall after uninstall is a no-op upgrade
    _record(conn, p)
    if runtime_role:
        apply_grants(conn, runtime_role)


def install_record(conn: Connection, p: Plugin) -> None:
    """Take the chain locks, check and record an install (its tables already exist)."""
    _lock_install_chains(conn)
    _install_checks(conn, p)
    _record(conn, p)


def _record(conn: Connection, p: Plugin, status: str = "installed") -> None:
    from . import models as m
    from .common import now

    conn.execute(m.plugin_install.insert().values(
        name=p.name, version=p.version, kind=p.kind, installed_at=now(), manifest_digest=p.manifest.digest(),
        artifact_digest=p.artifact_digest, after_core_revision=p.manifest.after_core_revision, status=status))
    _record_roles(conn, p)


def _record_roles(conn: Connection, p: Plugin) -> None:
    """The recorded plugin's account roles into account_role, with the plugin as owner. A role the table already
    holds under another owner refuses; under the same owner it is left alone."""
    from .common import Refusal
    from .db import metadata

    if not p.manifest.account_roles:
        return
    table = metadata.tables.get("account_role")
    if table is None:  # the role table is not in this schema: nothing to record
        return
    have = {r["name"]: r["owner"] for r in conn.execute(select(table.c.name, table.c.owner)).mappings()}
    for decl in p.manifest.account_roles:
        if decl.name in have:
            if have[decl.name] != p.name:
                raise Refusal(f"Account role {decl.name} is already owned by the {have[decl.name]} app.",
                              "account_role_owned")
            continue
        conn.execute(table.insert().values(name=decl.name, root_type=decl.root, normal_side=decl.side,
                                           owner=p.name))


def record_disabled(conn: Connection, p: Plugin) -> None:
    """Record a loaded plugin as switched off: its tables exist, its operations refuse until a card switches it on."""
    _record(conn, p, status="disabled")


def enable_plugin(conn: Connection, name: str) -> None:
    """Switch a recorded plugin on, on the caller's connection and transaction: the books check first, then the chain
    locks, then the dependency and filled-slot checks, then its status to installed. It makes no table and changes
    no grant."""
    from . import models as m
    from .common import Refusal

    check_books(conn)
    p = REGISTRY.plugins.get(name)
    rows = _install_rows(conn)
    if p is None or name not in rows:
        raise Refusal(f"The {name} app is not installed in these books.", "plugin_not_installed")
    if rows[name]["status"] == "installed":
        raise Refusal(f"{p.title or name} is already switched on.", "plugin_already_on")
    _lock_install_chains(conn)
    for dep in p.manifest.depends:
        if rows.get(dep, {}).get("status") != "installed":
            raise Refusal(f"The {name} app needs {dep} installed and enabled in these books first.",
                          "plugin_dependency")
    _check_filler_slots(rows, p)
    conn.execute(m.plugin_install.update().where(m.plugin_install.c.name == name).values(status="installed"))


def install_plugin(engine: Engine, name: str, runtime_role: str | None = None) -> None:
    """As the owner, in one transaction: the plugin's branch, its record and, when a
    runtime role is named, its grants, verified before commit."""
    from .common import Refusal

    p = REGISTRY.plugins.get(name)
    if p is None or name == "core":
        raise Refusal(f"This engine has no app called {name}.", "no_plugin")
    check_installed(engine)  # the books' existing installs must match before anything changes
    with engine.begin() as conn:
        install_into(conn, p, runtime_role)


def _dependents(rows: dict[str, dict], name: str, statuses: tuple[str, ...]) -> list[str]:
    return sorted(n for n, r in rows.items() if r["status"] in statuses and n in REGISTRY.plugins
                  and name in REGISTRY.plugins[n].manifest.depends)


def disable_plugin(conn: Connection, name: str) -> None:
    """Its operations, metrics and slots stop for these books; its data stays readable."""
    from . import models as m
    from .common import Refusal

    check_books(conn)
    rows = _install_rows(conn)
    if rows.get(name, {}).get("status") != "installed":
        raise Refusal(f"The {name} app is not enabled in these books.", "plugin_not_enabled")
    dependents = _dependents(rows, name, ("installed",))
    if dependents:
        raise Refusal(f"The {name} app cannot be disabled while {', '.join(dependents)} depends on it.",
                      "plugin_has_dependents")
    conn.execute(m.plugin_install.update().where(m.plugin_install.c.name == name).values(status="disabled"))


def uninstall_plugin(conn: Connection, name: str) -> None:
    """Remove the install record; its tables and data are kept. Refused while
    any posting has one of its voucher types, or another plugin depends on it."""
    from . import models as m
    from .common import Refusal

    check_books(conn)
    rows = _install_rows(conn)
    if name not in rows:
        raise Refusal(f"The {name} app is not installed in these books.", "plugin_not_installed")
    dependents = _dependents(rows, name, ("installed", "disabled"))
    if dependents:
        raise Refusal(f"The {name} app cannot be uninstalled while {', '.join(dependents)} depends on it.",
                      "plugin_has_dependents")
    p = REGISTRY.plugins.get(name)
    types = list(p.manifest.voucher_types) if p else []
    kinds = types + [t + ":reversal" for t in types]
    if kinds and conn.execute(select(m.posting.c.id).where(m.posting.c.voucher_type.in_(kinds)).limit(1)).first():
        raise Refusal(f"The {name} app cannot be uninstalled: posted documents in these books depend on it. "
                      "It can be disabled instead.", "plugin_has_postings")
    conn.execute(m.plugin_install.delete().where(m.plugin_install.c.name == name))
