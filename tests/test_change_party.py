"""Approved changes to customers, suppliers and items."""
import json

import pytest
from sqlalchemy import func, select

from erpclaw_core import approvals, masters, models as m
from erpclaw_core.common import Refusal, company_ctx
from erpclaw_core.plugins import REGISTRY


def propose(engine, kind, **args):
    return approvals.propose(engine, REGISTRY.contracts['change_' + kind], args,
                             ownership_check=lambda _: True)


def approve(engine, card):
    return approvals.approve(engine, card.approval_id, card.digest, ownership_check=lambda _: True)


@pytest.fixture
def customer(engine):
    with engine.begin() as conn:
        return masters.create_party(company_ctx(conn), 'customer', 'Copperline Metals',
                                    'orders@copperline.example', 'Leeds')


def test_rename_card_explains_past_documents(engine, customer):
    from decimal import Decimal
    from erpclaw_sales import service, tables
    with engine.begin() as conn:
        ctx = company_ctx(conn)
        party = masters.find_customer(ctx, 'Copperline Metals')
        item = masters.find_item(ctx, 'Copper Wire')
        invoice = service.create_invoice(ctx, party, [(item, Decimal('1'))], ctx.today, submit=False)
    card = propose(engine, 'customer', customer='Copperline Metals', name='Lakeside Parts')
    assert 'past invoices and payments will show the new name' in json.dumps(card.card).lower()
    assert approve(engine, card).status == 'committed'
    with engine.connect() as conn:
        invoice_row = conn.execute(select(tables.invoice).where(tables.invoice.c.id == invoice['id'])).mappings().one()
        assert service.customer_name(company_ctx(conn), invoice_row['customer_id']) == 'Lakeside Parts'


def test_duplicate_and_near_names_are_checked(engine, customer):
    with engine.begin() as conn:
        masters.create_party(company_ctx(conn), 'customer', 'Lakeside Parts')
    with pytest.raises(Refusal) as exc:
        propose(engine, 'customer', customer='Copperline Metals', name='LAKESIDE PARTS')
    assert exc.value.code == 'customer_exists'
    card = propose(engine, 'customer', customer='Copperline Metals', name='Lakeside Part')
    assert card.status == 'card'
    assert any('Lakeside Parts is already a customer' in w for w in card.card['warnings'])
    with pytest.raises(Refusal) as exc:
        propose(engine, 'customer', customer='Copperline Metals', name='Lakeside Part', new_customer=False)
    assert exc.value.code == 'customer_exists'


def test_pending_card_is_reproposed_after_change(engine, customer):
    first = propose(engine, 'customer', customer='Copperline Metals', city='York')
    second = propose(engine, 'customer', customer='Copperline Metals', email='new@example.com')
    assert approve(engine, second).status == 'committed'
    assert approve(engine, first).status == 'superseded'


def test_email_change_does_not_queue_delivery(engine, customer):
    with engine.connect() as conn:
        before = conn.execute(select(func.count()).select_from(m.outbox)).scalar_one()
    card = propose(engine, 'customer', customer='Copperline Metals', email='new@example.com')
    assert 'future' in json.dumps(card.card).lower()
    assert approve(engine, card).status == 'committed'
    with engine.connect() as conn:
        assert conn.execute(select(func.count()).select_from(m.outbox)).scalar_one() == before


def test_card_and_approval_keep_old_and_new_values(engine, customer):
    card = propose(engine, 'customer', customer='Copperline Metals', name='Lakeside Parts',
                   email='new@example.com', city='York')
    shown = json.dumps(card.card, ensure_ascii=False)
    for value in ('Copperline Metals', 'Lakeside Parts', 'orders@copperline.example', 'new@example.com', 'Leeds', 'York', '→'):
        assert value in shown
    assert approve(engine, card).status == 'committed'
    with engine.connect() as conn:
        stored = conn.execute(select(m.approval.c.card_json).where(m.approval.c.id == card.approval_id)).scalar_one()
    for value in ('Copperline Metals', 'Lakeside Parts', 'orders@copperline.example', 'new@example.com', 'Leeds', 'York'):
        assert value in stored


def test_unknown_party_uses_existing_finder(engine):
    with pytest.raises(Refusal) as exc:
        propose(engine, 'customer', customer='Copperline Metals', city='York')
    assert exc.value.code == 'customer_unknown'


def test_card_is_required_and_declining_changes_nothing(engine, customer):
    card = propose(engine, 'customer', customer='Copperline Metals', city='York')
    with engine.connect() as conn:
        assert conn.execute(select(m.party.c.city).where(m.party.c.id == customer)).scalar_one() == 'Leeds'
    approvals.decline(engine, card.approval_id, ownership_check=lambda _: True)
    with engine.connect() as conn:
        assert conn.execute(select(m.party.c.city).where(m.party.c.id == customer)).scalar_one() == 'Leeds'


def test_audit_records_changed_columns(engine, customer):
    card = propose(engine, 'customer', customer='Copperline Metals', city='York')
    assert approve(engine, card).status == 'committed'
    with engine.connect() as conn:
        row = conn.execute(select(m.audit_log).where(m.audit_log.c.action == 'change_customer',
                                                   m.audit_log.c.document_id == customer)).mappings().one()
    assert row['document_type'] == 'party'
    assert json.loads(row['detail']) == {'city': {'old': 'Leeds', 'new': 'York'},
                                        'city_key': {'old': 'leeds', 'new': 'york'}}


