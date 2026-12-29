"""Ledger batches: an unmapped account is named before any file, each posting goes into one batch once,
foreign amounts write their books figures, a reversal is its own entry, writing again warns and repeats the
same file, mappings cannot change, the closing and opening kinds are left out unless asked, and the file
shows on the exports page.
"""
from __future__ import annotations

import csv
import io
import sys
import zipfile
from datetime import date
from decimal import Decimal
from pathlib import Path

import pytest
from sqlalchemy import select
from sqlalchemy.exc import DBAPIError

from erpclaw_core import administration as admin
from erpclaw_core import approvals, ledger, principals, models as m
from erpclaw_core.common import Refusal, new_id
from erpclaw_core.db import data_root, make_engine
from erpclaw_core.migrate import branch_scripts
from erpclaw_core.plugins import REGISTRY, load_plugins
from erpclaw_ledger_link import tables as lt

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "sales_stock"))
from sales_books import Books  # noqa: E402


def _books(engine) -> Books:
    b = Books(engine, "Ledger Link Co")
    b.warehouse("Main Warehouse", b.stock_account("1310", "Stock"), default=True)
    b.customer("Hooli")
    b.item("Widget", "20.00")
    b.receive("Widget", "Main Warehouse", "100", "10.00", date(2026, 1, 1))
    b.run("add_supplier", name="Acme Supplier")
    return b


def _sale(b: Books, quantity: str = "5") -> str:
    _, out = b.run("create_invoice", customer="Hooli", items=[{"item": "Widget", "quantity": quantity}])
    assert out.status == "committed", out.text
    return out.data["number"]


def _bill(b: Books) -> str:
    _, out = b.run("record_bill", supplier="Acme Supplier",
                   lines=[{"account": "6100", "amount": "40.00"}], date="2026-01-05")
    assert out.status == "committed", out.text
    return out.data["number"]


def _eur_invoice(b: Books) -> str:
    _, out = b.run("create_invoice", customer="Hooli",
                   items=[{"item": "Widget", "quantity": "5", "rate": "10.00"}],
                   currency="EUR", rate="1.10")
    assert out.status == "committed", out.text
    return out.data["number"]


def _used_accounts(b: Books) -> list[dict]:
    with b.engine.connect() as conn:
        return [dict(r) for r in conn.execute(select(m.account).where(
            m.account.c.company_id == b.company, m.account.c.is_group.is_(False))
            .order_by(m.account.c.number)).mappings()]


def _map_all(b: Books, only: list[str] | None = None) -> None:
    rows = [{"account": a["number"], "target": f"QB {a['number']}"}
            for a in _used_accounts(b) if only is None or a["number"] in only]
    _, out = b.run("map_ledger_accounts", rows=rows)
    assert out.status == "committed", out.text


def _make(b: Books, **fields):
    return approvals.propose(b.engine, REGISTRY.contracts["make_ledger_batch"], fields,
                             company_id=b.company)


def _csv_of(file_name: str) -> list[dict]:
    payload = (data_root() / "exports" / file_name).read_bytes()
    with zipfile.ZipFile(io.BytesIO(payload)) as bundle:
        names = bundle.namelist()
        assert len(names) == 1 and names[0].startswith("journal-")
        text = bundle.read(names[0]).decode()
    return list(csv.DictReader(io.StringIO(text)))


def _batches(b: Books) -> list[dict]:
    with b.engine.connect() as conn:
        return [dict(r) for r in conn.execute(select(lt.batch).where(
            lt.batch.c.company_id == b.company)).mappings()]


