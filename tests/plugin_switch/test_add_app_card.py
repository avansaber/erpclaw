"""Adding a checked outside app by its card, and what the offer hides.

The wheel is built with zipfile from the signed example fixture and each
test's key made at run time and kept only in memory. The staged folder is
the one the three checks leave: the wheel check, the manifest check in a
child, and the staging of that copy for the card to read as data.
"""

from __future__ import annotations

import dataclasses
import json
import sys
import uuid
from datetime import datetime, timezone
from itertools import count
from pathlib import Path

import pytest
from sqlalchemy import func, select, update

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "admission"))

from approved import _cleanup_modules, engine_url, install_row, loading, plant_approval
from wheels import (DISTRIBUTION, MAKER, MANIFEST_DIGEST, NAME, VERSION, build_wheel, passed_trial, sign,
                    sign_wheel, trust_key, wheel_members)

from erpclaw_core import administration, admission, approvals, door, models as m, plugins, principals
from erpclaw_core.app_signature import signature_id
from erpclaw_core.common import company_ctx
from erpclaw_core.manifest import Manifest, SlotDecl
from erpclaw_core.plugins import REGISTRY, Registry, disable_plugin, record_disabled

from test_plugins import plug

_WHEELS = count()


def _after_revision() -> str:
    from erpclaw_core.migrate import core_revisions

    revisions = core_revisions()
    return "0039" if "0039" in revisions else sorted(revisions)[0]


def _manifest_dict(over=None) -> dict:
    manifest = {
        "name": NAME, "version": VERSION, "publisher": "Example Author", "distribution": DISTRIBUTION,
        "licence": "MIT",
        "source": {"repository": "https://example.com/example-author/tip-jar", "commit": "tip-jar-1.1.0"},
        "engine": ">=0.0.2", "after_core_revision": _after_revision(), "depends": {}, "conflicts": [],
        "owned_tables": [], "contracts": {}, "calls": [], "slots": {}, "voucher_types": [],
        "capabilities": {"network": [], "files": []}, "metrics": [], "plugin_contract": "plugin/6",
        "tier": "optional",
    }
    manifest.update(over or {})
    return manifest


def _variant(manifest_over=None, *, kind="business-module", sends="", adds="Record tips."):
    manifest = _manifest_dict(manifest_over)
    return (
        "from pydantic import Field\n"
        "from erpclaw_core.contracts import Contract, Input, Result\n"
        "from erpclaw_core.manifest import Manifest\n"
        "from erpclaw_core.plugins import Plugin\n\n"
        "class _In(Input):\n    pass\n\n"
        "def _run(ctx, inp):\n    return Result('ok')\n\n"
        f"MANIFEST = Manifest(**{manifest!r})\n"
        f"PLUGIN = Plugin(manifest=MANIFEST, kind={kind!r}, contracts=[], slots={{}}, services=[], "
        f"title='Tip jar', adds={adds!r}, sends={sends!r})\n"
    )


def _roots(tmp_path, monkeypatch) -> dict:
    staged, approved, staging = tmp_path / "staged", tmp_path / "approved", tmp_path / "staging"
    for folder in (staged, approved, staging):
        folder.mkdir(parents=True, exist_ok=True)
    monkeypatch.setenv("ERPCLAW_STAGED_APPS", str(staged))
    monkeypatch.setenv("ERPCLAW_APPROVED_APPS", str(approved))
    return {"staged": staged, "approved": approved, "staging": staging}


def _stage(tmp_path, monkeypatch, roots, *, source=None, manifest_over=None, manifest_digest=None):
    """Run the checks over one wheel and stage the copy they leave; return its record."""
    members = wheel_members()
    if source is not None:
        members[f"{NAME}/__init__.py"] = source.encode()
        members = {path: content for path, content in members.items()
                   if not path.startswith(f"{NAME}/migrations/")}
        manifest_digest = Manifest(**_manifest_dict(manifest_over)).digest()
    wheel = build_wheel(tmp_path / f"add-{next(_WHEELS)}.whl", members.items())
    if manifest_digest is None:
        statement, signature = sign_wheel(wheel, monkeypatch)
    else:
        statement, signature = sign_wheel(wheel, monkeypatch, manifest_digest=manifest_digest)
    folder, record = admission.check_signature(wheel, statement, signature,
                                               approved_apps=roots["approved"],
                                               staging_root=roots["staging"])
    card = admission.check_manifest(folder, record, timeout=120)
    candidate_id = admission.stage_candidate(folder, record, card, statement=statement,
                                             signature=signature, staged_apps=roots["staged"],
                                             trial=passed_trial(record))
    return {"candidate_id": candidate_id, "record": record, "card": card,
            "statement": statement, "signature": signature,
            "folder": roots["staged"] / candidate_id / "app"}


