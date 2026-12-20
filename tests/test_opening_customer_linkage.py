"""Customer opening balances are linked to their ledger contribution."""
from datetime import date, timedelta
from decimal import Decimal

import pytest
from sqlalchemy import select

from bookdiff import changes, snapshot
from backup.backup_support import pg_new  # noqa: F401
from erpclaw_core import approvals, ledger, masters, models as m
from erpclaw_core.common import Refusal, company_ctx, new_id
from erpclaw_core.plugins import REGISTRY


@pytest.fixture(autouse=True)
def activated(every_feature):
    pass


def test_opening_customer_rows_share_the_posting_number_and_preserve_details(engine):
    with engine.begin() as conn:
        ctx = company_ctx(conn)
        customers = [masters.create_party(ctx, 'customer', name) for name in ('Customer A', 'Customer B')]
        start = conn.execute(select(m.fiscal_year.c.start_date).where(
            m.fiscal_year.c.company_id == ctx.company_id).order_by(m.fiscal_year.c.start_date)).scalars().first()
    card = approvals.propose(engine, REGISTRY.contracts['record_opening_position'], {
        'bank_lines': [{'account': 'Bank', 'amount': '5000.00'}],
        'customer_lines': [
            {'customer': 'Customer A', 'amount': '1000.00', 'old_reference': 'INV-old-12', 'due_date': '2026-02-01'},
            {'customer': 'Customer B', 'amount': '250.00', 'old_reference': 'Dec statement'}]})
    assert 'INV-old-12' in str(card.card) and '2026-02-01' in str(card.card)
    before = snapshot(engine)
    result = approvals.approve(engine, card.approval_id, card.digest)
    assert result.status == 'committed', result.text
    after = snapshot(engine)
    assert len(changes(before, after)['customer_opening_receivable']['added']) == 2
    with engine.connect() as conn:
        table = m.metadata.tables['customer_opening_receivable']
        items = conn.execute(select(table).order_by(table.c.opening_sequence)).mappings().all()
        posting = conn.execute(select(m.posting).where(m.posting.c.id == result.data['posting_id'])).mappings().one()
        entries = conn.execute(select(m.ledger_entry).where(m.ledger_entry.c.posting_id == posting['id'])).mappings().all()
    assert [item['customer_id'] for item in items] == customers
    assert [item['amount'] for item in items] == [Decimal('1000.00'), Decimal('250.00')]
    assert items[0]['old_reference'] == 'INV-old-12' and items[0]['due_date'] == date(2026, 2, 1)
    assert len({item['source_id'] for item in items}) == 2
    for item in items:
        assert item['source_number'] == posting['memo'] == result.data['number']
        assert item['posting_date'] == start and item['outstanding'] == item['amount'] and item['status'] == 'open'
        [entry] = [entry for entry in entries if entry['line_no'] == item['control_line_no']]
        assert (entry['party_id'], entry['debit']) == (item['customer_id'], item['amount'])


def test_manual_customer_receivable_posting_is_refused_without_writes(engine):
    with engine.begin() as conn:
        ctx = company_ctx(conn)
        customer = masters.create_party(ctx, 'customer', 'Customer A')
        bank = ledger.account_by_type(ctx, 'bank')['id']
        receivable = ledger.account_by_type(ctx, 'receivable')['id']
        when = ctx.today
    before = snapshot(engine)
    with engine.begin() as conn:
        with pytest.raises(Refusal) as exc:
            ledger.post(company_ctx(conn), when, 'journal', new_id(), [
                ledger.Line(bank, debit=Decimal('100.00')),
                ledger.Line(receivable, credit=Decimal('100.00'), party_id=customer)])
        assert exc.value.code == 'receivable_source_not_allowed'
    assert changes(before, snapshot(engine)) == {}