def test_unmapped_accounts_are_named_before_a_file(engine):
    b = _books(engine)
    _sale(b)
    _bill(b)
    with pytest.raises(Refusal) as caught:
        _make(b)
    assert caught.value.code == "unmapped_account"
    message = caught.value.args[0]
    with b.engine.connect() as conn:
        used = conn.execute(select(m.account.c.number, m.account.c.name).select_from(
            m.ledger_entry.join(m.account, m.ledger_entry.c.account_id == m.account.c.id)
            .join(m.posting, m.posting.c.id == m.ledger_entry.c.posting_id)
        ).where(m.posting.c.company_id == b.company).distinct()).all()
    assert used
    for number, name in used:
        assert f"{number} {name}" in message
    assert _batches(b) == []
    exports = data_root() / "exports"
    assert not exports.exists() or not list(exports.glob("ledger-*.zip"))


def test_a_batch_takes_each_posting_once(engine):
    b = _books(engine)
    sale = _sale(b)
    _bill(b)
    _eur_invoice(b)
    _map_all(b)
    card = _make(b)
    assert card.status == "card", card.text
    text = " ".join(text for _label, text in card.card["lines"])
    # receipt 1,000.00 + sale 100.00 and its 50.00 stock leg + bill 40.00 + foreign invoice 55.00 and
    # its 50.00 stock leg, each side
    assert "1,295.00" in text
    with b.engine.connect() as conn:
        entries = conn.execute(select(m.posting.c.id, m.posting.c.posting_date).join(
            m.ledger_entry, m.ledger_entry.c.posting_id == m.posting.c.id)
            .where(m.posting.c.company_id == b.company)).all()
    assert f"{len({r.id for r in entries})} postings, {len(entries)} lines" in text
    days = [r.posting_date for r in entries]
    assert f"{min(days).isoformat()} to {max(days).isoformat()}" in text
    made = approvals.approve(b.engine, card.approval_id, card.digest)
    assert made.status == "committed", made.text
    number = made.data["number"]
    rows = _csv_of(made.data["file_name"])
    assert list(rows[0]) == ["Journal No.", "Journal Date", "Account Name", "Journal/Description",
                             "Debits", "Credits", "Name"]
    by_journal: dict[str, list[dict]] = {}
    for row in rows:
        by_journal.setdefault(row["Journal No."], []).append(row)
    for entry in by_journal.values():
        assert sum(Decimal(r["Debits"] or "0") for r in entry) == \
            sum(Decimal(r["Credits"] or "0") for r in entry)
    assert sale in by_journal
    receivable = [r for r in rows if r["Account Name"] == "QB 1200"]
    payable = [r for r in rows if r["Account Name"] == "QB 2100"]
    assert receivable and all(r["Name"] == "Hooli" for r in receivable)
    assert payable and all(r["Name"] == "Acme Supplier" for r in payable)
    # while this batch waits unconfirmed, the next make refuses naming it
    with pytest.raises(Refusal) as caught:
        _make(b)
    assert caught.value.code == "ll_batch_unconfirmed"
    assert number in caught.value.args[0]
    # confirm, then an empty request refuses and a later posting goes alone into the next batch
    _, confirmed = b.run("confirm_ledger_batch", batch=number)
    assert confirmed.status == "committed", confirmed.text
    with pytest.raises(Refusal) as caught_empty:
        _make(b)
    assert caught_empty.value.code == "ll_nothing_to_export"
    _sale(b, "1")
    card2 = _make(b)
    made2 = approvals.approve(b.engine, card2.approval_id, card2.digest)
    assert made2.status == "committed" and made2.data["postings"] == 1
    # list and get, an unknown batch, and a second confirmation
    with b.engine.connect() as conn:
        ctx = b.ctx(conn)
        listed = REGISTRY.contracts["list_ledger_batches"].run(
            ctx, REGISTRY.contracts["list_ledger_batches"].input_model())
        assert [r["number"] for r in listed.data["batches"]] == [made2.data["number"], number]
        got = REGISTRY.contracts["get_ledger_batch"].run(
            ctx, REGISTRY.contracts["get_ledger_batch"].input_model(batch=number))
        assert got.data["number"] == number and got.data["postings"]
        with pytest.raises(Refusal) as caught_unknown:
            REGISTRY.contracts["get_ledger_batch"].run(
                ctx, REGISTRY.contracts["get_ledger_batch"].input_model(batch="LB-2026-00999"))
    assert caught_unknown.value.code == "ll_unknown_batch"
    with pytest.raises(Refusal) as caught_again:
        approvals.propose(b.engine, REGISTRY.contracts["confirm_ledger_batch"],
                          {"batch": number}, company_id=b.company)
    assert caught_again.value.code == "ll_batch_confirmed"
    # a posting after the preview stales the card
    _, confirmed2 = b.run("confirm_ledger_batch", batch=made2.data["number"])
    assert confirmed2.status == "committed", confirmed2.text
    _sale(b, "1")
    stale_card = _make(b)
    _sale(b, "1")
    stale = approvals.approve(b.engine, stale_card.approval_id, stale_card.digest)
    assert stale.status != "committed"


