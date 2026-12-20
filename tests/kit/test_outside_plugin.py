"""One author's plugin, outside the engine's folders, installs, runs, upgrades and passes the kit alone.

Owner: the core. Level 3, the contract kit; the upgrade is level 4.

Each test that touches books runs in a subprocess with only that release's
`src` folder on its path and a database of its own. The kit command tests
prove the release passes all nine checks; the drivers below prove the books
hold only the core and the tip jar, a tip posts through its card, the read
lists it, switch-off comes back through the switch-on card, and books made
with the first release update to the second. This file never imports the
releases: their tables would join this process's inventory.
"""
from __future__ import annotations

import importlib.util
import os
import subprocess
import sys
from pathlib import Path
import pytest

FIXTURES = Path(__file__).resolve().parents[1] / "fixtures" / "outside_plugin"
V1_SRC = FIXTURES / "v1" / "src"
V2_SRC = FIXTURES / "v2" / "src"
MIGRATION_RULES = Path(__file__).resolve().parents[1] / "release" / "migration_rules.py"


def _child_env(url: str, src: Path) -> dict:
    env = dict(os.environ)
    env["ERPCLAW_PG_TEST_URL"] = url
    env["PYTHONPATH"] = str(src)
    env["ERPCLAW_TODAY"] = "2026-10-26"
    env["ERPCLAW_ALLOW_OWNER_RUNTIME"] = "1"
    return env


def _kit_passed(proc: subprocess.CompletedProcess, release: str) -> None:
    """Exit 0 and nine check lines that end `passed`; otherwise the message holds each other line whole."""
    lines = [line for line in proc.stdout.splitlines() if line.startswith("check ")]
    others = [line for line in lines if not line.endswith(": passed")]
    exit_code = proc.returncode
    shown = "\n".join(others) or proc.stdout
    assert exit_code == 0, f"{release}: exit {exit_code}\n{shown}\n{proc.stderr}"
    assert len(lines) == 9, f"{release}: nine check lines, saw {len(lines)}\n{proc.stdout}"
    assert others == [], f"{release}:\n" + "\n".join(others)


def _driver_passed(proc: subprocess.CompletedProcess, what: str, mark: str) -> None:
    """Exit 0 with the driver's mark printed; otherwise the message holds its whole output."""
    exit_code = proc.returncode
    assert exit_code == 0, f"{what}: exit {exit_code}\n{proc.stdout}\n{proc.stderr}"
    assert mark in proc.stdout, f"{what}: no {mark}\n{proc.stdout}\n{proc.stderr}"


@pytest.mark.postgres_only("PostgreSQL catalogs")
def test_first_release_passes_the_kit_alone(other_database, tmp_path):
    proc = subprocess.run(
        [sys.executable, "-m", "erpclaw_plugin_kit", "--path", str(V1_SRC),
         "--object", "tip_jar:PLUGIN", "--database-url", other_database],
        capture_output=True, text=True, cwd=tmp_path,
        env=_child_env(other_database, V1_SRC), timeout=240)
    _kit_passed(proc, "first release")


@pytest.mark.postgres_only("PostgreSQL catalogs")
def test_second_release_passes_the_kit_alone(other_database, tmp_path):
    proc = subprocess.run(
        [sys.executable, "-m", "erpclaw_plugin_kit", "--path", str(V2_SRC),
         "--object", "tip_jar:PLUGIN", "--database-url", other_database],
        capture_output=True, text=True, cwd=tmp_path,
        env=_child_env(other_database, V2_SRC), timeout=240)
    _kit_passed(proc, "second release")