def _owner(engine) -> dict:
    return door.person(engine)


def _fresh(engine, who) -> dict:
    with engine.connect() as conn:
        return principals.by_id(conn, who["id"])


def _manager(engine) -> dict:
    with engine.begin() as conn:
        cid = company_ctx(conn).company_id
        token = administration.add_principal(conn, "CardManager",
                                             ["view", "draft", "approve", "post"], [cid])
        return principals.authenticate(conn, token)


def _approval_rows(engine) -> list[dict]:
    with engine.connect() as conn:
        return [dict(r) for r in conn.execute(select(m.app_approval)).mappings()]


def _commit_audits(engine) -> int:
    with engine.connect() as conn:
        return conn.execute(select(func.count()).select_from(m.audit_log).where(
            m.audit_log.c.action == "commit:add_app")).scalar_one()


def _install_status(engine, name: str):
    with engine.connect() as conn:
        return conn.execute(select(m.plugin_install.c.status).where(
            m.plugin_install.c.name == name)).scalar()


def _tools(engine, who) -> dict:
    return {t["function"]["name"]: t for t in door.tools(engine, who)}


def test_the_card_shows_what_check_2_found(engine, tmp_path, monkeypatch):
    """The exact title and rows: what the manifest check read, the signed maker, the reviewer."""
    from erpclaw_core import connector_keys
    from erpclaw_core.secrets import validate_secret_value

    roots = _roots(tmp_path, monkeypatch)
    source = _variant({"capabilities": {"network": ["tips.example.com"], "files": []},
                       "key_names": ["tip_key"], "person_host": True},
                      kind="connector", sends="Sends a thank-you note.", adds="Record tips from elsewhere.")
    staged = _stage(tmp_path, monkeypatch, roots, source=source,
                    manifest_over={"capabilities": {"network": ["tips.example.com"], "files": []},
                                   "key_names": ["tip_key"], "person_host": True})
    saved = dict(connector_keys._KEYS)
    connector_keys.install({(NAME, "tip_key"): validate_secret_value("planted-tip-secret-123")})
    try:
        card = door.act(engine, "add_app", {"candidate_id": staged["candidate_id"]}, _owner(engine))
    finally:
        connector_keys.install(saved)
    assert card["kind"] == "card", card
    assert "planted-tip-secret-123" not in json.dumps(card)
    assert card["title"] == f"Add the Tip jar app {VERSION}"
    rows = [[row["label"], row["value"]] for row in card["rows"]]
    assert rows[0][0] == "Company"
    assert rows[1:] == [
        ["Adds", "Record tips from elsewhere."],
        ["Connects to", "tips.example.com, a host you name on its switch-on card"],
        ["Keys", "tip key"],
        ["What is sent", "Sends a thank-you note."],
        ["Made by", MAKER],
        ["Reviewed by", f"AvanSaber ({signature_id(staged['signature'])})"],
        ["Your books", "Nothing changes now. When the owner runs erpclaw-books-update, the app is added "
                       "switched off; its own switch-on card turns it on."],
    ]