def test_a_foreign_line_writes_its_books_amounts(engine):
    b = _books(engine)
    eur = _eur_invoice(b)
    _map_all(b)
    _, made = b.run("make_ledger_batch")
    assert made.status == "committed", made.text
    rows = [r for r in _csv_of(made.data["file_name"]) if r["Journal No."] == eur]
    assert rows
    receivable = [r for r in rows if r["Account Name"] == "QB 1200"]
    revenue = [r for r in rows if r["Account Name"] == "QB 4100"]
    assert {r["Debits"] for r in receivable} == {"55.00"}
    assert {r["Credits"] for r in revenue} == {"55.00"}


def test_a_reversal_is_its_own_entry(engine):
    b = _books(engine)
    sale = _sale(b)
    _map_all(b)
    _, made = b.run("make_ledger_batch")
    assert made.status == "committed", made.text
    _, confirmed = b.run("confirm_ledger_batch", batch=made.data["number"])
    assert confirmed.status == "committed", confirmed.text
    _, undone = b.run("cancel_invoice", invoice=sale)
    assert undone.status == "committed", undone.text
    _, second = b.run("make_ledger_batch")
    assert second.status == "committed" and second.data["postings"] == 1, second.text
    first_rows = _csv_of(made.data["file_name"])
    second_rows = _csv_of(second.data["file_name"])
    assert {r["Journal No."] for r in first_rows} != {r["Journal No."] for r in second_rows}
    for account in ("QB 1200", "QB 4100"):
        net = sum(Decimal(r["Debits"] or "0") - Decimal(r["Credits"] or "0")
                  for r in first_rows + second_rows if r["Account Name"] == account)
        assert net == 0


