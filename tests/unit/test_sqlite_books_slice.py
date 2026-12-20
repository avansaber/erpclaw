"""SQLite books end to end, with PostgreSQL untouched.

Every test here runs on a local SQLite file. None needs a server.
Money stays Decimal. A float never appears.
"""
from __future__ import annotations

import sqlite3
import threading
import time
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal

import pytest
from sqlalchemy import inspect, select, text
from sqlalchemy.dialects import sqlite
from sqlalchemy.exc import IntegrityError

from erpclaw_core import backfills, dialect, ledger
from erpclaw_core import models as m
from erpclaw_core.common import company_ctx, new_id, now
from erpclaw_core.core_declarations import ACCOUNT_ROLES
from erpclaw_core.db import MoneyText, _DecimalText, books_id, make_engine
from erpclaw_core.dialect import SqliteRefused
from erpclaw_core.migrate import CORE_TABLES, core_head, upgrade
from erpclaw_core.money import MoneyError
from erpclaw_core.setup import create_own_books, insert_standard_leaves, open_year

POSTING_DAY = date(2026, 3, 5)


def file_url(tmp_path, name="books.db"):
    return "sqlite:///" + str(tmp_path / name)


def ready_books(tmp_path, name="books.db"):
    """Fresh SQLite books, one ready company, 2026 open. Returns (engine, url, company_id)."""
    url = file_url(tmp_path, name)
    engine = make_engine(url, create=True)
    cid = create_own_books(engine)
    with engine.begin() as conn:
        insert_standard_leaves(conn, cid)
        open_year(conn, cid, 2026, 1)
        conn.execute(m.company.update().where(m.company.c.id == cid).values(
            name="Test Co", functional_currency="USD", fiscal_year_start_month=1,
            date_order="MDY", status="ready"))
    return engine, url, cid


def post_journal(engine, amount, voucher=None, day=POSTING_DAY):
    with engine.begin() as conn:
        ctx = company_ctx(conn)
        bank = ledger.account_by_number(ctx, "1100")["id"]
        sales = ledger.account_by_number(ctx, "4100")["id"]
        return ledger.post(ctx, day, "journal", voucher or new_id(), [
            ledger.Line(bank, debit=Decimal(amount)),
            ledger.Line(sales, credit=Decimal(amount)),
        ])


def test_books_create_and_post_exact_decimal_amounts(tmp_path):
    """The slice: create books, finish the company, post one balanced entry.

    Amounts a float cannot hold stay exact to the last digit.
    """
    engine, url, cid = ready_books(tmp_path)
    with engine.connect() as conn:
        assert conn.execute(text("SELECT mark FROM erpclaw_books")).scalars().all() == ["erpclaw-engine-books-v1"]
        assert books_id(conn)
        names = {row[0] for row in conn.execute(text(
            "SELECT name FROM sqlite_master WHERE type = 'table' AND name NOT LIKE 'sqlite_%'"))}
        assert set(CORE_TABLES) <= names  # the core baseline, by owner filter
        heads = set(conn.execute(text("SELECT version_num FROM alembic_version")).scalars())
        assert core_head() in heads
        currencies = {row[0]: (row[1], row[2]) for row in conn.execute(
            text("SELECT code, name, minor_units FROM currency"))}
        assert currencies["USD"] == ("US Dollar", 2)
        assert currencies["TWD"][1] == 0 and currencies["UYI"][1] == 4  # books keep their own places
        roles = conn.execute(select(m.account_role.c.name)).scalars().all()
        assert set(roles) >= {decl.name for decl in ACCOUNT_ROLES}

    amount = Decimal("123456789012345.67")  # more digits than a float holds exactly
    result = post_journal(engine, amount)
    assert result.seq == 1
    with engine.begin() as conn:
        ctx = company_ctx(conn)
        assert ledger.verify_chain(conn, cid) is None
        assert ledger.trial_balance_difference(ctx) == 0
        stored = conn.execute(select(m.ledger_entry.c.debit, m.ledger_entry.c.credit)
                              .order_by(m.ledger_entry.c.line_no)).all()
        assert stored[0][0] == amount and isinstance(stored[0][0], Decimal)
        assert stored[1][1] == amount and isinstance(stored[1][1], Decimal)
        raw = conn.execute(text("SELECT debit, credit FROM ledger_entry ORDER BY line_no")).all()
        assert raw[0] == ("123456789012345.67", "0.00")
        reversed_result = ledger.reverse(ctx, result.posting_id, date(2026, 3, 6))
        assert ledger.verify_chain(conn, cid) is None
    assert reversed_result.seq == 2
    again = post_journal(engine, amount)
    assert again.seq == 3
    with engine.begin() as conn:
        assert conn.execute(select(m.posting.c.id)).scalars().all() and ledger.verify_chain(conn, cid) is None