def test_a_failed_or_changed_candidate_is_refused(engine, tmp_path, monkeypatch):
    """An unknown ID, a failed check, changed files, a changed record and a changed install row."""
    roots = _roots(tmp_path, monkeypatch)
    owner = _owner(engine)

    refused = door.act(engine, "add_app", {"candidate_id": "0" * 32}, owner)
    assert (refused["kind"], refused["code"]) == ("refusal", "candidate_refused"), refused

    _failed_check(tmp_path, monkeypatch, roots)
    staged = _stage(tmp_path, monkeypatch, roots)
    record_path = roots["staged"] / staged["candidate_id"] / "erpclaw-candidate.json"
    record_data = json.loads(record_path.read_text())
    record_data["card"] = None
    record_path.write_text(json.dumps(record_data))
    refused = door.act(engine, "add_app", {"candidate_id": staged["candidate_id"]}, owner)
    assert (refused["kind"], refused["code"]) == ("refusal", "candidate_refused"), refused
    record_data["card"] = staged["card"]
    record_path.write_text(json.dumps(record_data))

    card = door.act(engine, "add_app", {"candidate_id": staged["candidate_id"]}, owner)
    assert card["kind"] == "card", card
    (staged["folder"] / NAME / "tips.py").write_bytes(
        (staged["folder"] / NAME / "tips.py").read_bytes() + b"\n")
    refused = door.approve(engine, card["card_id"], card["digest"], owner)
    assert refused["kind"] == "refusal" and refused["code"] == "candidate_refused", refused
    assert _approval_rows(engine) == [] and _commit_audits(engine) == 0

    staged = _stage(tmp_path, monkeypatch, roots)
    card = door.act(engine, "add_app", {"candidate_id": staged["candidate_id"]}, owner)
    assert card["kind"] == "card", card
    (staged["folder"] / NAME / "tips.py").write_bytes(
        (staged["folder"] / NAME / "tips.py").read_bytes() + b"\n")
    record_path = roots["staged"] / staged["candidate_id"] / "erpclaw-candidate.json"
    record_data = json.loads(record_path.read_text())
    record_data["files_digest"] = admission.files_digest(staged["folder"])
    record_path.write_text(json.dumps(record_data))
    assert record_data["card"]["adds"] == staged["card"]["adds"]
    refused = door.approve(engine, card["card_id"], card["digest"], owner)
    assert refused["kind"] == "refusal" and refused["code"] == "candidate_refused", refused
    assert _approval_rows(engine) == [] and _commit_audits(engine) == 0

    staged = _stage(tmp_path, monkeypatch, roots)
    card = door.act(engine, "add_app", {"candidate_id": staged["candidate_id"]}, owner)
    assert card["kind"] == "card", card
    with engine.begin() as conn:
        disable_plugin(conn, "manufacturing")
    fresh = door.approve(engine, card["card_id"], card["digest"], owner)
    assert fresh["kind"] == "card" and fresh["replaces"] is True, fresh
    assert _approval_rows(engine) == [] and _commit_audits(engine) == 0


def _failed_check(tmp_path, monkeypatch, roots):
    """A wheel whose manifest check refuses: nothing from it can be staged."""
    source = _variant({"tier": "default"})
    members = wheel_members()
    members[f"{NAME}/__init__.py"] = source.encode()
    members = {path: content for path, content in members.items()
               if not path.startswith(f"{NAME}/migrations/")}
    wheel = build_wheel(tmp_path / "failed.whl", members.items())
    digest = Manifest(**_manifest_dict({"tier": "default"})).digest()
    statement, signature = sign_wheel(wheel, monkeypatch, manifest_digest=digest)
    folder, record = admission.check_signature(wheel, statement, signature,
                                               approved_apps=roots["approved"],
                                               staging_root=roots["staging"])
    with pytest.raises(admission.AdmissionRefused):
        admission.check_manifest(folder, record, timeout=120)
    assert admission.waiting_candidates(staged_apps=roots["staged"]) == ()
    return wheel