def test_writing_again_says_it_doubles(engine):
    b = _books(engine)
    _sale(b)
    _map_all(b)
    _, made = b.run("make_ledger_batch")
    assert made.status == "committed", made.text
    number = made.data["number"]
    _, confirmed = b.run("confirm_ledger_batch", batch=number)
    assert confirmed.status == "committed", confirmed.text
    card = approvals.propose(b.engine, REGISTRY.contracts["export_ledger_batch_again"],
                             {"batch": number}, company_id=b.company)
    text = " ".join(text for _label, text in card.card["lines"])
    assert "counts every line twice" in text
    again = approvals.approve(b.engine, card.approval_id, card.digest)
    assert again.status == "committed", again.text
    assert again.data["file_name"] == f"ledger-{number}-again-2.zip"
    assert again.data["export_count"] == 2 and again.data["status"] == "confirmed"
    first_payload = (data_root() / "exports" / made.data["file_name"]).read_bytes()
    again_payload = (data_root() / "exports" / again.data["file_name"]).read_bytes()
    with zipfile.ZipFile(io.BytesIO(first_payload)) as one, \
            zipfile.ZipFile(io.BytesIO(again_payload)) as two:
        assert one.read(one.namelist()[0]) == two.read(two.namelist()[0])
    # a changed render refuses before another file or count
    with b.engine.begin() as conn:
        conn.execute(m.party.update().where(m.party.c.company_id == b.company,
                                            m.party.c.name == "Hooli").values(name="Hooli Changed"))
    with pytest.raises(Refusal) as caught:
        approvals.propose(b.engine, REGISTRY.contracts["export_ledger_batch_again"],
                          {"batch": number}, company_id=b.company)
    assert caught.value.code == "ll_batch_changed"
    assert _batches(b)[0]["export_count"] == 2
    # a pre-existing file keeps its bytes and the next free name is taken
    sentinel = data_root() / "exports" / f"ledger-{number}-again-3.zip"
    sentinel.write_bytes(b"sentinel")
    with b.engine.begin() as conn:
        conn.execute(m.party.update().where(m.party.c.company_id == b.company,
                                            m.party.c.name == "Hooli Changed")
                     .values(name="Hooli"))
    _, third = b.run("export_ledger_batch_again", batch=number)
    assert third.status == "committed", third.text
    assert third.data["file_name"] == f"ledger-{number}-again-4.zip"
    assert sentinel.read_bytes() == b"sentinel"
    # the count rose by one, whatever number the name took
    assert third.data["export_count"] == 3 and _batches(b)[0]["export_count"] == 3
    _, fourth = b.run("export_ledger_batch_again", batch=number)
    assert fourth.data["file_name"] == f"ledger-{number}-again-5.zip"
    assert fourth.data["export_count"] == 4


def test_a_mapping_cannot_change(engine):
    b = _books(engine)
    _sale(b)
    _, mapped = b.run("map_ledger_accounts",
                      rows=[{"account": "4100", "target": "Sales income"}])
    assert mapped.status == "committed", mapped.text
    with pytest.raises(Refusal) as caught:
        approvals.propose(b.engine, REGISTRY.contracts["map_ledger_accounts"],
                          {"rows": [{"account": "4100", "target": "Other sales"}]}, company_id=b.company)
    assert caught.value.code == "ll_already_mapped"
    assert caught.value.args[0] == ("4100 Sales already imports into Sales income; "
                                    "a mapping cannot be changed.")
    with b.engine.connect() as conn:
        group = conn.execute(select(m.account.c.number, m.account.c.name).where(
            m.account.c.company_id == b.company, m.account.c.is_group.is_(True))
            .order_by(m.account.c.number)).first()
    with pytest.raises(Refusal) as caught_group:
        approvals.propose(b.engine, REGISTRY.contracts["map_ledger_accounts"],
                          {"rows": [{"account": group.number, "target": "Anything"}]},
                          company_id=b.company)
    assert caught_group.value.code == "ll_group_account"
    with pytest.raises(Refusal) as caught_unknown:
        approvals.propose(b.engine, REGISTRY.contracts["map_ledger_accounts"],
                          {"rows": [{"account": "No such account", "target": "Anything"}]},
                          company_id=b.company)
    assert caught_unknown.value.code == "account_unknown"
    with b.engine.connect() as conn:
        listed = REGISTRY.contracts["list_ledger_account_map"].run(
            b.ctx(conn), REGISTRY.contracts["list_ledger_account_map"].input_model())
    assert [(r["number"], r["target"]) for r in listed.data["mapped"]] == [("4100", "Sales income")]
    assert "4100" not in [r["number"] for r in listed.data["unmapped"]]
    assert listed.data["unmapped"]  # the sale's other accounts still have unbatched postings


def test_journal_csv_unchanged(engine):
    from erpclaw_core import journal_export
    from erpclaw_export.areas import _journal, csv_text

    b = _books(engine)
    _sale(b)
    with b.engine.connect() as conn:
        header, rows = _journal(b.ctx(conn), date(2026, 1, 1), date(2026, 12, 31))
        ours = csv_text(header, rows)
        company_name = conn.execute(select(m.company.c.name).where(
            m.company.c.id == b.company)).scalar_one()
        target = data_root() / "exports" / "journal-baseline-check.csv"
        target.parent.mkdir(parents=True, exist_ok=True)
        journal_export.export_journal(conn, target, from_date="2026-01-01", to_date="2026-12-31",
                                      company_name=company_name)
        theirs = target.read_text()
    assert ours == theirs
    assert ours.startswith(",".join(journal_export.HEADER) + "\n")