def test_datetime_round_trip_and_expiry_compares_with_now(tmp_path):
    """Stored UTC text reads back aware. An expiry compares with now() clean."""
    engine, url, cid = ready_books(tmp_path)
    created = datetime(2026, 1, 2, 3, 4, 5, 123456, tzinfo=timezone.utc)
    expires = created + timedelta(hours=8)
    with engine.begin() as conn:
        owner_id = conn.execute(select(m.principal.c.id).where(
            m.principal.c.name == "owner")).scalar_one()
        conn.execute(m.principal_sign_in.insert().values(
            code_sha256="a" * 64, principal_id=owner_id, created_at=created,
            expires_at=expires, created_by="owner"))
    with engine.connect() as conn:
        row = conn.execute(select(m.principal_sign_in.c.created_at, m.principal_sign_in.c.expires_at)).one()
        assert row[0] == created and row[0].tzinfo is not None
        assert row[1] == expires and row[1].utcoffset() == timedelta(0)
        assert row[1] > now() or row[1] < now()  # the compare itself must not raise
        raw = conn.execute(text("SELECT expires_at FROM principal_sign_in")).scalar_one()
        assert raw.endswith("+00:00")  # every stored value stays UTC ISO text
    exact_hour = datetime(2027, 5, 6, 7, 0, 0, tzinfo=timezone.utc)
    with engine.begin() as conn:
        conn.execute(m.principal_sign_in.update().values(expires_at=exact_hour))
        assert conn.execute(select(m.principal_sign_in.c.expires_at)).scalar_one() == exact_hour
        assert exact_hour > now()  # a future expiry reads clean against now()


def test_builder_copies_and_never_edits_global_metadata(tmp_path):
    """The builder contract: copies translate PG-spelled checks, keep portable ones.

    Core builds core tables only. The shared metadata stays untouched.
    """
    from sqlalchemy import CheckConstraint, DateTime

    url = file_url(tmp_path)
    engine = make_engine(url, create=True)
    with engine.begin() as conn:
        upgrade(conn)  # the core head build, by owner filter
    with engine.connect() as conn:
        insp = inspect(conn)
        tables = set(insp.get_table_names())
        assert tables == set(CORE_TABLES) | {"alembic_version"}
        assert set(conn.execute(text("SELECT version_num FROM alembic_version")).scalars()) == {core_head()}
        kept = {check["name"] for check in insp.get_check_constraints("books_identity")}
        assert kept == {"ck_books_identity_one_row", "ck_books_identity_uuid"}  # the regex uuid check translates
        kept_currency = {check["name"] for check in insp.get_check_constraints("currency")}
        assert "ck_currency_minor_units" in kept_currency  # the range check stays
        approval_indexes = {ix["name"]: ix for ix in insp.get_indexes("approval")}
        pending = approval_indexes["uq_approval_one_pending"]
        assert pending["unique"] and pending["dialect_options"].get("sqlite_where") is not None
        consent_indexes = {ix["name"]: ix for ix in insp.get_indexes("hosted_books_consent")}
        assert consent_indexes["uq_hosted_books_consent_live"]["unique"]
    # The shared metadata still holds what PostgreSQL needs, byte for byte.
    check_names = {c.name for c in m.metadata.tables["books_identity"].constraints
                   if isinstance(c, CheckConstraint)}
    assert "ck_books_identity_uuid" in check_names
    assert m.party.c.on_hold.server_default.arg == "false"
    assert isinstance(m.company.c.created_at.type, DateTime)
    assert not isinstance(m.company.c.created_at.type, dialect.UtcDateTime)
    approval = m.approval
    partial = approval.indexes["uq_approval_one_pending"] if "uq_approval_one_pending" in approval.indexes else None
    assert partial is None or partial.dialect_options.get("postgresql", {}).get("where") is not None


def test_boolean_server_default_reads_false(tmp_path):
    """A row that relies on the server default reads back False, never text."""
    engine, url, cid = ready_books(tmp_path)
    with engine.begin() as conn:
        conn.execute(m.party.insert().values(id=new_id(), company_id=cid, kind="customer", name="Cust"))
        conn.execute(m.item.insert().values(id=new_id(), company_id=cid, name="Widget",
                                            standard_rate=Decimal("1.00")))
    with engine.connect() as conn:
        assert conn.execute(select(m.party.c.on_hold)).scalar_one() is False
        item = conn.execute(select(m.item.c.catch_weight, m.item.c.lot_tracked,
                                   m.item.c.serial_tracked)).one()
        assert item == (False, False, False)
        raw = conn.execute(text("SELECT on_hold FROM party")).scalar_one()
        assert raw == 0


