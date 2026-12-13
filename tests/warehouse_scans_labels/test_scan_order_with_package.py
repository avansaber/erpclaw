"""Books that already hold one code as a package's barcode and as an item's barcode: the pick scan names the
package first, as it always did, and a stock scan still names the item. The order is unchanged."""
from __future__ import annotations

from datetime import datetime, timezone

from scan_label_books import (binned, order, pack, pick, pick_row, picked, received, refused, with_gizmo)

from erpclaw_core.common import new_id
from erpclaw_core.db import metadata


def _plant_item_code(b, code: str, item: str) -> None:
    """One stock barcode row naming the item and no bin, as a bin's code row names its bin."""
    table = metadata.tables["stock_barcode"]
    with b.engine.begin() as conn:
        conn.execute(table.insert().values(id=new_id(), company_id=b.company, code=code, kind="plain",
                                           item_id=b.ids[item], bin_id=None,
                                           created_at=datetime.now(timezone.utc)))


def test_a_clash_names_the_package_at_a_pick_and_the_item_at_goods_received(engine):
    b = with_gizmo(binned(engine))
    first = picked(b, "Acme Corporation", ("Widget", "10"))
    pack(b, first, ("Widget", "10"), barcode="BOX-1")
    _plant_item_code(b, "BOX-1", "Gizmo")
    number = pick(b, order(b, "Hooli", ("Gizmo", "10")))[1].data["number"]
    assert number == "PK-2026-00002"
    out = refused(b, "confirm_pick", {"pick": number, "scans": ["BOX-1"]})
    assert out.code == "scan_mismatch"
    assert out.args[0] == ("Scan BOX-1 is package PKG-2026-00001, which is not on pick list "
                           "PK-2026-00002; nothing was saved.")
    assert pick_row(b, number)["status"] == "open"
    assert received(b, "Gizmo", "5", rate="40.00", scan="BOX-1") == "GR-2026-00001"
