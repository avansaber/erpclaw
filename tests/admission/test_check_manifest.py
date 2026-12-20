"""Check an outside app's manifest in a separate process, beside the installed apps.

The wheel is staged by the signing check first. The manifest check then loads the
staged candidate only in a child process, together with every bundled app, and
returns the card data or the loader's refusal words. The parent process never
imports the candidate.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import time
from itertools import count

import pytest

from erpclaw_core.manifest import Manifest
from wheels import DISTRIBUTION, NAME, VERSION, build_wheel, sign_wheel, wheel_members

_WHEELS = count()
_TIMEOUT = 120


@pytest.fixture
def locations(tmp_path):
    staging = tmp_path / "staging"
    staging.mkdir()
    approved = tmp_path / "approved"
    approved.mkdir()
    return {"approved_apps": approved, "staging_root": staging}


def _after_revision() -> str:
    from erpclaw_core.migrate import core_revisions

    revisions = core_revisions()
    return "0039" if "0039" in revisions else sorted(revisions)[0]


def _stage(tmp_path, monkeypatch, locations, source=None, *, manifest_over=None, **statement_fields):
    """Stage one outside wheel through the signing check; source replaces the package entry file."""
    from erpclaw_core.admission import check_signature

    members = wheel_members()
    if source is not None:
        members[f"{NAME}/__init__.py"] = source.encode()
        # A variant declares no tables of its own, so the example's migration branch goes too.
        members = {path: content for path, content in members.items()
                   if not path.startswith(f"{NAME}/migrations/")}
    wheel = build_wheel(tmp_path / f"outside-{next(_WHEELS)}.whl", members.items())
    if manifest_over is not None:  # a variant is signed with its own manifest's digest
        statement_fields.setdefault("manifest_digest", Manifest(**_manifest(manifest_over)).digest())
    statement, signature = sign_wheel(wheel, monkeypatch, **statement_fields)
    return check_signature(wheel, statement, signature, **locations)


def _manifest(over=None) -> dict:
    """A minimal outside app's manifest, with the fields given."""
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


def _variant(manifest_over=None, objects="", plugin_over=None, adds="Record tips.", adds_code=None, title="Tip jar"):
    """The source of a minimal outside app: the manifest fields given, plus the given object code."""
    manifest = _manifest(manifest_over)
    plugin = {"kind": "business-module", "contracts": "[]", "slots": "{}", "services": "[]", "sends": ""}
    plugin.update(plugin_over or {})
    adds_text = adds_code if adds_code is not None else repr(adds)
    return (
        "from pydantic import Field\n"
        "from erpclaw_core.contracts import Contract, Input, Result, Service, ServiceModel, WriteContract\n"
        "from erpclaw_core.manifest import Manifest\n"
        "from erpclaw_core.plugins import Plugin\n\n"
        "class _In(Input):\n    pass\n\n"
        "def _run(ctx, inp):\n    return Result('ok')\n\n"
        "def _fill(ctx):\n    return None\n\n"
        + objects
        + f"MANIFEST = Manifest(**{manifest!r})\n"
        + f"PLUGIN = Plugin(manifest=MANIFEST, kind={plugin['kind']!r}, contracts={plugin['contracts']}, "
          f"slots={plugin['slots']}, services={plugin['services']}, title={title!r}, "
          f"adds={adds_text}, sends={plugin['sends']!r})\n"
    )


def _targets() -> dict:
    """One declaration of each kind from a bundled app, for the clashes below."""
    from erpclaw_core import plugins

    plugins.load_plugins()
    from erpclaw_core.plugins import SLOTS

    found: dict = {}
    declared_planned: set[str] = set()

    def take(key, value):
        if value is not None:
            found.setdefault(key, value)

    for name in plugins.REGISTRY.order:
        if name == "core":
            continue
        m = plugins.REGISTRY.plugins[name].manifest
        take("series", (name, m.series[0]) if m.series else None)
        take("area", (name, m.areas[0].key) if m.areas else None)
        take("table", (name, m.owned_tables[0]) if m.owned_tables else None)
        take("voucher", (name, m.voucher_types[0]) if m.voucher_types else None)
        take("contract", (name, next(iter(m.contracts))) if m.contracts else None)
        take("document", (name, m.documents[0].kind, m.documents[0].series) if m.documents else None)
        declared_planned.update(m.planned_areas)
        for slot in m.slots:
            if SLOTS.get(slot) == "one":
                take("filler", (slot, name))
    from erpclaw_core.catalogue import _planned

    # A planned area no bundled app declares: the variant may carry it in its card data.
    take("planned", next((entry["id"] for entry in _planned() if entry["id"] not in declared_planned), None))
    return found


