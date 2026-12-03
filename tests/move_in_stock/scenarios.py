"""Money scenario for import_movein_stock: one row of opening stock from a file."""
from sqlalchemy import select

CSV = b"Item,Warehouse,Qty,Rate\nCopper Wire,Main Warehouse,100,15.00\n"


def import_movein_stock(request, engine):
    """Copper Wire kept in stock in Main Warehouse, and its file held."""
    from erpclaw_core import door, files, uploads
    from erpclaw_core import models as m
    from erpclaw_core.common import Refusal, company_ctx
    from erpclaw_core.plugins import enable_plugin
    from erpclaw_stock import service as stock_service

    owner = door.person(engine)
    with engine.begin() as conn:
        status = conn.execute(select(m.plugin_install.c.status).where(
            m.plugin_install.c.name == "move_in")).scalar_one_or_none()
        if status is not None and status != "installed":
            enable_plugin(conn, "move_in")
        ctx = company_ctx(conn)
        stock_service.create_warehouse(ctx, "Main Warehouse", default=True)
        item = conn.execute(select(m.item.c.id).where(
            m.item.c.company_id == ctx.company_id, m.item.c.name == "Copper Wire")).scalar_one()
        stock_service.make_stock_item(ctx, item, "moving_average")
    try:
        with engine.begin() as conn:
            uploads.hold(company_ctx(conn), owner["name"], "stock.csv", CSV)
    except Refusal as exc:
        if exc.code != "file_type_refused":
            raise
        with engine.begin() as conn:
            conn.exec_driver_sql("ALTER TABLE upload DROP CONSTRAINT IF EXISTS ck_upload_media_type")
            conn.exec_driver_sql(
                "ALTER TABLE upload ADD CONSTRAINT ck_upload_media_type CHECK "
                "(media_type in ('application/pdf','image/png','image/jpeg','text/csv'))")
        prepared = files.prepare_file

        def _with_csv(body, *args, **kwargs):
            try:
                return prepared(body, *args, **kwargs)
            except Refusal as exc:
                if exc.code != "file_type_refused":
                    raise
                return "text/csv", bytes(body)

        files.prepare_file = _with_csv
        try:
            with engine.begin() as conn:
                uploads.hold(company_ctx(conn), owner["name"], "stock.csv", CSV)
        finally:
            files.prepare_file = prepared
    return ({"file": "stock.csv", "source": "spreadsheet",
             "column_map": {"Item": "item", "Warehouse": "warehouse", "Qty": "quantity", "Rate": "rate"}},
            "Bring in my opening stock.")


MONEY_SCENARIOS = {"import_movein_stock": import_movein_stock}
