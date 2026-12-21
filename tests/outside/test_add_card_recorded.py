"""The add card reads what these books record, and an approved app is not offered again."""
from __future__ import annotations

import sys
import uuid
from datetime import datetime, timezone
from itertools import count
from pathlib import Path

import pytest
from sqlalchemy import update

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "admission"))

from approved import engine_url, install_row, plant_approval
from wheels import DISTRIBUTION, NAME, build_wheel, passed_trial, sign, trust_key

from erpclaw_core import admission, door, models as m
from erpclaw_core.app_signature import signature_id
from erpclaw_core.manifest import Manifest

pytestmark = pytest.mark.postgres_only(reason="outside apps")

_WHEELS = count()
OWN = "tips.example.com"
MINE = "shop.example.com"
TO_NAME = "a host you name on its switch-on card"


def _app(tmp_path, *, name=NAME, distribution=DISTRIBUTION, version="1.10.0", title="Tip jar", person_host=False):
    """A wheel of a small outside app and the digest of its manifest."""
    manifest = {
        "name": name, "version": version, "publisher": "Example Author", "distribution": distribution,
        "licence": "MIT",
        "source": {"repository": "https://example.com/example-author/tip-jar", "commit": f"tip-jar-{version}"},
        "engine": ">=0.0.2", "after_core_revision": "0039", "depends": {}, "conflicts": [],
        "owned_tables": [], "contracts": {}, "calls": [], "slots": {}, "voucher_types": [],
        "capabilities": {"network": [OWN] if person_host else [], "files": []}, "metrics": [],
        "plugin_contract": "plugin/6", "tier": "optional", "person_host": person_host,
    }
    kind = "connector" if person_host else "business-module"
    info = f"{name}-{version}.dist-info"
    members = {
        f"{name}/__init__.py": (
            "from erpclaw_core.manifest import Manifest\n"
            "from erpclaw_core.plugins import Plugin\n\n"
            f"MANIFEST = Manifest(**{manifest!r})\n"
            f"PLUGIN = Plugin(manifest=MANIFEST, kind={kind!r}, contracts=[], slots={{}}, services=[], "
            f"title={title!r}, adds='Record tips.', sends='Tips.')\n").encode(),
        f"{info}/METADATA": (f"Metadata-Version: 2.1\nName: {distribution}\nVersion: {version}\n"
                             "Requires-Dist: erpclaw-core\n\n").encode(),
        f"{info}/WHEEL": b"Wheel-Version: 1.0\nRoot-Is-Purelib: true\nTag: py3-none-any\n\n",
        f"{info}/entry_points.txt": f"[erpclaw.plugins]\n{name} = {name}:PLUGIN\n".encode(),
    }
    members[f"{info}/RECORD"] = "".join(f"{path},,\n" for path in sorted(members)).encode()
    wheel = build_wheel(tmp_path / f"app-{next(_WHEELS)}.whl", members.items())
    return wheel, Manifest(**manifest).digest()


def _roots(tmp_path, monkeypatch) -> dict:
    roots = {key: tmp_path / key for key in ("staged", "approved", "staging")}
    for folder in roots.values():
        folder.mkdir(parents=True, exist_ok=True)
    monkeypatch.setenv("ERPCLAW_STAGED_APPS", str(roots["staged"]))
    monkeypatch.setenv("ERPCLAW_APPROVED_APPS", str(roots["approved"]))
    return roots


def _staged(engine, tmp_path, monkeypatch, roots, private, **app) -> str:
    wheel, digest = _app(tmp_path, **app)
    identity = {key: app[key] for key in ("name", "distribution", "version") if key in app}
    identity.setdefault("version", "1.10.0")
    statement, signature = sign(private, admission.inspect_wheel(wheel).files_digest, manifest_digest=digest,
                                **identity)
    folder, record = admission.check_signature(wheel, statement, signature, approved_apps=roots["approved"],
                                               staging_root=roots["staging"])
    with monkeypatch.context() as mp:
        mp.setenv("ERPCLAW_DATABASE_URL", engine_url(engine))
        card = admission.check_manifest(folder, record, timeout=120)
    return admission.stage_candidate(folder, record, card, statement=statement, signature=signature,
                                     staged_apps=roots["staged"], trial=passed_trial(record))


def _recorded(engine, tmp_path, roots, private, *, status: str, host: str | None, person_host: bool = True):
    """These books approved version 1.2.0 and record it, with the host the person named."""
    wheel, digest = _app(tmp_path, version="1.2.0", person_host=person_host)
    inspected = admission.inspect_wheel(wheel)
    statement, signature = sign(private, inspected.files_digest, version="1.2.0", manifest_digest=digest)
    admission.unpack_approved(inspected, statement, signature, approved_apps=roots["approved"])
    fields = dict(distribution=DISTRIBUTION, name=NAME, version="1.2.0", manifest_digest=digest,
                  files_digest=inspected.files_digest, signature_id=signature_id(signature), approver="Test Owner",
                  approved_at=datetime.now(timezone.utc), card_key=str(uuid.uuid4()))
    plant_approval(engine, fields)
    install_row(engine, fields, status=status)
    _name_host(engine, host)


