"""Plugin manifests: what a plugin is, needs, owns and offers.

Every plugin ships one, validated when it loads; a missing or unknown field
refuses the plugin. Tier 1 plugins are first-party code running in the
engine's process: the manifest makes our own mistakes fail loudly, it does
not contain hostile code.
"""
from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Annotated, Literal

from packaging.specifiers import InvalidSpecifier, SpecifierSet
from packaging.version import InvalidVersion, Version
from pydantic import Field, field_validator

from .declarations import (NAME, AreaDecl, DocumentDecl, DueWork, OwedSource, Poll, PostingType, RoleDecl, ToolPlace,
                           _Strict)

PUBLISHER = "AvanSaber Inc"
# Third-party execution is off in v3.0: only these distributions may load.
FIRST_PARTY_DISTRIBUTIONS = frozenset({"erpclaw-sales", "erpclaw-email-folder", "erpclaw-stock", "erpclaw-email", "erpclaw-manufacturing", "erpclaw-exchange-rates", "erpclaw-sales-quotes", "erpclaw-sales-documents", "erpclaw-purchases", "erpclaw-expenses", "erpclaw-chart", "erpclaw-journal", "erpclaw-transfer", "erpclaw-transactions", "erpclaw-year-end", "erpclaw-export", "erpclaw-bank", "erpclaw-tax", "erpclaw-usa", "erpclaw-currency", "erpclaw-reports", "erpclaw-payments", "erpclaw-bank-feeds", "erpclaw-move-in", "erpclaw-warehouse", "erpclaw-approvals"})
LICENCES = frozenset({"GPL-3.0-only", "GPL-3.0-or-later", "LGPL-3.0-or-later", "MIT", "BSD-2-Clause",
                      "BSD-3-Clause", "Apache-2.0"})
EFFECTS = ("read", "draft", "write", "destructive")
Effect = Literal["read", "draft", "write", "destructive"]
SERVICE_EFFECTS = ("read", "write")
# The optional fields a manifest leaves out of its digest while they are empty or have their default, so a manifest
# written before they existed keeps the digest its books recorded.
DIGEST_OPTIONAL = (
    "services",
    "uses",
    "events",
    "plugin_contract",
    "tier",
    "setup_action",
    "open_work",
    "areas",
    "tool_areas",
    "series",
    "posting_types",
    "rights",
    "account_roles",
    "documents",
    "reports",
    "export_files",
    "approval_amounts",
    "key_names",
    "due_work",
    "poll",
    "state_tables",
    "attachment_types",
    "upload_types",
    "owed_sources",
    "cancel_check",
)
# The optional fields whose default is not empty: left out of the digest while they hold it.
_DIGEST_DEFAULTS = {"events": {"emits": [], "consumes": []}, "plugin_contract": "plugin/1", "tier": "optional"}


def parse_use(entry: str) -> tuple[str, bool]:
    """A uses entry as (the plain "<plugin>.<service>", whether it is optional): the one place that reads the
    optional mark, a single trailing "?". Every reader of uses goes through it."""
    return (entry[:-1], True) if entry.endswith("?") else (entry, False)


class Source(_Strict):
    repository: str
    commit: str


class SlotDecl(_Strict):
    cardinality: Literal["one", "many"]
    selection: str


class Events(_Strict):
    emits: list[str]
    consumes: list[str]


class Capabilities(_Strict):
    network: list[str]
    files: list[str]


class ServiceDecl(_Strict):
    """A service this plugin offers other plugins: called inside the caller's transaction, never by the model."""
    name: str = Field(pattern=rf"^{NAME}$")
    effect: Literal["read", "write"]