def _opening(engine, amounts):
    with engine.begin() as conn:
        masters.create_party(company_ctx(conn), 'customer', 'Customer A')
    card = approvals.propose(engine, REGISTRY.contracts['record_opening_position'], {
        'bank_lines': [{'account': 'Bank', 'amount': '5000.00'}],
        'customer_lines': [{'customer': 'Customer A', 'amount': amount, 'old_reference': ref}
                           for ref, amount in amounts]})
    result = approvals.approve(engine, card.approval_id, card.digest)
    assert result.status == 'committed', result.text
    return result


@pytest.mark.parametrize('amounts, expected', [
    ([('first', '600.00'), ('second', '400.00')], [('first', Decimal('0')), ('second', Decimal('400'))]),
    ([('second', '400.00'), ('first', '600.00')], [('second', Decimal('0')), ('first', Decimal('400'))]),
])
def test_same_date_customer_items_follow_listed_order(engine, amounts, expected):
    _opening(engine, amounts)
    card = approvals.propose(engine, REGISTRY.contracts['record_payment'], {
        'customer': 'Customer A', 'amount': '600.00'})
    assert expected[0][0] in str(card.card)
    result = approvals.approve(engine, card.approval_id, card.digest)
    assert result.status == 'committed', result.text
    with engine.connect() as conn:
        table = m.metadata.tables['customer_opening_receivable']
        rows = conn.execute(select(table).order_by(table.c.opening_sequence)).mappings().all()
    assert [(r['old_reference'], r['outstanding']) for r in rows] == expected


def test_customer_receipt_excess_is_credit(engine):
    _opening(engine, [('old invoice', '1000.00')])
    card = approvals.propose(engine, REGISTRY.contracts['record_payment'], {
        'customer': 'Customer A', 'amount': '1500.00', 'oldest_first': True})
    assert 'old invoice' in str(card.card) and '500.00' in str(card.card)
    result = approvals.approve(engine, card.approval_id, card.digest)
    assert result.status == 'committed', result.text
    with engine.connect() as conn:
        table = m.metadata.tables['customer_opening_receivable']
        item = conn.execute(select(table)).mappings().one()
        payment = m.metadata.tables['sales_payment']
        receipt = conn.execute(select(payment).where(payment.c.number == result.data['number'])).mappings().one()
    assert item['outstanding'] == Decimal('0') and item['status'] == 'paid'
    assert receipt['unallocated'] == Decimal('500.00')


def _assert_opening_control(engine, posting_id):
    from erpclaw_sales import tables
    with engine.connect() as conn:
        item_table = m.metadata.tables['customer_opening_receivable']
        alloc = m.metadata.tables['customer_opening_allocation']
        items = conn.execute(select(item_table).where(item_table.c.posting_id == posting_id)).mappings().all()
        entries = conn.execute(select(m.ledger_entry).where(m.ledger_entry.c.posting_id == posting_id)).mappings().all()
        for item in items:
            line = next(e for e in entries if e['line_no'] == item['control_line_no'])
            live = conn.execute(select(alloc.c.amount).join(tables.payment,
                (tables.payment.c.company_id == alloc.c.company_id) & (tables.payment.c.id == alloc.c.payment_id))
                .where(alloc.c.receivable_id == item['id'], tables.payment.c.status == 'submitted')).scalars().all()
            assert line['party_id'] == item['customer_id']
            assert line['debit'] - sum(live, Decimal('0')) == item['outstanding']