def _capture_popen(monkeypatch) -> list:
    """Record each child process the launcher starts, through the real subprocess call."""
    real = subprocess.Popen
    calls = []

    def capturing(*args, **kwargs):
        proc = real(*args, **kwargs)
        calls.append({"args": args, "kwargs": kwargs, "proc": proc})
        return proc

    monkeypatch.setattr(subprocess, "Popen", capturing)
    return calls


def _check(staging, record):
    from erpclaw_core.admission import check_manifest

    return check_manifest(staging, record, timeout=_TIMEOUT)


def test_a_clashing_series_area_or_table_is_refused(tmp_path, monkeypatch, locations):
    """Each clash with an installed app refuses with the loader's own words."""
    from erpclaw_core.admission import AdmissionRefused, check_manifest

    targets = _targets()
    series_owner, series = targets["series"]
    area_owner, area = targets["area"]
    table_owner, table = targets["table"]
    voucher_owner, voucher = targets["voucher"]
    contract_owner, contract_name = targets["contract"]
    document_owner, document_kind, document_series = targets["document"]

    contract_objects = f"_READ = Contract({contract_name!r}, 'tip_jar', 'read', 'List things.', _In, run=_run)\n"
    document_objects = (
        "class _DocIn(ServiceModel):\n    pass\n\n"
        "class _DocOut(ServiceModel):\n    kind: str\n\n"
        "def _doc(ctx, inp):\n    return _DocOut(kind='x')\n\n"
        "_DOC = Service('clash_doc_model', 'read', _DocIn, _DocOut, _doc)\n"
    )
    cases = [
        ({"series": [series]}, "", {}, "series", series, series_owner),
        ({"areas": [{"key": area, "words": "tips", "place": 1}]}, "", {}, "area", area, area_owner),
        ({"owned_tables": [table]}, "", {}, "table", table, table_owner),
        ({"voucher_types": [voucher]}, "", {}, "voucher type", voucher, voucher_owner),
        ({"contracts": {contract_name: "read"}}, contract_objects, {"contracts": "[_READ]"},
         "contract", contract_name, contract_owner),
        ({"documents": [{"kind": document_kind, "series": document_series, "model": "clash_doc_model"}],
          "services": [{"name": "clash_doc_model", "effect": "read"}]}, document_objects,
         {"services": "[_DOC]"}, "document kind", document_kind, document_owner),
    ]
    for manifest_over, objects, plugin_over, what, value, owner in cases:
        staging, record = _stage(tmp_path, monkeypatch, locations,
                                 source=_variant(manifest_over, objects, plugin_over), manifest_over=manifest_over)
        with pytest.raises(AdmissionRefused) as raised:
            check_manifest(staging, record, timeout=_TIMEOUT)
        assert str(raised.value) == (
            f"app {NAME}: {what} {value} is already declared by {owner}. Each {what} has one owner."
        )


def test_an_unknown_slot_is_refused(tmp_path, monkeypatch, locations):
    """A declared slot core does not define refuses with the loader's own words."""
    from erpclaw_core.admission import AdmissionRefused, check_manifest
    from erpclaw_core.plugins import SLOTS

    source = _variant(
        {"slots": {"mystery_slot": {"cardinality": "one", "selection": "planted"}}},
        plugin_over={"slots": "{'mystery_slot': _fill}"},
    )
    staging, record = _stage(tmp_path, monkeypatch, locations, source=source,
                             manifest_over={"slots": {"mystery_slot": {"cardinality": "one", "selection": "planted"}}})
    with pytest.raises(AdmissionRefused) as raised:
        check_manifest(staging, record, timeout=_TIMEOUT)
    assert str(raised.value) == (
        f"app {NAME}: fills unknown slot mystery_slot. Core's slots are {', '.join(SLOTS)}."
    )


def test_a_second_filler_loads_and_the_card_data_names_the_slot(tmp_path, monkeypatch, locations):
    """Two fillers of one one-filler slot load together; the card data names the slot."""
    from erpclaw_core.plugins import SLOTS

    slot, owner = _targets()["filler"]
    assert SLOTS[slot] == "one" and owner != NAME
    source = _variant(
        {"slots": {slot: {"cardinality": "one", "selection": "planted"}}},
        plugin_over={"slots": f"{{'{slot}': _fill}}"},
    )
    staging, record = _stage(tmp_path, monkeypatch, locations, source=source,
                             manifest_over={"slots": {slot: {"cardinality": "one", "selection": "planted"}}})
    card = _check(staging, record)
    assert card["slots"] == [slot]