INSTALLS_AND_RUNS = '''
import sys
sys.path.insert(0, "SRC")

from sqlalchemy import inspect, select

from erpclaw_core import approvals
from erpclaw_core import models as m
from erpclaw_core.common import company_ctx
from erpclaw_core.migrate import applied_revisions
from erpclaw_core.plugins import REGISTRY, disable_plugin
from erpclaw_plugin_kit.books import fresh_books
from erpclaw_plugin_kit.target import load_alone

load_alone(path="SRC", obj="tip_jar:PLUGIN")
engine = fresh_books("URL")
assert REGISTRY.order == ["core", "tip_jar"], REGISTRY.order
with engine.connect() as conn:
    rows = {r["name"]: dict(r) for r in conn.execute(select(m.plugin_install)).mappings()}
    assert set(rows) == {"tip_jar"}, sorted(rows)
    assert rows["tip_jar"]["status"] == "installed"
    assert "tip_jar_0001" in applied_revisions(conn)
    assert inspect(conn).has_table("tip_jar_tip")
contract = REGISTRY.contracts["tip_jar_record_tip"]
card = approvals.propose(engine, contract,
                         {"amount": "25.00", "cash_account": "Bank", "income_account": "Sales"},
                         owner_words="Record a tip of 25.00 received in cash.")
assert card.status == "card", (card.status, card.text)
out = approvals.approve(engine, card.approval_id, card.digest)
assert out.status == "committed", (out.status, out.text)
number = out.data["number"]
assert number.startswith("TIP-"), number
with engine.connect() as conn:
    ctx = company_ctx(conn)
    postings = conn.execute(select(m.posting).where(
        m.posting.c.company_id == ctx.company_id, m.posting.c.voucher_type == "tip_jar_tip")).mappings().all()
    assert len(postings) == 1
    entries = conn.execute(select(m.ledger_entry).where(
        m.ledger_entry.c.posting_id == postings[0]["id"])).mappings().all()
    assert len(entries) == 2, len(entries)
    debits = [e for e in entries if e["debit"] > 0]
    credits = [e for e in entries if e["credit"] > 0]
    assert len(debits) == 1 and len(credits) == 1 and debits[0]["debit"] == credits[0]["credit"]
    listed = REGISTRY.contracts["tip_jar_list_tips"].run(
        ctx, REGISTRY.contracts["tip_jar_list_tips"].input_model())
    assert number in listed.text and "25.00" in listed.text, listed.text
with engine.begin() as conn:
    disable_plugin(conn, "tip_jar")
with engine.connect() as conn:
    assert conn.execute(select(m.plugin_install.c.status).where(
        m.plugin_install.c.name == "tip_jar")).scalar_one() == "disabled"
switch = REGISTRY.contracts["switch_on_plugin"]
card = approvals.propose(engine, switch, {"plugin": "tip_jar"},
                         owner_words="Switch the tip jar back on.")
assert card.status == "card", (card.status, card.text)
out = approvals.approve(engine, card.approval_id, card.digest)
assert out.status == "committed", (out.status, out.text)
with engine.connect() as conn:
    assert conn.execute(select(m.plugin_install.c.status).where(
        m.plugin_install.c.name == "tip_jar")).scalar_one() == "installed"
print("INSTALLS_AND_RUNS_OK")
'''


def test_installs_and_runs(other_database, tmp_path):
    driver = INSTALLS_AND_RUNS.replace("SRC", str(V1_SRC)).replace("URL", other_database)
    proc = subprocess.run(
        [sys.executable, "-c", driver], capture_output=True, text=True, cwd=tmp_path,
        env=_child_env(other_database, V1_SRC), timeout=240)
    _driver_passed(proc, "installs and runs", "INSTALLS_AND_RUNS_OK")


UPGRADE_FIRST = '''
import sys
sys.path.insert(0, "SRC")

from erpclaw_core import approvals
from erpclaw_core.plugins import REGISTRY
from erpclaw_plugin_kit.books import fresh_books
from erpclaw_plugin_kit.target import load_alone

load_alone(path="SRC", obj="tip_jar:PLUGIN")
engine = fresh_books("URL")
contract = REGISTRY.contracts["tip_jar_record_tip"]
card = approvals.propose(engine, contract,
                         {"amount": "25.00", "cash_account": "Bank", "income_account": "Sales"},
                         owner_words="Record a tip of 25.00 received in cash.")
assert card.status == "card", (card.status, card.text)
out = approvals.approve(engine, card.approval_id, card.digest)
assert out.status == "committed", (out.status, out.text)
print("UPGRADE_FIRST_OK", out.data["number"])
'''