def test_the_closing_and_opening_postings(engine):
    b = _books(engine)
    _, opening = b.run("record_opening_position",
                       customer_lines=[{"customer": "Hooli", "amount": "75.00",
                                        "old_reference": "OLD-9"}])
    assert opening.status == "committed", opening.text
    # a profit-or-loss journal in 2025, then the real year-end close of 2025
    with b.engine.begin() as conn:
        ctx = b.ctx(conn)
        expense = ledger.account_by_number(ctx, "6100")["id"]
        sales = ledger.account_by_number(ctx, "4100")["id"]
        amount = Decimal("30.00")
        ledger.post(ctx, date(2025, 3, 10), "journal", new_id(),
                    [ledger.Line(expense, debit=amount), ledger.Line(sales, credit=amount)])
        fy2025 = conn.execute(select(m.fiscal_year.c.id).where(
            m.fiscal_year.c.company_id == b.company, m.fiscal_year.c.label == 2025)).scalar_one()
        ledger.lock_through(ctx, date(2025, 12, 31))
        ledger.close_year(ctx, fy2025)
    _sale(b)
    with b.engine.connect() as conn:
        opening_id = conn.execute(select(m.posting.c.id).where(
            m.posting.c.company_id == b.company, m.posting.c.voucher_type == "opening")).scalar_one()
        closing_id = conn.execute(select(m.posting.c.id).where(
            m.posting.c.company_id == b.company,
            m.posting.c.voucher_type == "year_end_close")).scalar_one()
        all_ids = set(conn.execute(select(m.posting.c.id).where(
            m.posting.c.company_id == b.company)).scalars())
    _map_all(b)
    card = _make(b)
    text = " ".join(text for _label, text in card.card["lines"])
    assert "1 year-end closing postings" in text
    assert "1 opening postings" in text
    made = approvals.approve(b.engine, card.approval_id, card.digest)
    assert made.status == "committed", made.text
    assert made.data["postings"] == len(all_ids) - 2  # everything but the close and the opening
    b.run("confirm_ledger_batch", batch=made.data["number"])
    _, with_opening = b.run("make_ledger_batch", include_opening=True)
    assert with_opening.status == "committed", with_opening.text
    assert with_opening.data["postings"] == 1  # the opening posting alone; the close still stays out
    numbers = {r["id"]: r["number"] for r in _batches(b)}
    with b.engine.connect() as conn:
        membership = {(numbers[r.batch_id], r.posting_id) for r in conn.execute(
            select(lt.batch_posting.c.batch_id, lt.batch_posting.c.posting_id).where(
                lt.batch_posting.c.company_id == b.company)).all()}
    batched = {posting_id for _number, posting_id in membership}
    assert closing_id not in batched
    assert batched == (all_ids - {closing_id})
    assert (with_opening.data["number"], opening_id) in membership
    assert sum(1 for _number, posting_id in membership if posting_id == opening_id) == 1