def test_approval_runs_nothing_until_the_next_start(engine, tmp_path, monkeypatch, runtime_login):
    """Decline and preview write nothing; Yes writes the approval and one audit; the restart route adds it off."""
    from sqlalchemy.engine import make_url

    from erpclaw_core import backup_reflect, books_update

    roots = _roots(tmp_path, monkeypatch)
    staged = _stage(tmp_path, monkeypatch, roots)
    owner = _owner(engine)

    card = door.act(engine, "add_app", {"candidate_id": staged["candidate_id"]}, owner)
    assert card["kind"] == "card", card
    declined = door.decline(engine, card["card_id"], owner)
    assert declined["kind"] == "declined", declined
    assert _approval_rows(engine) == [] and _commit_audits(engine) == 0
    assert _install_status(engine, NAME) is None and NAME not in REGISTRY.plugins

    card = door.act(engine, "add_app", {"candidate_id": staged["candidate_id"]}, owner)
    posted = door.approve(engine, card["card_id"], card["digest"], owner)
    assert posted["kind"] == "posted", posted
    rows = _approval_rows(engine)
    assert len(rows) == 1 and _commit_audits(engine) == 1
    row = rows[0]
    assert row["distribution"] == DISTRIBUTION and row["name"] == NAME and row["version"] == VERSION
    assert row["manifest_digest"] == MANIFEST_DIGEST
    assert row["files_digest"] == staged["record"].files_digest
    assert row["signature_id"] == signature_id(staged["signature"])
    assert row["approver"] == owner["name"] and row["approved_at"] is not None
    with engine.connect() as conn:
        operation_key = conn.execute(select(m.approval.c.operation_key).where(
            m.approval.c.id == card["card_id"])).scalar_one()
    assert row["card_key"] == operation_key
    assert _install_status(engine, NAME) is None and NAME not in REGISTRY.plugins
    assert NAME not in sys.modules

    again = door.approve(engine, card["card_id"], card["digest"], owner)
    assert again["kind"] == "posted" and again["text"] == posted["text"] and again["data"] == posted["data"]
    assert len(_approval_rows(engine)) == 1 and _commit_audits(engine) == 1

    backup_path = tmp_path / "backup"
    backup_reflect.backup(engine, backup_path)
    restored = [json.loads(line) for line in
                (backup_path / "tables" / "app_approval.jsonl").read_text().splitlines() if line]
    assert len(restored) == 1 and restored[0]["name"] == NAME
    assert restored[0]["files_digest"] == staged["record"].files_digest

    role = make_url(runtime_login).username
    with loading(monkeypatch, roots["approved"], engine_url(engine)) as registry:
        assert NAME in registry.plugins
        monkeypatch.setattr("erpclaw_core.plugin_switch.REGISTRY", registry)
        assert books_update.update(engine, role)["updated"] is True
        assert _install_status(engine, NAME) == "disabled"
        listed = door.act(engine, "list_plugins", {}, _owner(engine))
        assert listed["kind"] == "read", listed
        assert "Tip jar" in listed["text"]
        assert "Record tips received, thank the giver, and list the tips." in listed["text"]
        entry = next(e for e in listed["data"]["rows"] if e["name"] == NAME)
        assert entry["status"] == "off" and entry["title"] == "Tip jar"
        on_card = door.act(engine, "switch_on_plugin", {"plugin": NAME}, _owner(engine))
        assert on_card["kind"] == "card", on_card
        on = door.approve(engine, on_card["card_id"], on_card["digest"], _owner(engine))
        assert on["kind"] == "posted", on
        assert _install_status(engine, NAME) == "installed"
    assert NAME not in sys.modules


def test_the_card_always_asks_under_a_posting_limit(engine, tmp_path, monkeypatch):
    """A limit set, the card still waits for Yes and posts nothing; its no-date sentence is its own."""
    roots = _roots(tmp_path, monkeypatch)
    staged = _stage(tmp_path, monkeypatch, roots)
    owner = _owner(engine)
    limit_card = door.act(engine, "set_policy_limit", {"amount": "500.00"}, owner)
    assert limit_card["kind"] == "card", limit_card
    assert door.approve(engine, limit_card["card_id"], limit_card["digest"], owner)["kind"] == "posted"
    with engine.connect() as conn:
        postings = conn.execute(select(func.count()).select_from(m.posting)).scalar_one()

    card = door.act(engine, "add_app", {"candidate_id": staged["candidate_id"]}, owner)
    assert card["kind"] == "card" and card["approvable"] is True, card
    with engine.connect() as conn:
        assert conn.execute(select(func.count()).select_from(m.posting)).scalar_one() == postings
    assert _approval_rows(engine) == []

    outcome = approvals.propose(engine, REGISTRY.contracts["add_app"],
                                {"candidate_id": staged["candidate_id"]},
                                date_source={"not_applicable": True})
    assert outcome.status == "card", outcome.text
    lines = dict(outcome.card["lines"])
    assert lines["Date source"] == "No date applies: Adding an app posts nothing."


def test_a_person_without_install_plugins_cannot_approve(engine, tmp_path, monkeypatch):
    """Draft, approve and post are not enough; the offer needs the right and a waiting candidate."""
    roots = _roots(tmp_path, monkeypatch)
    owner = _owner(engine)
    manager = _fresh(engine, _manager(engine))
    assert "add_app" not in _tools(engine, owner)
    assert "add_app" not in _tools(engine, manager)

    staged = _stage(tmp_path, monkeypatch, roots)
    owner_tools = _tools(engine, owner)
    assert "add_app" in owner_tools
    prop = owner_tools["add_app"]["function"]["parameters"]["properties"]["candidate_id"]
    assert prop["enum"] == [staged["candidate_id"]]
    assert "add_app" not in _tools(engine, manager)

    card = door.act(engine, "add_app", {"candidate_id": staged["candidate_id"]}, manager)
    assert card["kind"] == "card" and card["approvable"] is False, card
    refused = door.approve(engine, card["card_id"], card["digest"], manager)
    assert refused["kind"] == "refusal" and refused["code"] == "forbidden", refused
    assert _approval_rows(engine) == []