def _name_host(engine, host: str | None) -> None:
    with engine.begin() as conn:
        conn.execute(update(m.plugin_install).where(m.plugin_install.c.name == NAME).values(person_host=host))


def _card(engine, candidate_id: str) -> dict:
    card = door.act(engine, "add_app", {"candidate_id": candidate_id}, door.person(engine))
    assert card["kind"] == "card", card
    return card


def _connects(card: dict) -> str:
    return {row["label"]: row["value"] for row in card["rows"]}["Connects to"]


@pytest.mark.parametrize("status, host, expected", [
    ("installed", MINE, f"{OWN}, {MINE}, the host you named"),
    ("disabled", MINE, f"{OWN}, {MINE}, the host you named"),
    ("disabled", None, f"{OWN}, {TO_NAME}"),
    ("installed", None, f"{OWN}, a host of your own, which you name by switching the app off and on again"),
])
def test_a_new_version_shows_the_host_these_books_record(engine, tmp_path, monkeypatch, status, host, expected):
    roots, private = _roots(tmp_path, monkeypatch), trust_key(monkeypatch)
    _recorded(engine, tmp_path, roots, private, status=status, host=host, person_host=host is not None
              or status == "disabled")
    candidate = _staged(engine, tmp_path, monkeypatch, roots, private, person_host=True)
    assert _connects(_card(engine, candidate)) == expected


def test_a_new_app_still_says_the_host_is_named_later(engine, tmp_path, monkeypatch):
    roots, private = _roots(tmp_path, monkeypatch), trust_key(monkeypatch)
    candidate = _staged(engine, tmp_path, monkeypatch, roots, private, person_host=True)
    assert _connects(_card(engine, candidate)) == f"{OWN}, {TO_NAME}"


def test_a_host_changed_after_the_card_asks_for_a_new_card(engine, tmp_path, monkeypatch):
    roots, private = _roots(tmp_path, monkeypatch), trust_key(monkeypatch)
    _recorded(engine, tmp_path, roots, private, status="installed", host=MINE)
    candidate = _staged(engine, tmp_path, monkeypatch, roots, private, person_host=True)
    card = _card(engine, candidate)
    _name_host(engine, "other.example.com")
    answer = door.approve(engine, card["card_id"], card["digest"], door.person(engine))
    assert answer["kind"] == "card", answer
    assert "other.example.com" in _connects(answer)


def _offered(engine) -> list[str]:
    tools = {tool["function"]["name"]: tool for tool in door.tools(engine, door.person(engine))}
    if "add_app" not in tools:
        return []
    return tools["add_app"]["function"]["parameters"]["properties"]["candidate_id"]["enum"]


def _approve(engine, candidate_id: str) -> None:
    card = _card(engine, candidate_id)
    posted = door.approve(engine, card["card_id"], card["digest"], door.person(engine))
    assert posted["kind"] == "posted", posted


def test_an_approved_candidate_is_not_offered_again(engine, tmp_path, monkeypatch):
    roots, private = _roots(tmp_path, monkeypatch), trust_key(monkeypatch)
    older = _staged(engine, tmp_path, monkeypatch, roots, private, version="1.2.0")
    first = _staged(engine, tmp_path, monkeypatch, roots, private)
    twin = _staged(engine, tmp_path, monkeypatch, roots, private)
    assert sorted(_offered(engine)) == sorted([older, first, twin])

    _approve(engine, first)
    assert _offered(engine) == []  # the approved one, its twin and the older version

    log = _staged(engine, tmp_path, monkeypatch, roots, private, name="tip_log", distribution="tip-log",
                  title="Tip log")
    assert _offered(engine) == [log]


def test_an_app_that_must_be_checked_again_stays_offered_for_its_words(engine, tmp_path, monkeypatch):
    roots, private = _roots(tmp_path, monkeypatch), trust_key(monkeypatch)
    log = _staged(engine, tmp_path, monkeypatch, roots, private, name="tip_log", distribution="tip-log",
                  title="Tip log")
    jar = _staged(engine, tmp_path, monkeypatch, roots, private)
    _approve(engine, jar)
    assert _offered(engine) == [log]
    refused = door.act(engine, "add_app", {"candidate_id": log}, door.person(engine))
    assert refused["kind"] == "refusal", refused
    assert "Check Tip log again before adding it." in refused["text"], refused


def test_an_approved_app_is_not_offered_after_a_later_approval(engine, tmp_path, monkeypatch):
    """The later app sorts before it, so its approval is read first; the approved one is still left off the list."""
    roots, private = _roots(tmp_path, monkeypatch), trust_key(monkeypatch)
    jar = _staged(engine, tmp_path, monkeypatch, roots, private)
    _approve(engine, jar)
    log = _staged(engine, tmp_path, monkeypatch, roots, private, name="abc_log", distribution="abc-log",
                  title="Abc log")
    _approve(engine, log)
    assert _offered(engine) == []