def test_combining_marks_are_preserved(engine, customer):
    name = 'Cafe\u0301 Lakeside'
    card = propose(engine, 'customer', customer='Copperline Metals', name=name)
    assert approve(engine, card).status == 'committed'
    with engine.connect() as conn:
        assert conn.execute(select(m.party.c.name).where(m.party.c.id == customer)).scalar_one() == name


def test_supplier_and_item_can_be_changed(engine):
    with engine.begin() as conn:
        ctx = company_ctx(conn)
        supplier = masters.create_party(ctx, 'supplier', 'Copperline Metals')
        item = masters.find_item(ctx, 'Copper Wire')['id']
    for kind, args in [('supplier', {'supplier': 'Copperline Metals', 'city': 'York'}),
                       ('item', {'item': 'Copper Wire', 'name': 'Lakeside Parts'})]:
        assert approve(engine, propose(engine, kind, **args)).status == 'committed'
    with engine.connect() as conn:
        assert conn.execute(select(m.party.c.city).where(m.party.c.id == supplier)).scalar_one() == 'York'
        assert conn.execute(select(m.item.c.name).where(m.item.c.id == item)).scalar_one() == 'Lakeside Parts'


@pytest.mark.postgres_only("roles and grants")
def test_runtime_role_can_change_party_but_not_its_kind(engine, runtime_login, customer):
    from sqlalchemy.exc import DBAPIError
    from erpclaw_core.db import make_engine
    runtime = make_engine(runtime_login)
    try:
        assert approve(runtime, propose(runtime, 'customer', customer='Copperline Metals', city='York')).status == 'committed'
        with pytest.raises(DBAPIError), runtime.begin() as conn:
            conn.execute(m.party.update().where(m.party.c.id == customer).values(kind='supplier'))
    finally:
        runtime.dispose()


def test_old_words_refuse_after_party_is_renamed(engine, customer):
    """Kills approving a stale card against the renamed row."""
    first = propose(engine, 'customer', customer='Copperline Metals', city='York')
    rename = propose(engine, 'customer', customer='Copperline Metals', name='Lakeside Parts')
    assert approve(engine, rename).status == 'committed'
    with engine.connect() as conn:
        before = dict(conn.execute(select(m.party).where(m.party.c.id == customer)).mappings().one())
    outcome = approve(engine, first)
    assert outcome.status == 'superseded' and outcome.card is None
    assert outcome.data['code'] == 'customer_unknown'
    with engine.connect() as conn:
        assert dict(conn.execute(select(m.party).where(m.party.c.id == customer)).mappings().one()) == before
        assert conn.execute(select(m.approval.c.status).where(m.approval.c.id == first.approval_id)).scalar_one() == 'superseded'


def test_unchanged_words_get_current_values_after_another_change(engine, customer):
    """Kills approving a stale card without rechecking the changed party row."""
    first = propose(engine, 'customer', customer='Copperline Metals', city='York')
    other = propose(engine, 'customer', customer='Copperline Metals', email='current@example.com')
    assert approve(engine, other).status == 'committed'
    with engine.connect() as conn:
        before = dict(conn.execute(select(m.party).where(m.party.c.id == customer)).mappings().one())
    outcome = approve(engine, first)
    assert outcome.status == 'superseded' and outcome.card is not None
    assert ['City', 'Leeds → York'] in outcome.card['lines']
    assert before['email'] == 'current@example.com'
    with engine.connect() as conn:
        assert dict(conn.execute(select(m.party).where(m.party.c.id == customer)).mappings().one()) == before
        assert conn.execute(select(m.approval.c.status).where(m.approval.c.id == first.approval_id)).scalar_one() == 'superseded'


def test_customer_email_card_names_current_record_first(engine, customer):
    """Kills an email-only card that omits the current customer name."""
    card = propose(engine, 'customer', customer='Copperline Metals', email='new@example.com')
    assert card.card['lines'][1:3] == [['Customer', 'Copperline Metals'],
                                      ['Email', 'orders@copperline.example → new@example.com']]


def test_customer_city_card_names_current_record_first(engine, customer):
    """Kills a city-only card that omits the current customer name."""
    card = propose(engine, 'customer', customer='Copperline Metals', city='York')
    assert card.card['lines'][1:3] == [['Customer', 'Copperline Metals'], ['City', 'Leeds → York']]


def test_supplier_card_names_current_record_first(engine):
    """Kills a supplier card that omits the current supplier name."""
    with engine.begin() as conn:
        masters.create_party(company_ctx(conn), 'supplier', 'Copperline Metals', city='Leeds')
    card = propose(engine, 'supplier', supplier='Copperline Metals', city='York')
    assert card.card['lines'][1:3] == [['Supplier', 'Copperline Metals'], ['City', 'Leeds → York']]


def test_item_rename_card_names_current_record_first(engine):
    """Kills an item rename card that omits the current item name."""
    card = propose(engine, 'item', item='Copper Wire', name='Lakeside Parts')
    assert card.card['lines'][1:3] == [['Item', 'Copper Wire'], ['Name', 'Copper Wire → Lakeside Parts']]


def test_similar_customer_card_includes_distinguishing_field(engine, customer):
    """Kills a similar customer card that omits its distinguishing field."""
    with engine.begin() as conn:
        masters.create_party(company_ctx(conn), 'customer', 'Copperline Supplies', city='York')
    card = propose(engine, 'customer', customer='Copperline Metals', city='Bath')
    assert card.card['lines'][1] == ['Customer', 'Copperline Metals (Leeds)']


def test_card_name_comes_from_books_not_owner_words(engine, customer):
    """Kills a card that uses the owner's casing instead of the stored name."""
    card = propose(engine, 'customer', customer='copperline metals', city='York')
    assert card.card['lines'][1] == ['Customer', 'Copperline Metals']