def _without(plugin, slot: str):
    if slot not in plugin.slots:
        return plugin
    kept = {k: v for k, v in plugin.manifest.slots.items() if k != slot}
    return dataclasses.replace(plugin, slots={k: v for k, v in plugin.slots.items() if k != slot},
                               manifest=plugin.manifest.model_copy(update={"slots": kept}))


def _plant(monkeypatch, slot: str, name: str):
    def fill(*args):
        return None

    p = plug(name, slots={slot: fill},
             declare={"slots": {slot: SlotDecl(cardinality="one", selection="planted")}})
    Registry().fill([_without(REGISTRY.plugins[n], slot) for n in REGISTRY.order] + [p])
    monkeypatch.setitem(REGISTRY.plugins, name, p)
    monkeypatch.setattr(REGISTRY, "order", REGISTRY.order + [name])
    if slot not in REGISTRY.slots:
        monkeypatch.setitem(REGISTRY.slots, slot, {})
    monkeypatch.setitem(REGISTRY.slots[slot], name, fill)
    return p


def _offered(engine, owner) -> list[str]:
    tool = _tools(engine, owner).get("switch_on_plugin")
    if tool is None:
        return []
    return tool["function"]["parameters"]["properties"]["plugin"]["enum"]


def test_the_offer_hides_a_second_filler_of_a_one_filler_slot(engine, monkeypatch):
    """Both fillers offered while the slot is empty; with one on, the other and then the tool itself drop."""
    owner = _owner(engine)
    if _install_status(engine, "email") is None:
        with engine.begin() as conn:
            record_disabled(conn, REGISTRY.plugins["email"])
    assert "email" not in _offered(engine, owner)
    refused = door.act(engine, "switch_on_plugin", {"plugin": "email"}, owner)
    assert refused["kind"] == "refusal" and refused["code"] == "message_connector_installed", refused

    slot = "payment_link"
    with engine.begin() as conn:
        for name in sorted(plugins.enabled_plugins(conn)):
            if slot in REGISTRY.plugins[name].slots:
                disable_plugin(conn, name)
    first, second = _plant(monkeypatch, slot, "offerfirst"), _plant(monkeypatch, slot, "offersecond")
    with engine.begin() as conn:
        for p in (first, second):
            record_disabled(conn, p)
    offered = _offered(engine, owner)
    assert "offerfirst" in offered and "offersecond" in offered, offered

    card = door.act(engine, "switch_on_plugin", {"plugin": "offerfirst"}, owner)
    assert card["kind"] == "card", card
    assert door.approve(engine, card["card_id"], card["digest"], owner)["kind"] == "posted"
    offered = _offered(engine, owner)
    assert "offerfirst" not in offered and "offersecond" not in offered, offered
    refused = door.act(engine, "switch_on_plugin", {"plugin": "offersecond"}, owner)
    assert refused["kind"] == "refusal" and refused["code"] == "slot_already_filled", refused

    with engine.begin() as conn:
        conn.execute(update(m.plugin_install).values(status="installed"))
        conn.execute(update(m.plugin_install).where(
            m.plugin_install.c.name == "offersecond").values(status="disabled"))
    assert "switch_on_plugin" not in _tools(engine, owner)


def test_the_descriptions_cover_an_added_app(engine):
    """Both descriptions say in ERPClaw and still name each other's tools."""
    tools = _tools(engine, _owner(engine))
    switch_on = tools["switch_on_plugin"]["function"]["description"]
    listing = tools["list_plugins"]["function"]["description"]
    assert "in ERPClaw" in switch_on and "in ERPClaw" in listing
    assert "list_plugins" in switch_on and "switch_on_plugin" in listing