def test_a_candidate_that_hangs_is_killed(tmp_path, monkeypatch, locations):
    """A candidate whose import never returns is killed at the limit; the refusal names it."""
    from erpclaw_core.admission import AdmissionRefused, check_manifest

    calls = _capture_popen(monkeypatch)
    staging, record = _stage(tmp_path, monkeypatch, locations, source="while True:\n    pass\n")
    started = time.monotonic()
    with pytest.raises(AdmissionRefused, match="timed out after 5 seconds"):
        check_manifest(staging, record, timeout=5)
    assert time.monotonic() - started < 30
    assert calls and calls[-1]["proc"].poll() is not None

    staging, record = _stage(tmp_path, monkeypatch, locations, source="import os\nos._exit(3)\n")
    with pytest.raises(AdmissionRefused, match="without a valid reply"):
        check_manifest(staging, record, timeout=_TIMEOUT)
    assert calls[-1]["proc"].poll() == 3


def test_the_card_data_matches_the_manifest(tmp_path, monkeypatch, locations):
    """The whole reply carries the loaded app's and its manifest's declarations."""
    staging, record = _stage(tmp_path, monkeypatch, locations)
    assert _check(staging, record) == {
        "name": NAME, "title": "Tip jar", "version": VERSION,
        "adds": "Record tips received, thank the giver, and list the tips.", "sends": "",
        "publisher": "Example Author", "distribution": DISTRIBUTION,
        "network_hosts": [], "key_names": [], "slots": [], "setup_action": None,
        "tier": "optional", "person_host": False, "key_header": "Authorization", "planned_areas": [],
    }

    planned = _targets()["planned"]
    objects = (
        "class _SetupIn(Input):\n"
        "    label: str = Field(max_length=50, description='A label for the set-up.')\n"
        "    def takes_no_date(self, ctx):\n        return True\n\n"
        "def _preview(ctx, inp):\n    return None\n\n"
        "def _commit(ctx, inp, key):\n    return None\n\n"
        "def _find(ctx, key):\n    return None\n\n"
        "def _read_set(ctx, inp):\n    return []\n\n"
        "_SETUP = WriteContract('tip_jar_set_up', 'tip_jar', 'write', 'Set up the tip jar.', _SetupIn,\n"
        "                       preview=_preview, commit=_commit, find_by_operation_key=_find,\n"
        "                       read_set=_read_set, moves_money=False,\n"
        "                       no_date_reason={'en': 'setting up posts nothing.'})\n"
    )
    declared = {
        "contracts": {"tip_jar_set_up": "write"}, "setup_action": "tip_jar_set_up",
        "capabilities": {"network": ["tips.example.com"], "files": []},
        "key_names": ["tip_key"], "key_header": "X-Tip-Key", "person_host": True,
        "planned_areas": [planned],
        "slots": {"sync_items": {"cardinality": "many", "selection": "planted"}},
    }
    source = _variant(
        declared,
        objects,
        {"kind": "connector", "contracts": "[_SETUP]", "slots": "{'sync_items': _fill}",
         "sends": "Sends a thank-you note."},
        adds="Record tips from elsewhere.",
    )
    staging, record = _stage(tmp_path, monkeypatch, locations, source=source, manifest_over=declared)
    assert _check(staging, record) == {
        "name": NAME, "title": "Tip jar", "version": VERSION,
        "adds": "Record tips from elsewhere.", "sends": "Sends a thank-you note.",
        "publisher": "Example Author", "distribution": DISTRIBUTION,
        "network_hosts": ["tips.example.com"], "key_names": ["tip_key"], "slots": ["sync_items"],
        "setup_action": "tip_jar_set_up", "tier": "optional", "person_host": True,
        "key_header": "X-Tip-Key", "planned_areas": [planned],
    }