@pytest.mark.parametrize("today, locked_through, says, next_action", [
    ("2028-01-05", None,
     ("There is no accounting period for today, 2028-01-05.", "Open the next fiscal year"),
     "open_fiscal_year"),
    ("2026-12-31", date(2026, 12, 31),
     ("The period 2026-12-01 to 2026-12-31, which holds today, 2026-12-31, is locked.",
      "on or after 2027-01-01"), None),
    ("2027-12-31", date(2027, 12, 31),
     ("The period 2027-12-01 to 2027-12-31, which holds today, 2027-12-31, is locked.",
      "Open the next fiscal year", "on or after 2028-01-01"), "open_fiscal_year"),
])
def test_a_refusal_for_today_says_why_and_what_to_do(engine, monkeypatch, today, locked_through, says,
                                                      next_action):
    monkeypatch.setenv("ERPCLAW_TODAY", "2026-12-15")
    b = _books(engine)
    _sale(b)
    _map_all(b)
    if locked_through is not None:
        with b.engine.begin() as conn:
            ledger.lock_through(b.ctx(conn), locked_through)
    monkeypatch.setenv("ERPCLAW_TODAY", today)
    with pytest.raises(Refusal) as caught:
        _make(b, up_to="2026-12-31")
    assert caught.value.code == ("no_period" if locked_through is None else "period_closed")
    assert caught.value.data.get("next_action") == next_action
    for words in (*says, "numbered by the day it is made"):
        assert words in caught.value.message
    assert _batches(b) == []


def test_the_file_shows_on_the_exports_page(engine):
    from erpclaw_books_server.exports import list_exports, read_export

    b = _books(engine)
    _sale(b)
    _map_all(b)
    _, made = b.run("make_ledger_batch")
    assert made.status == "committed", made.text
    names = [r["name"] for r in list_exports()]
    assert made.data["file_name"] in names
    payload = read_export(made.data["file_name"])
    assert payload == (data_root() / "exports" / made.data["file_name"]).read_bytes()
    with zipfile.ZipFile(io.BytesIO(payload)) as bundle:
        assert bundle.namelist() == [f"journal-{made.data['number']}.csv"]


def test_a_posting_goes_into_one_batch_only(engine):
    b = _books(engine)
    _sale(b)
    _map_all(b)
    _, made = b.run("make_ledger_batch")
    assert made.status == "committed", made.text
    with b.engine.connect() as conn:
        first = conn.execute(select(lt.batch_posting.c.batch_id, lt.batch_posting.c.posting_id).where(
            lt.batch_posting.c.company_id == b.company)).first()
    with pytest.raises(DBAPIError):
        with b.engine.begin() as conn:
            conn.execute(lt.batch_posting.insert().values(
                id=new_id(), company_id=b.company, batch_id=first.batch_id,
                posting_id=first.posting_id))


@pytest.mark.postgres_only("roles and grants")
def test_the_runtime_login_keeps_the_batch_digest(engine, runtime_login):
    b = _books(engine)
    _sale(b)
    _map_all(b)
    _, made = b.run("make_ledger_batch")
    assert made.status == "committed", made.text
    rt = make_engine(runtime_login)
    try:
        target = lt.batch.c.company_id == b.company
        with rt.begin() as conn:
            with pytest.raises(DBAPIError, match="permission denied"), conn.begin_nested():
                conn.execute(lt.batch.update().where(target).values(digest="0" * 64))
            with pytest.raises(DBAPIError, match="permission denied"), conn.begin_nested():
                conn.execute(lt.batch.delete().where(target))
            with pytest.raises(DBAPIError, match="permission denied"), conn.begin_nested():
                conn.execute(lt.batch_posting.delete().where(
                    lt.batch_posting.c.company_id == b.company))
            conn.execute(lt.batch.update().where(target).values(status="confirmed"))
            assert conn.execute(select(lt.batch.c.status).where(target)).scalar_one() == "confirmed"
    finally:
        rt.dispose()


def test_the_downgrade_keeps_a_batch(engine):
    from alembic.migration import MigrationContext
    from alembic.operations import Operations
    from sqlalchemy import inspect

    b = _books(engine)
    _sale(b)
    _map_all(b)
    _, made = b.run("make_ledger_batch")
    assert made.status == "committed", made.text
    load_plugins()
    script = next(s for s in branch_scripts(REGISTRY.plugins["ledger_link"].migrations)
                  if s.revision == "ll_0001_batches")
    with engine.begin() as conn:
        with pytest.raises(RuntimeError), conn.begin_nested():
            with Operations.context(MigrationContext.configure(conn)):
                script.module.downgrade()
    with engine.connect() as conn:
        assert "ll_batch" in inspect(conn).get_table_names()
        assert conn.execute(select(lt.batch.c.number).where(
            lt.batch.c.company_id == b.company)).all()