def _app(tmp_path, *, name=NAME, distribution=DISTRIBUTION, version=VERSION, title="Tip jar"):
    """A wheel of a small outside app with no tables, and the digest of its manifest."""
    manifest = _manifest_dict({"name": name, "distribution": distribution, "version": version})
    info = f"{name}-{version}.dist-info"
    members = {
        f"{name}/__init__.py": (
            "from erpclaw_core.manifest import Manifest\n"
            "from erpclaw_core.plugins import Plugin\n\n"
            f"MANIFEST = Manifest(**{manifest!r})\n"
            "PLUGIN = Plugin(manifest=MANIFEST, kind='business-module', contracts=[], slots={}, services=[], "
            f"title={title!r}, adds='Record tips.')\n").encode(),
        f"{info}/METADATA": (f"Metadata-Version: 2.1\nName: {distribution}\nVersion: {version}\n"
                             "Requires-Dist: erpclaw-core\n\n").encode(),
        f"{info}/WHEEL": b"Wheel-Version: 1.0\nRoot-Is-Purelib: true\nTag: py3-none-any\n\n",
        f"{info}/entry_points.txt": f"[erpclaw.plugins]\n{name} = {name}:PLUGIN\n".encode(),
    }
    members[f"{info}/RECORD"] = "".join(f"{path},,\n" for path in sorted(members)).encode()
    wheel = build_wheel(tmp_path / f"app-{next(_WHEELS)}.whl", members.items())
    return wheel, Manifest(**manifest).digest()


def _checked(engine, tmp_path, monkeypatch, roots, private, **app):
    """The wheel check and the manifest check, beside what these books have approved."""
    wheel, digest = _app(tmp_path, **app)
    identity = {key: app[key] for key in ("name", "distribution", "version") if key in app}
    statement, signature = sign(private, admission.inspect_wheel(wheel).files_digest, manifest_digest=digest,
                                **identity)
    folder, record = admission.check_signature(wheel, statement, signature, approved_apps=roots["approved"],
                                               staging_root=roots["staging"])
    with monkeypatch.context() as mp:
        mp.setenv("ERPCLAW_DATABASE_URL", engine_url(engine))
        card = admission.check_manifest(folder, record, timeout=120)
    return folder, record, card, statement, signature


def _staged(engine, tmp_path, monkeypatch, roots, private, **app) -> str:
    folder, record, card, statement, signature = _checked(engine, tmp_path, monkeypatch, roots, private, **app)
    return admission.stage_candidate(folder, record, card, statement=statement, signature=signature,
                                     staged_apps=roots["staged"], trial=passed_trial(record))


def _approve(engine, candidate_id: str) -> dict:
    owner = _owner(engine)
    card = door.act(engine, "add_app", {"candidate_id": candidate_id}, owner)
    assert card["kind"] == "card", card
    posted = door.approve(engine, card["card_id"], card["digest"], owner)
    assert posted["kind"] == "posted", posted
    return posted


def _recorded_version(engine, tmp_path, monkeypatch, roots, private, version: str, status: str) -> None:
    """These books approved this version and record it, on or off."""
    wheel, digest = _app(tmp_path, version=version)
    inspected = admission.inspect_wheel(wheel)
    statement, signature = sign(private, inspected.files_digest, version=version, manifest_digest=digest)
    admission.unpack_approved(inspected, statement, signature, approved_apps=roots["approved"])
    fields = dict(distribution=DISTRIBUTION, name=NAME, version=version, manifest_digest=digest,
                  files_digest=inspected.files_digest, signature_id=signature_id(signature), approver="Test Owner",
                  approved_at=datetime.now(timezone.utc), card_key=str(uuid.uuid4()))
    plant_approval(engine, fields)
    install_row(engine, fields, status=status)


@pytest.mark.parametrize("status, stays", [
    ("installed", "The app is on now and stays on, with no new switch-on card."),
    ("disabled", "The app is off now and stays off; its own switch-on card turns it on."),
])
def test_a_new_version_says_it_replaces_the_old_one(engine, tmp_path, monkeypatch, runtime_login, status, stays):
    """The card names the version replaced and whether the app stays on, and the update does just that."""
    from sqlalchemy.engine import make_url

    from erpclaw_core import books_update

    roots, private = _roots(tmp_path, monkeypatch), trust_key(monkeypatch)
    _recorded_version(engine, tmp_path, monkeypatch, roots, private, "1.2.0", status)
    candidate_id = _staged(engine, tmp_path, monkeypatch, roots, private, version="1.10.0")

    card = door.act(engine, "add_app", {"candidate_id": candidate_id}, _owner(engine))
    assert card["kind"] == "card", card
    rows = {row["label"]: row["value"] for row in card["rows"]}
    assert rows["Your books"] == ("Nothing changes now. When ERPClaw starts again and the owner update runs, "
                                  f"version 1.10.0 replaces version 1.2.0. {stays}")
    posted = door.approve(engine, card["card_id"], card["digest"], _owner(engine))
    assert posted["kind"] == "posted", posted
    assert posted["data"]["status"] == ("on" if status == "installed" else "off")
    assert "replaces version 1.2.0" in posted["text"] and "switched off" not in posted["text"]

    with loading(monkeypatch, roots["approved"], engine_url(engine)) as registry:
        assert registry.plugins[NAME].version == "1.10.0"
        assert books_update.update(engine, make_url(runtime_login).username)["updated"] is True
    with engine.connect() as conn:
        row = conn.execute(select(m.plugin_install).where(m.plugin_install.c.name == NAME)).mappings().one()
    assert (row["version"], row["status"]) == ("1.10.0", status)