@pytest.mark.parametrize('invoice_offset', [0, 20])
def test_mixed_receipt_and_reversal_restore_persisted_shares(engine, invoice_offset):
    from erpclaw_sales import service, tables

    opening = _opening(engine, [('old invoice', '1000.00')])
    with engine.begin() as conn:
        ctx = company_ctx(conn)
        customer = dict(conn.execute(select(m.party).where(m.party.c.name == 'Customer A')).mappings().one())
        item = dict(conn.execute(select(m.item).where(m.item.c.name == 'Copper Wire')).mappings().one())
        start = conn.execute(select(m.posting.c.posting_date).where(
            m.posting.c.id == opening.data['posting_id'])).scalar_one()
        invoice = service.create_invoice(ctx, customer, [(item, Decimal('10'))], start + timedelta(days=invoice_offset),
                                         rates=[Decimal('40.00')])
    _assert_opening_control(engine, opening.data['posting_id'])
    card = approvals.propose(engine, REGISTRY.contracts['record_payment'], {
        'customer': 'Customer A', 'amount': '1100.00', 'date': str(start + timedelta(days=invoice_offset)),
        'oldest_first': True})
    assert 'old invoice' in str(card.card) and invoice['number'] in str(card.card)
    assert '1000.00' in str(card.card) and '100.00' in str(card.card)
    payment = approvals.approve(engine, card.approval_id, card.digest)
    assert payment.status == 'committed', payment.text
    assert approvals.read_back(engine, payment.operation_key).text == payment.text
    with engine.connect() as conn:
        receivable = m.metadata.tables['customer_opening_receivable']
        allocation = m.metadata.tables['customer_opening_allocation']
        assert conn.execute(select(receivable.c.outstanding)).scalar_one() == Decimal('0')
        assert conn.execute(select(tables.invoice.c.outstanding).where(
            tables.invoice.c.id == invoice['id'])).scalar_one() == Decimal('300.00')
        assert conn.execute(select(allocation.c.amount)).scalar_one() == Decimal('1000.00')
    _assert_opening_control(engine, opening.data['posting_id'])
    reverse = approvals.propose(engine, REGISTRY.contracts['reverse_payment'], {'payment': payment.data['number']})
    assert 'old invoice' in str(reverse.card) and invoice['number'] in str(reverse.card)
    result = approvals.approve(engine, reverse.approval_id, reverse.digest)
    assert result.status == 'committed', result.text
    _assert_opening_control(engine, opening.data['posting_id'])
    with engine.connect() as conn:
        assert conn.execute(select(receivable.c.outstanding)).scalar_one() == Decimal('1000.00')
        assert conn.execute(select(tables.invoice.c.outstanding).where(
            tables.invoice.c.id == invoice['id'])).scalar_one() == Decimal('400.00')
        assert conn.execute(select(allocation.c.amount)).scalar_one() == Decimal('1000.00')
        assert conn.execute(select(tables.payment.c.status).where(
            tables.payment.c.number == payment.data['number'])).scalar_one() == 'cancelled'


def test_refused_second_opening_keeps_the_number_series_gapless(engine):
    _opening(engine, [('old invoice', '1000.00')])
    with engine.connect() as conn:
        before = conn.execute(select(m.number_series).where(m.number_series.c.series == 'OP')).mappings().all()
    with pytest.raises(Refusal) as exc:
        approvals.propose(engine, REGISTRY.contracts['record_opening_position'], {
            'customer_lines': [{'customer': 'Customer A', 'amount': '200.00'}]})
    assert exc.value.code == 'opening_already_exists'
    with engine.connect() as conn:
        after = conn.execute(select(m.number_series).where(m.number_series.c.series == 'OP')).mappings().all()
    assert after == before