class Manifest(_Strict):
    name: str = Field(pattern=rf"^{NAME}$")
    version: str
    publisher: str
    distribution: str
    licence: str
    source: Source
    engine: str
    after_core_revision: str
    depends: dict[str, str]
    conflicts: list[str]
    owned_tables: list[str]
    contracts: dict[str, Effect]
    calls: list[str]
    events: Events = Field(default_factory=lambda: Events(emits=[], consumes=[]))
    slots: dict[str, SlotDecl]
    voucher_types: list[str]
    capabilities: Capabilities
    metrics: list[str]
    services: list[ServiceDecl] = Field(default_factory=list)
    # "<plugin>.<service>", or "<plugin>.<service>?" for an optional use (plugin/3): see parse_use
    uses: list[Annotated[str, Field(pattern=rf"^{NAME}\.{NAME}\??$")]] = Field(default_factory=list)
    plugin_contract: Annotated[str, Field(pattern=r"^plugin/[0-9]+$")] = "plugin/1"
    tier: Literal["default", "optional"] = "optional"
    setup_action: str | None = None  # one of its own write contracts, named on the switch-on card
    open_work: str | None = None  # one of its own read services
    areas: list[AreaDecl] = Field(default_factory=list)
    tool_areas: dict[str, ToolPlace] = Field(default_factory=dict)
    series: list[Annotated[str, Field(pattern=r"^[A-Z]{1,6}$")]] = Field(default_factory=list)
    posting_types: dict[str, PostingType] = Field(default_factory=dict)
    rights: dict[str, str] = Field(default_factory=dict)
    account_roles: list[RoleDecl] = Field(default_factory=list)
    documents: list[DocumentDecl] = Field(default_factory=list)
    reports: list[str] = Field(default_factory=list)  # the names of the plugin's Report objects
    export_files: list[str] = Field(default_factory=list)  # the file names of the plugin's ExportFile objects
    # the plugin's own write contracts whose preview states an approval amount; empty by default
    approval_amounts: list[str] = Field(default_factory=list)
    # the secret names this connector reads from the key pipe, each kept only in memory
    key_names: list[Annotated[str, Field(pattern=rf"^{NAME}$")]] = Field(default_factory=list)
    # the plugin's due-work kinds for the shared daily run, each with its batch cards
    due_work: list[DueWork] = Field(default_factory=list)
    # a connector's one poll, empty when it has none: the read that fetches and stages findings
    poll: Poll | None = None
    # a connector's state tables, of its own owned tables: cursors, staged rows, the time of the last complete check
    state_tables: list[str] = Field(default_factory=list)
    # the plugin's documents that may carry files (each at most 40 characters, the width of attachment.voucher_type)
    attachment_types: list[Annotated[str, Field(pattern=rf"^{NAME}$")]] = Field(default_factory=list)
    # the held types the plugin reads, beyond PDF, PNG and JPEG: only "text/csv" in this version
    upload_types: list[Literal["text/csv"]] = Field(default_factory=list)
    # the plugin's voucher types that may change what a supplier or a customer is owed
    owed_sources: list[OwedSource] = Field(default_factory=list)
    # one of its own read services: asked before another plugin cancels a document this plugin made
    cancel_check: str | None = None

    @field_validator("services")
    @classmethod
    def _services(cls, v: list[ServiceDecl]) -> list[ServiceDecl]:
        names = [s.name for s in v]
        twice = sorted({n for n in names if names.count(n) > 1})
        if twice:
            raise ValueError(f"service {twice[0]} is declared more than once")
        return v

    @field_validator("uses")
    @classmethod
    def _uses(cls, v: list[str]) -> list[str]:
        names = [parse_use(u)[0] for u in v]
        twice = sorted({n for n in names if names.count(n) > 1})
        if twice:
            raise ValueError(f"{twice[0]} is listed in uses more than once")
        return v

    @field_validator("key_names")
    @classmethod
    def _key_names(cls, v: list[str]) -> list[str]:
        twice = sorted({n for n in v if v.count(n) > 1})
        if twice:
            raise ValueError(f"key name {twice[0]} is declared more than once")
        return v

    @field_validator("version")
    @classmethod
    def _version(cls, v: str) -> str:
        try:
            Version(v)
        except InvalidVersion:
            raise ValueError(f"{v!r} is not a PEP 440 version") from None
        return v

    @field_validator("engine")
    @classmethod
    def _engine(cls, v: str) -> str:
        try:
            SpecifierSet(v)
        except InvalidSpecifier:
            raise ValueError(f"{v!r} is not a version specifier") from None
        return v

    @field_validator("depends")
    @classmethod
    def _depends(cls, v: dict[str, str]) -> dict[str, str]:
        for name, spec in v.items():
            try:
                SpecifierSet(spec)
            except InvalidSpecifier:
                raise ValueError(f"dependency {name}: {spec!r} is not a version specifier") from None
        return v

    @field_validator("licence")
    @classmethod
    def _licence(cls, v: str) -> str:
        if v not in LICENCES:
            raise ValueError(f"licence {v!r} is not in the allowed set")
        return v

    def digest(self) -> str:
        """sha256 of the manifest's canonical JSON. The DIGEST_OPTIONAL fields are left out while empty or holding
        their default, so a manifest without them has the digest it had before they existed, and books installed
        then still open."""
        body = self.model_dump(mode="json")
        for key in DIGEST_OPTIONAL:
            if not body[key] or body[key] == _DIGEST_DEFAULTS.get(key):
                del body[key]
        body = json.dumps(body, sort_keys=True, separators=(",", ":"))
        return hashlib.sha256(body.encode()).hexdigest()


def artifact_digest(package_dir: Path) -> str:
    """sha256 over (relative path, sha256 of bytes) for every file of a
    plugin's top-level package, compiled caches excluded. The same for a
    wheel and a workspace install, so changed code changes it."""
    entries = []
    for f in sorted(package_dir.rglob("*")):
        if f.is_dir() or "__pycache__" in f.parts or f.suffix == ".pyc":
            continue
        entries.append([f.relative_to(package_dir).as_posix(), hashlib.sha256(f.read_bytes()).hexdigest()])
    return hashlib.sha256(json.dumps(entries, separators=(",", ":")).encode()).hexdigest()