def test_foreign_key_violation_fails(tmp_path):
    """Foreign keys are on. A dangling key fails and saves nothing."""
    engine, url, cid = ready_books(tmp_path)
    with engine.connect() as conn:
        before = conn.execute(text("SELECT COUNT(*) FROM party")).scalar_one()
    with pytest.raises(IntegrityError):
        with engine.begin() as conn:
            conn.execute(m.party.insert().values(id=new_id(), company_id="no-such-company",
                                                 kind="customer", name="Cust"))
    with engine.connect() as conn:
        assert conn.execute(text("SELECT COUNT(*) FROM party")).scalar_one() == before


@pytest.mark.parametrize("bad_url", [
    "sqlite://host/path.db",       # a remote host form
    "sqlite:///books.db",          # a relative path
    "sqlite:///:memory:",          # in-memory, outside tests
    "sqlite://",                   # no path at all
])
def test_refused_url_forms_make_no_file(tmp_path, bad_url):
    """Each refused form stops before any table, with the one sentence."""
    with pytest.raises(SqliteRefused, match="needs a local file"):
        make_engine(bad_url)
    with pytest.raises(SqliteRefused) as caught:
        dialect.require_sqlite_url(bad_url)
    assert str(caught.value) == dialect.SQLITE_FILE_MESSAGE
    assert not (tmp_path / "path.db").exists()


def test_url_gate_covers_other_schemes_and_empty():
    for bad in ("postgresql://user@host/db", "", None, "mysql://user@host/db"):
        with pytest.raises(SqliteRefused) as caught:
            dialect.require_sqlite_url(bad)
        assert str(caught.value) == dialect.SQLITE_FILE_MESSAGE
    good = "sqlite:////tmp/erpclaw-good-address/books.db"
    assert dialect.require_sqlite_url(good) == good
    assert dialect.is_sqlite_url(good) and not dialect.is_sqlite_url("postgresql://u@h/db")


def test_unmarked_file_is_refused_and_untouched(tmp_path):
    """Tables with no owner mark refuse on open. The file stays as it was."""
    target = tmp_path / "stray.db"
    raw = sqlite3.connect(target)
    raw.execute("CREATE TABLE stray (id INTEGER)")
    raw.execute("INSERT INTO stray VALUES (7)")
    raw.commit()
    raw.close()
    from erpclaw_core.db import ForeignBooks

    with pytest.raises(ForeignBooks):
        make_engine("sqlite:///" + str(target))
    raw = sqlite3.connect(target)
    assert raw.execute("SELECT id FROM stray").fetchall() == [(7,)]
    raw.close()


def test_old_library_version_refused(tmp_path, monkeypatch):
    """A stubbed old library refuses with the version words. No file appears."""
    monkeypatch.setattr(dialect, "sqlite_version", lambda: "3.30.0")
    url = file_url(tmp_path, "old-lib.db")
    with pytest.raises(SqliteRefused) as caught:
        make_engine(url)
    assert str(caught.value) == dialect.SQLITE_VERSION_MESSAGE
    assert not (tmp_path / "old-lib.db").exists()


def test_old_revision_upgrade_refused_on_sqlite(tmp_path):
    """A named old revision refuses before any write. The books stay equal."""
    engine = make_engine(file_url(tmp_path), create=True)
    with engine.begin() as conn:
        upgrade(conn)
    with engine.connect() as conn:
        heads_before = set(conn.execute(text("SELECT version_num FROM alembic_version")).scalars())
        count_before = conn.execute(text("SELECT COUNT(*) FROM company")).scalar_one()
    with pytest.raises(SqliteRefused) as caught:
        with engine.begin() as conn:
            upgrade(conn, "0047")
    assert str(caught.value) == dialect.SQLITE_OLD_REVISION_MESSAGE
    with engine.connect() as conn:
        assert set(conn.execute(text("SELECT version_num FROM alembic_version")).scalars()) == heads_before
        assert conn.execute(text("SELECT COUNT(*) FROM company")).scalar_one() == count_before


@pytest.mark.parametrize("bad_text", ["001.10", "1E+2", "+1.10", "1.0E2", " 1.10", ""])
def test_money_read_back_refuses_nonplain_type_level(bad_text):
    """Both decimal types refuse non-plain stored text on read."""
    for column_type in (MoneyText(), _DecimalText()):
        with pytest.raises(MoneyError):
            column_type.process_result_value(bad_text, sqlite.dialect())
    assert MoneyText().process_result_value("1.10", sqlite.dialect()) == Decimal("1.10")
    assert _DecimalText().process_result_value("-12.5", sqlite.dialect()) == Decimal("-12.5")