def test_it_runs_only_after_check_1(tmp_path, monkeypatch, locations):
    """No record, a wrong record or a refused wheel never starts the child or imports the candidate."""
    from erpclaw_core import plugins
    from erpclaw_core.admission import AdmissionRefused, check_manifest, check_signature

    plugins.load_plugins()
    calls = _capture_popen(monkeypatch)
    staging, record = _stage(tmp_path, monkeypatch, locations)
    other_staging, other_record = _stage(tmp_path, monkeypatch, locations,
                                         source=_variant(adds="Other tips."), manifest_over={})

    for bad_record in (None, "a record", 42):
        with pytest.raises(AdmissionRefused, match="signing record"):
            check_manifest(staging, bad_record)
    with pytest.raises(AdmissionRefused, match="does not match the signing record"):
        check_manifest(other_staging, record)
    with pytest.raises(AdmissionRefused, match="does not match the signing record"):
        check_manifest(staging, other_record)
    assert calls == []
    assert NAME not in sys.modules

    wheel = build_wheel(tmp_path / "refused.whl")
    statement, signature = sign_wheel(wheel, monkeypatch)
    with pytest.raises(AdmissionRefused):
        check_signature(wheel, statement, b"\x00" * 64, **locations)
    assert calls == []

    before_order = tuple(plugins.REGISTRY.order)
    before_path = list(sys.path)
    card = _check(staging, record)
    assert card["name"] == NAME
    assert tuple(plugins.REGISTRY.order) == before_order
    assert sys.path == before_path
    assert NAME not in sys.modules
    assert len(calls) == 1


def test_the_child_has_no_keys_and_no_books_address(tmp_path, monkeypatch, locations):
    """Planted settings never reach the child: it sees no such names, no inherited pipe and no given keys."""
    from erpclaw_core import connector_keys
    from erpclaw_core.secrets import validate_secret_value

    objects = (
        "import os as _os\nimport stat as _stat\n"
        "from erpclaw_core import connector_keys as _connector_keys\n"
        "_env_names = sorted(k for k in _os.environ if k.startswith('ERPCLAW_'))\n"
        "_fifo_fds = []\n"
        "for _fd in range(3, 64):\n"
        "    try:\n"
        "        if _stat.S_ISFIFO(_os.fstat(_fd).st_mode):\n"
        "            _fifo_fds.append(_fd)\n"
        "    except OSError:\n        pass\n"
        "_OBSERVED = f\"env={','.join(_env_names)} fifo={_fifo_fds} "
        "given={sorted(_connector_keys.given('tip_jar'))}\"\n"
    )
    declared = {"capabilities": {"network": ["tips.example.com"], "files": []}, "key_names": ["tip_key"]}
    source = _variant(
        declared,
        objects,
        {"kind": "connector"},
        adds_code="_OBSERVED",
    )
    staging, record = _stage(tmp_path, monkeypatch, locations, source=source, manifest_over=declared)

    calls = _capture_popen(monkeypatch)
    book_secret = "planted-books-password-123"
    monkeypatch.setenv("ERPCLAW_DATABASE_URL", f"postgresql://runtime:{book_secret}@127.0.0.1/books")
    monkeypatch.setenv("ERPCLAW_PG_TEST_URL", f"postgresql://runtime:{book_secret}@127.0.0.1/books_test")
    monkeypatch.setenv("ERPCLAW_CONNECTOR_KEYS_FD", "7")
    monkeypatch.setenv("PYTHONPATH", "/planted/path")
    pipe_read, pipe_write = os.pipe()
    os.set_inheritable(pipe_read, True)
    saved_keys = dict(connector_keys._KEYS)
    connector_keys.install({(NAME, "tip_key"): validate_secret_value("planted-connector-secret")})
    try:
        card = _check(staging, record)
        os.fstat(pipe_read)  # the parent descriptor stays open and unshared
    finally:
        connector_keys.install(saved_keys)
        os.close(pipe_read)
        os.close(pipe_write)

    assert card["adds"] == "env= fifo=[] given=[]"
    assert card["key_names"] == ["tip_key"]
    reply_text = json.dumps(card)
    for secret in (book_secret, "planted-connector-secret", "/planted/path"):
        assert secret not in reply_text
    call = calls[-1]
    env = call["kwargs"]["env"]
    assert not [key for key in env if key.startswith("ERPCLAW_")]
    assert "PYTHONPATH" not in env
    assert all(book_secret not in str(value) for value in env.values())
    assert not call["kwargs"].get("pass_fds")
    argv_text = " ".join(call["args"][0])
    assert book_secret not in argv_text and "planted" not in argv_text
    assert str(staging) not in argv_text


def test_an_outside_default_tier_is_refused(tmp_path, monkeypatch, locations):
    """Tier default is ours alone: an outside candidate declaring it gets the
    loader's refusal through the child."""
    from erpclaw_core.admission import AdmissionRefused, check_manifest

    staging, record = _stage(tmp_path, monkeypatch, locations, source=_variant({"tier": "default"}),
                             manifest_over={"tier": "default"})
    with pytest.raises(AdmissionRefused) as raised:
        check_manifest(staging, record, timeout=_TIMEOUT)
    assert str(raised.value) == (
        f'app {NAME}: declares tier "default", but only {PUBLISHER_WORDS} apps may be '
        'default. Declare tier "optional".'
    )