def test_an_older_version_is_refused(engine, tmp_path, monkeypatch):
    """The newest approved version is what loads, so an older one would add nothing."""
    roots, private = _roots(tmp_path, monkeypatch), trust_key(monkeypatch)
    older = _staged(engine, tmp_path, monkeypatch, roots, private, version="1.2.0")
    card = door.act(engine, "add_app", {"candidate_id": older}, _owner(engine))
    assert card["kind"] == "card", card
    _recorded_version(engine, tmp_path, monkeypatch, roots, private, "1.10.0", "installed")

    for refused in (door.act(engine, "add_app", {"candidate_id": older}, _owner(engine)),
                    door.approve(engine, card["card_id"], card["digest"], _owner(engine))):
        assert (refused["kind"], refused["code"]) == ("refusal", "app_version_older"), refused
        assert "Tip jar 1.10.0" in refused["text"]
    assert len(_approval_rows(engine)) == 1 and _commit_audits(engine) == 0


def test_a_second_app_that_clashes_with_an_approved_one_gets_no_approval(engine, tmp_path, monkeypatch):
    """Two apps of one title would stop the next start. The check sees the approved apps of these books, and a
    candidate checked before another approval is refused until it is checked again."""
    roots, private = _roots(tmp_path, monkeypatch), trust_key(monkeypatch)
    box = {"name": "tip_box", "distribution": "tip-box", "title": "TIP  Jar"}
    first = _staged(engine, tmp_path, monkeypatch, roots, private)
    second = _staged(engine, tmp_path, monkeypatch, roots, private, **box)
    early = door.act(engine, "add_app", {"candidate_id": second}, _owner(engine))
    assert early["kind"] == "card", early
    _approve(engine, first)

    for refused in (door.act(engine, "add_app", {"candidate_id": second}, _owner(engine)),
                    door.approve(engine, early["card_id"], early["digest"], _owner(engine))):
        assert (refused["kind"], refused["code"]) == ("refusal", "candidate_refused"), refused
        assert "approved for these books after" in refused["text"]
    assert len(_approval_rows(engine)) == 1 and _commit_audits(engine) == 1
    with pytest.raises(admission.AdmissionRefused, match="name or title matches") as clash:
        _checked(engine, tmp_path, monkeypatch, roots, private, **box)
    assert "tip_jar" in str(clash.value) and "tip_box" in str(clash.value)

    # An app that does not clash is checked beside the approved one, is added, and both load at the next start.
    third = _staged(engine, tmp_path, monkeypatch, roots, private, name="tip_log", distribution="tip-log",
                    title="Tip log")
    _approve(engine, third)
    with loading(monkeypatch, roots["approved"], engine_url(engine)) as registry:
        assert {NAME, "tip_log"} <= set(registry.plugins)


def test_the_check_refuses_when_the_approved_apps_cannot_be_read(engine, tmp_path, monkeypatch):
    """With approved apps on disk and no books to say which, nothing is checked as if there were none."""
    roots, private = _roots(tmp_path, monkeypatch), trust_key(monkeypatch)
    _recorded_version(engine, tmp_path, monkeypatch, roots, private, "1.2.0", "installed")
    wheel, digest = _app(tmp_path, name="tip_log", distribution="tip-log")
    statement, signature = sign(private, admission.inspect_wheel(wheel).files_digest, name="tip_log",
                                distribution="tip-log", manifest_digest=digest)
    folder, record = admission.check_signature(wheel, statement, signature, approved_apps=roots["approved"],
                                               staging_root=roots["staging"])
    with pytest.raises(admission.AdmissionRefused, match="cannot be read"):
        admission.check_manifest(folder, record, timeout=120)


