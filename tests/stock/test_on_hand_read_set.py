"""The on-hand service identifies the stock item it read."""
from types import SimpleNamespace

from erpclaw_stock import service


def test_on_hand_includes_stock_item_read_set(monkeypatch):
    ctx = SimpleNamespace(currency="USD")
    monkeypatch.setattr(service, "stock_item", lambda ctx, item: {"id": "stock-item-id"})
    monkeypatch.setattr(service, "warehouse", lambda ctx, wh: {"id": wh, "name": "Main"})
    monkeypatch.setattr(service, "stock_heads", lambda ctx, item, wh: [])
    monkeypatch.setattr("erpclaw_stock.reservations.free_quantity",
                        lambda ctx, item, wh=None: {"warehouses": [], "read_set": []})
    result = service.stock_on_hand(ctx, "item-id", "warehouse-id")
    assert result["read_set"] == [["stock_item", "stock-item-id"]]


def test_on_hand_change_supersedes_bom_card(engine):
    from datetime import date
    from erpclaw_core import approvals, models as m
    from erpclaw_core.common import company_ctx, new_id
    from erpclaw_core.plugins import REGISTRY, call_service
    from erpclaw_stock import tables as t
    from sqlalchemy import select

    with engine.begin() as conn:
        ctx = company_ctx(conn)
        warehouse = service.create_warehouse(ctx, 'BOM warehouse')
        items = []
        for name in ('ITEM_A', 'COMPONENT_B'):
            item = new_id()
            conn.execute(m.item.insert().values(id=item, company_id=ctx.company_id, name=name,
                                                unit='unit', standard_rate='1'))
            service.make_stock_item(ctx, item, 'fifo')
            items.append(item)
        result = call_service(ctx, 'manufacturing', 'stock.stock_on_hand', {'item': items[1], 'warehouse': warehouse})
        sid = conn.execute(select(t.stock_item.c.id).where(t.stock_item.c.item_id == items[1])).scalar_one()
        assert result['read_set'] == [['stock_item', sid]]
    card = approvals.propose(engine, REGISTRY.contracts['mfg_bom_save'], {
        'finished_item': items[0], 'warehouse': warehouse,
        'lines': [{'component': items[1], 'qty': '1'}]})
    with engine.begin() as conn:
        ctx = company_ctx(conn)
        trusted = service.Trusted('stock read set test')
        service.receive(ctx, new_id(), items[1], warehouse, '1', '1', date(2026, 10, 1), trusted=trusted)
        trusted.verify(ctx)
    outcome = approvals.approve(engine, card.approval_id, card.digest)
    assert outcome.status == 'superseded'