UPGRADE_SECOND = '''
import sys
sys.path.insert(0, "SRC")

import secrets
import uuid
from datetime import datetime, timezone

from sqlalchemy import select

from erpclaw_core import approvals, books_update, plugins
from erpclaw_core import models as m
from erpclaw_core.common import company_ctx
from erpclaw_core.db import make_engine
from erpclaw_core.plugins import REGISTRY, BooksRefused, check_installed
from erpclaw_plugin_kit.books import open_books
from erpclaw_plugin_kit.target import load_alone

import tip_jar.tables as t

load_alone(path="SRC", obj="tip_jar:PLUGIN")
engine = open_books("URL")
try:
    check_installed(engine)
except BooksRefused as exc:
    text = str(exc)
    assert "version" in text and "manifest" in text and "code" in text, text
else:
    raise AssertionError("books made with the first release opened without an update")
engine.dispose()
engine = make_engine("URL")
role = f"tip_jar_up_{secrets.token_hex(4)}"
with engine.begin() as conn:
    conn.exec_driver_sql(f'CREATE ROLE "{role}"')
try:
    books_update.update(engine, role)
except BooksRefused as exc:
    assert "hold no approval" in str(exc), str(exc)
else:
    raise AssertionError("changed files of an outside app were recorded without an approval")
# The owner approves the new files. This run loads the source folder itself, so the approval is the unsigned
# kind that demo books allow, for an app whose load found no signature.
plugins._verified_signatures["tip_jar"] = ""
app = REGISTRY.plugins["tip_jar"]
with engine.begin() as conn:
    conn.execute(m.app_approval.insert().values(
        distribution=app.manifest.distribution, name=app.name, version=app.version,
        manifest_digest=app.manifest.digest(), files_digest=app.artifact_digest, signature_id="",
        approver="Kit Owner", approved_at=datetime.now(timezone.utc), card_key=str(uuid.uuid4())))
result = books_update.update(engine, role)
assert result.get("updated") is True, result
engine.dispose()
engine = open_books("URL")
check_installed(engine)
with engine.connect() as conn:
    ctx = company_ctx(conn)
    rows = [dict(r) for r in conn.execute(select(t.tip).where(
        t.tip.c.company_id == ctx.company_id)).mappings()]
    assert len(rows) == 1, len(rows)
    assert rows[0]["note"] is None
contract = REGISTRY.contracts["tip_jar_record_tip"]
card = approvals.propose(engine, contract,
                         {"amount": "10.00", "cash_account": "Bank", "income_account": "Sales",
                          "note": "For the window table."},
                         owner_words="Record a tip of 10.00 for the window table.")
assert card.status == "card", (card.status, card.text)
out = approvals.approve(engine, card.approval_id, card.digest)
assert out.status == "committed", (out.status, out.text)
with engine.connect() as conn:
    ctx = company_ctx(conn)
    row = dict(conn.execute(select(t.tip).where(
        t.tip.c.company_id == ctx.company_id, t.tip.c.number == out.data["number"])).mappings().one())
    assert row["note"] == "For the window table.", row
print("UPGRADE_SECOND_OK")
'''


@pytest.mark.postgres_only("PostgreSQL catalogs")
def test_upgrades(other_database, tmp_path):
    first = UPGRADE_FIRST.replace("SRC", str(V1_SRC)).replace("URL", other_database)
    proc = subprocess.run(
        [sys.executable, "-c", first], capture_output=True, text=True, cwd=tmp_path,
        env=_child_env(other_database, V1_SRC), timeout=240)
    _driver_passed(proc, "first release", "UPGRADE_FIRST_OK")
    second = UPGRADE_SECOND.replace("SRC", str(V2_SRC)).replace("URL", other_database)
    proc = subprocess.run(
        [sys.executable, "-c", second], capture_output=True, text=True, cwd=tmp_path,
        env=_child_env(other_database, V2_SRC), timeout=240)
    _driver_passed(proc, "second release", "UPGRADE_SECOND_OK")


def _lint_rules():
    spec = importlib.util.spec_from_file_location("outside_plugin_migration_rules", MIGRATION_RULES)
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module  # its dataclasses resolve against this process's modules
    spec.loader.exec_module(module)
    return module.lint_file


def test_two_revisions_pass_the_release_lint():
    lint_file = _lint_rules()
    assert lint_file(FIXTURES / "v1" / "src" / "tip_jar" / "migrations" / "versions"
                     / "tip_jar_0001_tips.py") == []
    assert lint_file(FIXTURES / "v2" / "src" / "tip_jar" / "migrations" / "versions"
                     / "tip_jar_0001_tips.py") == []
    assert lint_file(FIXTURES / "v2" / "src" / "tip_jar" / "migrations" / "versions"
                     / "tip_jar_0002_note.py") == []


def test_not_admitted_as_a_package():
    """The tip jar's distribution is outside the build's bundle, and the kit loads it from its release folder."""
    from erpclaw_core.manifest import build_record

    assert "tip-jar" not in build_record().bundled