def test_approving_twice_writes_once(engine):
    b = _books(engine)
    _sale(b)
    _map_all(b)
    card = _make(b)
    first = approvals.approve(b.engine, card.approval_id, card.digest)
    assert first.status == "committed", first.text
    files_before = sorted(p.name for p in (data_root() / "exports").glob("ledger-*.zip"))
    again = approvals.approve(b.engine, card.approval_id, card.digest)
    assert again.status == "committed", again.text
    assert again.data["number"] == first.data["number"]
    assert again.data["file_name"] == first.data["file_name"]
    assert len(_batches(b)) == 1
    assert sorted(p.name for p in (data_root() / "exports").glob("ledger-*.zip")) == files_before


def test_the_preview_takes_no_number(engine):
    b = _books(engine)
    _sale(b)
    _map_all(b)
    with b.engine.connect() as conn:
        before = conn.execute(select(m.number_series.c.fiscal_year, m.number_series.c.next_value).where(
            m.number_series.c.company_id == b.company, m.number_series.c.series == "LB")).all()
    card = _make(b)
    assert card.status == "card", card.text
    with b.engine.connect() as conn:
        after = conn.execute(select(m.number_series.c.fiscal_year, m.number_series.c.next_value).where(
            m.number_series.c.company_id == b.company, m.number_series.c.series == "LB")).all()
    assert after == before
    shown_file = dict(card.card["lines"])["File"]
    made = approvals.approve(b.engine, card.approval_id, card.digest)
    assert made.status == "committed", made.text
    assert made.data["file_name"] == shown_file


def test_a_party_rename_after_preview_stales_the_card(engine):
    b = _books(engine)
    _sale(b)
    _map_all(b)
    card = _make(b)
    assert card.status == "card", card.text
    with b.engine.begin() as conn:
        conn.execute(m.party.update().where(m.party.c.company_id == b.company,
                                            m.party.c.name == "Hooli").values(name="Hooli Renamed"))
    stale = approvals.approve(b.engine, card.approval_id, card.digest)
    assert stale.status != "committed"


def _approve(b: Books, card, **kwargs):
    return approvals.approve(b.engine, card.approval_id, card.digest, **kwargs)


def test_a_batch_up_to_a_locked_day_commits(engine):
    b = _books(engine)
    _bill(b)  # dated 2026-01-05, beside the stock received on 2026-01-01
    _sale(b)  # dated today, after the locked month
    with b.engine.begin() as conn:
        ledger.lock_through(b.ctx(conn), date(2026, 1, 31))
    _map_all(b)
    card = _make(b, up_to="2026-01-31")
    assert card.status == "card", card.text
    made = _approve(b, card)
    assert made.status == "committed", made.text
    assert made.data["to_date"] == "2026-01-05" and made.data["postings"] == 2
    assert dict(card.card["lines"])["File"] == made.data["file_name"]


def test_the_card_names_the_free_file_name(engine):
    b = _books(engine)
    _sale(b)
    _map_all(b)
    with b.engine.connect() as conn:
        year = b.ctx(conn).today.year
    exports = data_root() / "exports"
    exports.mkdir(parents=True, exist_ok=True)
    stem = f"ledger-LB-{year}-00001"
    (exports / f"{stem}.zip").write_bytes(b"left behind")
    card = _make(b)
    assert dict(card.card["lines"])["File"] == f"{stem}-2.zip"
    # a name taken between the card and the approval stales the card: it would name the wrong file
    (exports / f"{stem}-2.zip").write_bytes(b"left behind")
    assert _approve(b, card).status != "committed"
    assert _batches(b) == []
    card2 = _make(b)
    assert dict(card2.card["lines"])["File"] == f"{stem}-3.zip"
    made = _approve(b, card2)
    assert made.status == "committed" and made.data["file_name"] == f"{stem}-3.zip", made.text
    assert (exports / f"{stem}.zip").read_bytes() == b"left behind"


