"""Bills of materials through the door: saved by card, read back revision by revision, listed by their latest
revision, and a loop refused when it is saved."""
from __future__ import annotations

import pytest
from sqlalchemy import func, select

from erpclaw_manufacturing import tables as t

from kit_books import Kits  # tests/manufacturing is on the path


@pytest.fixture
def kits(engine):
    return Kits(engine)


def stored(kits) -> dict[str, int]:
    with kits.engine.connect() as conn:
        return {table.name: conn.execute(select(func.count()).select_from(table)).scalar_one()
                for table in (t.revision, t.line, t.operation)}


def test_save_and_read_a_bom(kits):
    """Tests 1 and 11: Motor Housing Unit saved from 1 Circuit Board and 2 Copper Wire reads back as revision 1;
    saved again from 2 and 4 it is revision 2, the read by finished item shows revision 2 as the latest, the read of
    revision 1 by its id says it is not, and the list shows Motor Housing Unit at revision 2 with two lines."""
    assert kits.read("list_boms")["text"] == "There are no bills of materials."
    first = kits.bom("Motor Housing Unit", ("Circuit Board", "1"), ("Copper Wire", "2"))
    assert first["data"]["rev_no"] == 1
    read = kits.read("get_bom", item="Motor Housing Unit")
    assert read["data"]["revision"] == 1 and read["data"]["latest"] is True
    assert read["data"]["lines"] == [{"component": "Circuit Board", "qty": "1"},
                                     {"component": "Copper Wire", "qty": "2"}]

    card = kits.card("mfg_bom_save", finished_item="Motor Housing Unit", warehouse="Main Warehouse",
                     lines=[{"component": "Circuit Board", "qty": "2"}, {"component": "Copper Wire", "qty": "4"}])
    assert {("Change", "Circuit Board: 1 to 2"), ("Change", "Copper Wire: 2 to 4")} <= set(kits.rows(card))
    assert kits.approve(card)["data"]["rev_no"] == 2
    read = kits.read("get_bom", item="Motor Housing Unit")
    assert (read["data"]["revision"], read["data"]["latest_revision"], read["data"]["latest"]) == (2, 2, True)
    assert read["data"]["lines"] == [{"component": "Circuit Board", "qty": "2"},
                                     {"component": "Copper Wire", "qty": "4"}]
    assert read["text"].splitlines() == [
        "Motor Housing Unit: revision 2 of 2, the latest, made in Main Warehouse, for one unit.",
        "Circuit Board: 2", "Copper Wire: 4"]
    old = kits.read("get_bom", revision=first["data"]["revision_id"])
    assert (old["data"]["revision"], old["data"]["latest"]) == (1, False)
    assert old["data"]["lines"] == [{"component": "Circuit Board", "qty": "1"},
                                    {"component": "Copper Wire", "qty": "2"}]

    listed = kits.read("list_boms")
    assert listed["data"]["boms"] == [{"number": 1, "item": "Motor Housing Unit", "warehouse": "Main Warehouse",
                                       "revision": 2, "revision_id": read["data"]["revision_id"], "lines": 2}]
    assert listed["text"].splitlines() == [
        "Bills of materials (1).", "1. Motor Housing Unit: revision 2, 2 lines, made in Main Warehouse"]
    assert stored(kits) == {"mfg_bom_rev": 2, "mfg_bom_line": 4, "mfg_bom_operation": 2}


def test_a_cycle_is_refused(kits):
    """Test 2: with Motor Housing Unit saved from Circuit Board, saving Circuit Board from Motor Housing Unit is
    refused at the card as a loop, naming it, and nothing is stored; a loop through a third item is refused the same
    way; the self-component refusal stays."""
    kits.bom("Motor Housing Unit", ("Circuit Board", "1"), ("Copper Wire", "2"))
    before = stored(kits)
    refused = kits.refused("mfg_bom_save", finished_item="Circuit Board", warehouse="Main Warehouse",
                           lines=[{"component": "Motor Housing Unit", "qty": "1"}])
    assert refused["code"] == "mfg_bom_cycle"
    assert refused["text"] == ("Circuit Board > Motor Housing Unit > Circuit Board would make a loop: Circuit Board "
                               "is already inside Motor Housing Unit.")
    assert stored(kits) == before

    kits.bom("Copper Wire", ("Circuit Board", "3"))
    refused = kits.refused("mfg_bom_save", finished_item="Circuit Board", warehouse="Main Warehouse",
                           lines=[{"component": "Copper Wire", "qty": "1"}])
    assert refused["code"] == "mfg_bom_cycle"
    assert refused["text"].startswith("Circuit Board > Copper Wire > Circuit Board would make a loop")
    deeper = kits.refused("mfg_bom_save", finished_item="Circuit Board", warehouse="Main Warehouse",
                          lines=[{"component": "Motor Housing Unit", "qty": "1"}])
    assert deeper["code"] == "mfg_bom_cycle"

    same = kits.refused("mfg_bom_save", finished_item="Circuit Board", warehouse="Main Warehouse",
                        lines=[{"component": "Circuit Board", "qty": "1"}])
    assert same["code"] == "mfg_self_component"
    assert stored(kits) == {**before, "mfg_bom_rev": before["mfg_bom_rev"] + 1,
                            "mfg_bom_line": before["mfg_bom_line"] + 1,
                            "mfg_bom_operation": before["mfg_bom_operation"] + 1}
