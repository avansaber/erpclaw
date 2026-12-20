"""Existing books upgrade to ISO 4217's names and keep the scale checks they were made with.

Books with postings at the revision before the ISO currency rows, made by an engine whose scale checks did not yet
list the eight codes ISO added (BOV, CHE, CHW, MXV, USN, VED, XAD, ZWG), with the earlier seed's rows (its own
names, CNH and ZIG) and a customer kept in CNH, upgrade: every row takes ISO's name and keeps its minor units, none
of the eight codes is added (each scale check of these books would refuse its amounts), and the upgrade says so once
for these books, as an audit row and one line in its log; ZIG (named by no row) goes, and CNH stays because the
customer names it, with its own audit row and warning. No other row of the books changes. Their backup restores
equal, through a restore with upgrade and then a plain restore, though a new database has the eight codes and no
CNH. A scale check the upgrade cannot read counts as refusing every code: books made with the eight codes in
every check but one such check get none either.
"""
from __future__ import annotations

import importlib.util
import json
import logging

import pytest
from sqlalchemy import text

from backup_support import open_target, pg_new, snapshot, upgradeable_books  # noqa: F401 (fixture)
from erpclaw_core import backup as bk, backup_reflect as br, restore_upgrade as ru
from erpclaw_core.migrate import CORE_VERSIONS, applied_revisions, upgrade
from erpclaw_core.money import MINOR_UNITS

ADDED = ["BOV", "CHE", "CHW", "MXV", "USN", "VED", "XAD", "ZWG"]
NOT_ADDED = (f"Currencies {', '.join(ADDED)} of ISO 4217 are not added: a scale check of these books does not "
             "accept them.")