def test_money_hand_edited_file_fails_loudly_on_read(tmp_path):
    """Hand-written bad money text in the file is refused at the write, per form."""
    from erpclaw_core.dialect import _regexp_function

    engine, url, cid = ready_books(tmp_path)
    post_journal(engine, "1.00")
    path = url.removeprefix("sqlite:///")
    for bad_text in ("001.10", "1E+2", "+1.10"):
        raw = sqlite3.connect(path)
        raw.create_function("regexp", 2, _regexp_function)
        with pytest.raises(sqlite3.IntegrityError):
            raw.execute("UPDATE ledger_entry SET debit = ?", (bad_text,))
        raw.close()
    with engine.connect() as conn:
        assert conn.execute(select(m.ledger_entry.c.debit)).scalars().first() == Decimal("1.00")


def _mint_on(conn, cid):
    """One number from the series row, by plain queries. The numbering
    module converts numbering.next_number itself. This proves the
    recipe only."""
    series = m.number_series
    key = (series.c.company_id == cid) & (series.c.series == "JE") & (series.c.fiscal_year == 2026)
    current = conn.execute(select(series.c.next_value).where(key)).scalar_one_or_none()
    if current is None:
        conn.execute(series.insert().values(company_id=cid, series="JE", fiscal_year=2026, next_value=2))
        return 1
    conn.execute(series.update().where(key).values(next_value=current + 1))
    return current


def test_interleaved_postings_and_mints_stay_gapless(tmp_path):
    """Two writers interleave. No duplicate, no gap, the chain stays whole.

    The first writer holds its write open. The second waits on the
    file lock, then runs. Numbers and chain sequences stay gapless.
    """
    engine, url, cid = ready_books(tmp_path)
    held = threading.Event()
    release = threading.Event()
    results = {}

    def first_writer():
        other = make_engine(url)
        try:
            with other.begin() as conn:
                number = _mint_on(conn, cid)
                ctx = company_ctx(conn)
                bank = ledger.account_by_number(ctx, "1100")["id"]
                sales = ledger.account_by_number(ctx, "4100")["id"]
                posted = ledger.post(ctx, POSTING_DAY, "journal", new_id(), [
                    ledger.Line(bank, debit=Decimal("10.00")),
                    ledger.Line(sales, credit=Decimal("10.00")),
                ])
                results["first"] = (number, posted.seq)
                held.set()
                release.wait(20)
        except BaseException as exc:  # surfaced in the main thread below
            results["first_error"] = exc
            held.set()

    def second_writer():
        other = make_engine(url)
        try:
            with other.begin() as conn:
                number = _mint_on(conn, cid)
                ctx = company_ctx(conn)
                bank = ledger.account_by_number(ctx, "1100")["id"]
                sales = ledger.account_by_number(ctx, "4100")["id"]
                posted = ledger.post(ctx, POSTING_DAY, "journal", new_id(), [
                    ledger.Line(bank, debit=Decimal("10.00")),
                    ledger.Line(sales, credit=Decimal("10.00")),
                ])
                results["second"] = (number, posted.seq)
        except BaseException as exc:
            results["second_error"] = exc

    first = threading.Thread(target=first_writer, name="first-writer")
    second = threading.Thread(target=second_writer, name="second-writer")
    first.start()
    assert held.wait(20), "first writer never took the write lock"
    second.start()
    time.sleep(0.7)
    assert "second" not in results and "second_error" not in results  # still waiting on the lock
    release.set()
    first.join(20)
    second.join(20)
    assert not first.is_alive() and not second.is_alive()
    assert "first_error" not in results, results.get("first_error")
    assert "second_error" not in results, results.get("second_error")
    numbers = {results["first"][0], results["second"][0]}
    sequences = {results["first"][1], results["second"][1]}
    assert numbers == {1, 2} and sequences == {1, 2}
    with engine.begin() as conn:
        assert ledger.verify_chain(conn, cid) is None


def test_backfill_registry_contract():
    """One entry per revision. Listed columns only. Unknown refuses loudly."""
    assert backfills.REGISTRY == {}
    calls = []

    def fake_backfill(conn):
        calls.append(conn)

    entry = backfills.register("9999_fake_test", fake_backfill, [("ledger_entry", "debit")])
    try:
        assert entry.revision == "9999_fake_test"
        assert backfills.allowed_columns(["9999_fake_test"]) == {("ledger_entry", "debit")}
        backfills.run_backfills("the-connection", ["9999_fake_test"])
        assert calls == ["the-connection"]
        with pytest.raises(ValueError):
            backfills.register("9999_fake_test", fake_backfill, [])
        with pytest.raises(KeyError):
            backfills.backfills_for(["0000_missing"])
    finally:
        backfills.REGISTRY.pop("9999_fake_test", None)