PUBLISHER_WORDS = "AvanSaber Inc"


def test_an_outside_app_that_sends_mail_is_refused(tmp_path, monkeypatch, locations):
    """The owner update records no mail sender, so an outside one is refused here, before a card could promise
    that it is added. The same app with another slot of core passes."""
    from erpclaw_core.admission import AdmissionRefused, check_manifest

    def stage(slot):
        over = {"slots": {slot: {"cardinality": "one", "selection": "only"}}}
        return _stage(tmp_path, monkeypatch, locations, manifest_over=over,
                      source=_variant(over, plugin_over={"slots": f"{{{slot!r}: _fill}}"}))

    with pytest.raises(AdmissionRefused) as raised:
        check_manifest(*stage("send_message"), timeout=_TIMEOUT)
    assert str(raised.value) == (
        f"app {NAME}: sends email through the slot send_message, but only {PUBLISHER_WORDS} apps may fill that "
        "slot. Remove send_message from its slots.")
    assert check_manifest(*stage("payment_link"), timeout=_TIMEOUT)["slots"] == ["payment_link"]


def test_an_outside_title_like_a_bundled_apps_is_refused(tmp_path, monkeypatch, locations):
    """A title matching a bundled app's title, case and spacing set aside,
    refuses through the child with the loader's words."""
    from erpclaw_core import plugins
    from erpclaw_core.admission import AdmissionRefused, check_manifest

    plugins.load_plugins()
    owner = next(n for n in plugins.REGISTRY.order
                 if n != "core" and plugins.REGISTRY.plugins[n].title)
    title = plugins.REGISTRY.plugins[owner].title
    like = "  " + title.upper().replace(" ", "   ") + " "
    staging, record = _stage(tmp_path, monkeypatch, locations, source=_variant(title=like), manifest_over={})
    with pytest.raises(AdmissionRefused) as raised:
        check_manifest(staging, record, timeout=_TIMEOUT)
    words = str(raised.value)
    assert words.startswith(f"app {NAME}:") and "matches" in words and owner in words


def test_the_check_leaves_the_staged_folder_as_it_was_signed(tmp_path, monkeypatch, locations):
    """The child writes no bytecode: after a pass the folder still matches its signature and passes again."""
    from erpclaw_core.admission import files_digest

    staging, record = _stage(tmp_path, monkeypatch, locations)  # the example holds a migration branch too
    before = sorted(path.relative_to(staging).as_posix() for path in staging.rglob("*"))
    first = _check(staging, record)
    assert sorted(path.relative_to(staging).as_posix() for path in staging.rglob("*")) == before
    assert files_digest(staging) == record.files_digest
    assert _check(staging, record) == first


def test_a_manifest_version_that_is_not_the_signed_one_is_refused(tmp_path, monkeypatch, locations):
    """The wheel and statement name one version and the manifest another: nobody is asked to approve either."""
    from erpclaw_core.admission import AdmissionRefused

    over = {"version": "9.9.9"}
    staging, record = _stage(tmp_path, monkeypatch, locations, source=_variant(over), manifest_over=over)
    with pytest.raises(AdmissionRefused) as raised:
        _check(staging, record)
    assert str(raised.value) == (f"app {NAME}: manifest is version 9.9.9, but the signing record names "
                                 f"version {VERSION}")


def test_a_manifest_that_is_not_the_signed_one_is_refused(tmp_path, monkeypatch, locations):
    from erpclaw_core.admission import AdmissionRefused

    staging, record = _stage(tmp_path, monkeypatch, locations, source=_variant(), manifest_digest="0" * 64)
    with pytest.raises(AdmissionRefused) as raised:
        _check(staging, record)
    assert str(raised.value) == f"app {NAME}: its manifest does not match the digest the signing record names"


def test_a_candidate_claiming_our_publisher_is_refused(tmp_path, monkeypatch, locations):
    """The next start refuses such an approved folder, so no card may be offered for one."""
    from erpclaw_core.admission import AdmissionRefused

    over = {"publisher": PUBLISHER_WORDS}
    staging, record = _stage(tmp_path, monkeypatch, locations, source=_variant(over), manifest_over=over)
    with pytest.raises(AdmissionRefused, match="claims our publisher"):
        _check(staging, record)