def _revision():
    [path] = sorted(CORE_VERSIONS.glob("*_iso_currency_rows.py"))
    spec = importlib.util.spec_from_file_location("iso_currency_rows_revision", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _books_before(engine, rev, *, checks_list_the_codes: bool) -> None:
    """Books at the revision before, with sales, as an engine made them: by default before the eight codes were in
    its scale checks."""
    with pytest.MonkeyPatch.context() as mp:
        if not checks_list_the_codes:
            for code in ADDED:
                mp.delitem(MINOR_UNITS, code)
        upgradeable_books(engine, rev.down_revision, br.chains()[1]["sales"][0])


def _debit_check(conn) -> str:
    return conn.execute(text("SELECT pg_get_constraintdef(oid) FROM pg_constraint "
                             "WHERE conname = 'ck_entry_debit_scale'")).scalar_one()


def _upgrade(engine, caplog, revision: str) -> tuple[dict, dict, dict]:
    """A customer in CNH, then the upgrade to the ISO currency revision (no further, so a later core revision changes
    nothing here): the earlier rows, and the books before and after."""
    with engine.begin() as conn:
        earlier = {r.code: (r.name, r.minor_units) for r in conn.execute(text("SELECT * FROM currency"))}
        party = dict(conn.execute(text("SELECT * FROM party WHERE kind = 'customer' ORDER BY id LIMIT 1")).mappings()
                     .one())
        party.update(id="party-offshore", name="Shanghai Offshore Ltd", code=None, currency="CNH")
        conn.execute(text(f"INSERT INTO party ({', '.join(party)}) VALUES ({', '.join(':' + k for k in party)})"),
                     party)
    # The earlier seed: its own names, the two codes that are not ISO's, and none of the codes ISO added since.
    assert earlier["AED"] == ("United Arab Emirates dirham", 2) and {"CNH", "ZIG"} <= set(earlier)
    assert not set(ADDED) & set(earlier)
    before = snapshot(engine)
    assert before["posting"] and before["ledger_entry"]
    caplog.clear()
    with caplog.at_level(logging.WARNING), engine.begin() as conn:
        upgrade(conn, revision)
    after = snapshot(engine)
    with engine.connect() as conn:
        assert revision in applied_revisions(conn)
    return earlier, before, after


def _assert_names_but_no_added_code(rev, earlier, before, after, caplog) -> None:
    iso = {code: (name, units) for code, name, units in rev.CURRENCIES}
    rows = {r["code"]: (r["name"], r["minor_units"]) for r in after["currency"]}
    # ISO's names, the earlier codes' places, CNH kept, ZIG gone, and none of the eight codes.
    assert rows == {code: row for code, row in iso.items() if code not in ADDED} | {"CNH": earlier["CNH"]}
    assert all(rows[code][1] == units for code, (_, units) in earlier.items() if code != "ZIG")
    assert rows["AED"] == ("UAE Dirham", 2) and rows["HRK"] == ("Kuna", 2) and rows["KMF"] == ("Comorian Franc", 0)
    assert (rows["TWD"], rows["UYI"]) == (("New Taiwan Dollar", 0), ("Uruguay Peso en Unidades Indexadas (UI)", 4))

    logged = [r for r in after["audit_log"] if r not in before["audit_log"]]
    companies = sorted(r["id"] for r in before["company"])
    assert len(companies) == 1
    for action, detail in (("currency_not_added", {"codes": ADDED, "revision": "0046",
                                                   "reason": "a scale check of these books does not accept them"}),
                           ("currency_kept", {"code": "CNH", "named_in": ["party.currency"], "revision": "0046",
                                              "reason": "not an ISO 4217 code; the books name it"})):
        [row] = [r for r in logged if r["action"] == action]  # one for the books' one company
        assert (row["company_id"], row["actor"], row["document_type"], row["document_id"]) == (
            companies[0], "upgrade", None, None)
        assert json.loads(row["detail"]) == detail
    assert len(logged) == 2
    assert [m for m in caplog.messages if m.startswith("Currencies ")] == [NOT_ADDED]
    assert ("Currency CNH is not an ISO 4217 code; it is kept because these books name it (party.currency)."
            in caplog.messages)

    for name, table in before.items():
        if name not in ("currency", "audit_log", "alembic_version"):
            assert after[name] == table, name


def test_books_made_before_the_added_codes_take_iso_names_add_none_and_restore_equal(engine, caplog, pg_new,
                                                                                      tmp_path):
    rev = _revision()
    _books_before(engine, rev, checks_list_the_codes=False)
    with engine.connect() as conn:
        made = _debit_check(conn)
    assert "'USD'" in made and "'VED'" not in made  # a VED amount would be refused: no such branch, ELSE false
    earlier, before, after = _upgrade(engine, caplog, rev.revision)
    _assert_names_but_no_added_code(rev, earlier, before, after, caplog)
    with engine.connect() as conn:
        assert _debit_check(conn) == made  # the upgrade rebuilds no check

    # A new database has the eight codes and no CNH; the books' own rows come back, through either restore.
    br.backup(engine, tmp_path / "older")
    target = pg_new()
    ru.restore(tmp_path / "older", target)
    restored = open_target(target)
    try:
        assert snapshot(restored)["currency"] == after["currency"]
        bk.backup(restored, tmp_path / "head")
    finally:
        restored.dispose()
    again = pg_new()
    bk.restore(tmp_path / "head", again)
    restored = open_target(again)
    try:
        assert snapshot(restored)["currency"] == after["currency"]
        assert bk.verify(tmp_path / "head", again) == []
    finally:
        restored.dispose()


def test_a_scale_check_the_upgrade_cannot_read_adds_no_code(engine, caplog):
    rev = _revision()
    _books_before(engine, rev, checks_list_the_codes=True)
    # The same rule, written in a form the upgrade does not read: every currency's places as a pattern.
    pattern = " ".join(f"WHEN '{code}' THEN debit ~ '^-?(0|[1-9][0-9]*)" + (f"\\.[0-9]{{{units}}}" if units else "")
                       + "$'" for code, units in sorted(MINOR_UNITS.items()))
    with engine.begin() as conn:
        assert "'VED'" in _debit_check(conn)  # every check of these books lists the eight codes
        conn.execute(text("ALTER TABLE ledger_entry DROP CONSTRAINT ck_entry_debit_scale"))
        conn.execute(text(f"ALTER TABLE ledger_entry ADD CONSTRAINT ck_entry_debit_scale CHECK ((debit ~ "
                          f"'^-?(0|[1-9][0-9]*)(\\.[0-9]+)?$' AND debit !~ '^-0(\\.0+)?$') AND "
                          f"(CASE currency {pattern} ELSE false END))"))
    earlier, before, after = _upgrade(engine, caplog, rev.revision)
    _assert_names_but_no_added_code(rev, earlier, before, after, caplog)