def test_named_invoice_payment_leaves_opening_item_untouched(engine):
    from erpclaw_sales import service, tables

    opening = _opening(engine, [('old invoice', '1000.00')])
    with engine.begin() as conn:
        ctx = company_ctx(conn)
        customer = dict(conn.execute(select(m.party).where(m.party.c.name == 'Customer A')).mappings().one())
        item = dict(conn.execute(select(m.item).where(m.item.c.name == 'Copper Wire')).mappings().one())
        start = conn.execute(select(m.posting.c.posting_date).where(
            m.posting.c.id == opening.data['posting_id'])).scalar_one()
        invoice = service.create_invoice(ctx, customer, [(item, Decimal('10'))], start, rates=[Decimal('40.00')])
    card = approvals.propose(engine, REGISTRY.contracts['record_payment'], {
        'customer': 'Customer A', 'invoice': invoice['number'], 'amount': '1500.00', 'date': str(start)})
    assert invoice['number'] in str(card.card) and '1100.00' in str(card.card)
    result = approvals.approve(engine, card.approval_id, card.digest)
    assert result.status == 'committed', result.text
    with engine.connect() as conn:
        assert conn.execute(select(m.customer_opening_receivable.c.outstanding)).scalar_one() == Decimal('1000.00')
        assert conn.execute(select(tables.payment.c.unallocated).where(
            tables.payment.c.number == result.data['number'])).scalar_one() == Decimal('1100.00')


@pytest.mark.postgres_only("created databases")
def test_backup_restores_opening_items_and_receipt_allocations(engine, tmp_path, pg_new):
    from erpclaw_core import backup as bk
    from erpclaw_core import backup_reflect as br
    from erpclaw_core import restore_upgrade as ru
    from backup.backup_support import open_target

    _opening(engine, [('old invoice', '1000.00')])
    card = approvals.propose(engine, REGISTRY.contracts['record_payment'], {
        'customer': 'Customer A', 'amount': '200.00', 'oldest_first': True})
    assert approvals.approve(engine, card.approval_id, card.digest).status == 'committed'
    br.backup(engine, tmp_path / 'backup')
    target = pg_new()
    ru.restore(tmp_path / 'backup', target)
    restored = open_target(target)
    try:
        assert bk.book_diff(engine, restored) == []
        with restored.connect() as conn:
            assert conn.execute(select(m.customer_opening_receivable.c.outstanding)).scalar_one() == Decimal('800.00')
            assert conn.execute(select(m.metadata.tables['customer_opening_allocation'].c.amount)).scalar_one() == Decimal('200.00')
    finally:
        restored.dispose()


@pytest.mark.postgres_only("migration history")
def test_upgrade_preserves_old_books_and_adds_both_customer_tables(engine):
    from sqlalchemy import inspect
    from backup.backup_support import upgradeable_books
    from erpclaw_core import migrate

    with engine.connect() as conn:
        customers_before = conn.execute(select(m.party.c.id, m.party.c.name).order_by(m.party.c.id)).all()
    upgradeable_books(engine, core='0018', sales='sales_0003')
    with engine.begin() as conn:
        assert 'customer_opening_receivable' not in inspect(conn).get_table_names()
        migrate.upgrade(conn)
        migrate.upgrade_plugin(conn, 'sales')
        names = set(inspect(conn).get_table_names())
        assert {'customer_opening_receivable', 'customer_opening_allocation'} <= names
        assert conn.execute(select(m.party.c.id, m.party.c.name).order_by(m.party.c.id)).all() == customers_before


def test_core_opening_customer_item_without_sales_installed(engine, monkeypatch):
    from sqlalchemy import inspect
    from conftest import drop_everything
    from erpclaw_core import setup

    drop_everything(engine)
    monkeypatch.setattr(setup, '_install_plugins', lambda conn: None)
    setup.create_company(engine, 'Independent Books')
    with engine.begin() as conn:
        assert 'customer_opening_receivable' in inspect(conn).get_table_names()
        assert 'customer_opening_allocation' not in inspect(conn).get_table_names()
        masters.create_party(company_ctx(conn), 'customer', 'Customer A')
    card = approvals.propose(engine, REGISTRY.contracts['record_opening_position'], {
        'customer_lines': [{'customer': 'Customer A', 'amount': '1000.00'}]})
    result = approvals.approve(engine, card.approval_id, card.digest)
    assert result.status == 'committed', result.text
    with engine.connect() as conn:
        assert conn.execute(select(m.customer_opening_receivable.c.outstanding)).scalar_one() == Decimal('1000.00')