def test_a_candidate_without_a_passed_trial_is_refused(engine, tmp_path, monkeypatch):
    """No trial, a trial of other files, a record without one and a failed one: no card and no approval."""
    roots = _roots(tmp_path, monkeypatch)
    staged = _stage(tmp_path, monkeypatch, roots)
    record, owner = staged["record"], _owner(engine)
    other = dataclasses.replace(passed_trial(record), candidate_files_digest="0" * 64)
    for trial in (None, other):
        with pytest.raises(admission.AdmissionRefused, match="passed trial"):
            admission.stage_candidate(staged["folder"], record, staged["card"], statement=staged["statement"],
                                      signature=staged["signature"], staged_apps=roots["staged"], trial=trial)

    path = roots["staged"] / staged["candidate_id"] / "erpclaw-candidate.json"
    body = json.loads(path.read_text())
    failed = [{key: value for key, value in body.items() if key != "trial"},
              body | {"trial": body["trial"] | {"passed": False}}]
    for changed in failed:
        path.write_text(json.dumps(body))
        card = door.act(engine, "add_app", {"candidate_id": staged["candidate_id"]}, owner)
        assert card["kind"] == "card", card
        path.write_text(json.dumps(changed))
        for refused in (door.act(engine, "add_app", {"candidate_id": staged["candidate_id"]}, owner),
                        door.approve(engine, card["card_id"], card["digest"], owner)):
            assert (refused["kind"], refused["code"]) == ("refusal", "candidate_refused"), refused
            assert "no passed trial" in refused["text"]
    assert _approval_rows(engine) == [] and _commit_audits(engine) == 0


def test_the_checked_candidate_is_tried_and_then_staged(engine, tmp_path, monkeypatch):
    """The whole route a command takes: both checks, the candidate loaded as a child loads it, its trial on a
    copy of a backup, and the staging that trial allows."""
    from erpclaw_core import admission_child, backup as bk, backup_reflect, restore_upgrade

    roots = _roots(tmp_path, monkeypatch)
    backup_reflect.backup(engine, tmp_path / "backup")
    wheel = build_wheel(tmp_path / "whole.whl")
    statement, signature = sign_wheel(wheel, monkeypatch)
    folder, record = admission.check_signature(wheel, statement, signature, approved_apps=roots["approved"],
                                               staging_root=roots["staging"])
    card = admission.check_manifest(folder, record, timeout=120)
    request = admission.candidate_request(folder, record)
    target = bk.NewPostgresDatabase(engine_url(engine), f"tried_{uuid.uuid4().hex[:8]}_test")
    with monkeypatch.context() as mp:  # this process stands in for the child that runs the trial
        mp.setattr(plugins, "REGISTRY", Registry())
        mp.setattr(plugins, "_loaded", False)
        mp.setattr(sys, "dont_write_bytecode", False)
        try:
            admission_child.load_candidate_set(request)
            result = restore_upgrade.trial(tmp_path / "backup", target, candidate=record, timeout_seconds=300)
        finally:
            _cleanup_modules(folder)
    assert result.installs[NAME] == "disabled" and NAME in result.migrated.plugins
    assert admission.files_digest(folder) == record.files_digest
    candidate_id = admission.stage_candidate(folder, record, card, statement=statement, signature=signature,
                                             staged_apps=roots["staged"], trial=result)
    shown = door.act(engine, "add_app", {"candidate_id": candidate_id}, _owner(engine))
    assert shown["kind"] == "card", shown


def test_the_store_build_shows_no_add_card(engine, tmp_path, monkeypatch):
    """The Store build never loads an outside app, so a staged one gets no card, no approval and no offer."""
    from erpclaw_core.manifest import BuildRecord, build_record

    roots = _roots(tmp_path, monkeypatch)
    staged, owner = _stage(tmp_path, monkeypatch, roots), _owner(engine)
    card = door.act(engine, "add_app", {"candidate_id": staged["candidate_id"]}, owner)
    assert card["kind"] == "card", card
    monkeypatch.setattr("erpclaw_core.manifest._build_record",
                        BuildRecord(store_build=True, bundled=build_record().bundled))
    for refused in (door.act(engine, "add_app", {"candidate_id": staged["candidate_id"]}, owner),
                    door.approve(engine, card["card_id"], card["digest"], owner)):
        assert (refused["kind"], refused["code"]) == ("refusal", "candidate_refused"), refused
        assert admission.STORE_BUILD_WORDS in refused["text"], refused
    assert admission.waiting_candidates(staged_apps=roots["staged"]) == ()
    assert _approval_rows(engine) == [] and _commit_audits(engine) == 0