def test_nothing_to_take_names_the_kinds_left_out(engine):
    b = Books(engine, "Opening Only Co")
    b.customer("Hooli")
    _, opening = b.run("record_opening_position",
                       customer_lines=[{"customer": "Hooli", "amount": "75.00",
                                        "old_reference": "OLD-1"}])
    assert opening.status == "committed", opening.text
    with pytest.raises(Refusal) as caught:
        _make(b)
    assert caught.value.code == "ll_nothing_to_export"
    assert "Left out: 1 opening postings." in caught.value.args[0]
    assert "already in a batch" not in caught.value.args[0]


def test_an_account_twice_in_one_map_is_refused(engine):
    b = _books(engine)
    with pytest.raises(Refusal) as caught:
        approvals.propose(b.engine, REGISTRY.contracts["map_ledger_accounts"],
                          {"rows": [{"account": "4100", "target": "Sales"},
                                    {"account": "Sales", "target": "Income"}]}, company_id=b.company)
    assert caught.value.code == "ll_account_twice"


@pytest.mark.postgres_only("more than one person in one books file")
def test_writing_a_file_needs_the_export_right(engine):
    b = _books(engine)
    _sale(b)
    _map_all(b)
    with b.engine.begin() as conn:
        token = admin.add_principal(conn, "NoExport", ["view", "draft", "approve", "post"], [b.company])
        person = principals.authenticate(conn, token)
    card = _make(b)
    with pytest.raises(Refusal) as caught:
        _approve(b, card, principal=person)
    assert caught.value.code == "forbidden"
    assert _batches(b) == []
    assert principals.rights_to_approve("export_ledger_batch_again") == ("approve", "post", "export")


def test_approving_the_other_writes_twice_writes_once(engine):
    b = _books(engine)
    _sale(b)

    def card_of(action, **fields):
        return approvals.propose(b.engine, REGISTRY.contracts[action], fields, company_id=b.company)

    def map_rows() -> int:
        with b.engine.connect() as conn:
            return len(conn.execute(select(m.account_map.c.id).where(
                m.account_map.c.company_id == b.company)).all())

    mapping = card_of("map_ledger_accounts",
                      rows=[{"account": a["number"], "target": a["name"]} for a in _used_accounts(b)])
    assert _approve(b, mapping).status == "committed"
    rows_before = map_rows()
    assert _approve(b, mapping).status == "committed"
    assert map_rows() == rows_before
    _, made = b.run("make_ledger_batch")
    number = made.data["number"]
    confirm = card_of("confirm_ledger_batch", batch=number)
    assert _approve(b, confirm).status == "committed"
    assert _approve(b, confirm).status == "committed"
    again = card_of("export_ledger_batch_again", batch=number)
    first = _approve(b, again)
    replay = _approve(b, again)
    assert first.status == "committed" and replay.data["file_name"] == first.data["file_name"]
    assert _batches(b)[0]["export_count"] == 2
    assert len(list((data_root() / "exports").glob("ledger-*-again-*.zip"))) == 1


def test_the_map_read_sorts_the_unmapped_by_number(engine):
    b = _books(engine)
    _sale(b)
    _bill(b)
    with b.engine.connect() as conn:
        listed = REGISTRY.contracts["list_ledger_account_map"].run(
            b.ctx(conn), REGISTRY.contracts["list_ledger_account_map"].input_model())
    numbers = [r["number"] for r in listed.data["unmapped"]]
    assert len(numbers) > 2 and numbers == sorted(numbers)
    assert listed.data["mapped"] == []
