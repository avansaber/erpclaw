"""The chart file import: add, refusals, replace through an export, and the frame's cell checks."""
from __future__ import annotations

from datetime import date
from decimal import Decimal

import pytest
from sqlalchemy import func, select

from erpclaw_core import approvals, ledger
from erpclaw_core import models as m
from erpclaw_core.common import Refusal, company_ctx, new_id
from erpclaw_core.plugins import REGISTRY

from erpclaw_move_in import tables as movein_tables
from move_in_support import hold_csv, plant_batch

THREE = ("number,name,root,role,group,parent,frozen\n"
         "1500,Equipment,asset,,false,1000,false\n"
         "1510,Furniture,asset,,false,1000,false\n"
         "2500,Bank Loan,liability,,false,2000,false\n")

BADPARENT = ("number,name,root,role,group,parent,frozen\n"
             "1520,Orphan Machine,asset,,false,9999,false\n")

DUPE = ("number,name,root,role,group,parent,frozen\n"
        "1520,First Machine,asset,,false,1000,false\n"
        "1520,Second Machine,asset,,false,1000,false\n")

BADHEADER = ("no,name,root,role,group,parent,frozen\n"
             "1520,First Machine,asset,,false,1000,false\n")

PERSON = "owner"


def _hold(engine, name="chart.csv", text=THREE):
    return hold_csv(engine, PERSON, name, text.encode())


def _propose(engine, args):
    return approvals.propose(engine, REGISTRY.contracts["import_chart"], args)


def _approve(engine, card):
    out = approvals.approve(engine, card.approval_id, card.digest)
    assert out.status == "committed", (out.status, out.text)
    return out


def _count(engine):
    with engine.connect() as conn:
        return conn.execute(select(func.count()).select_from(m.account)).scalar_one()


def _post_one(engine):
    with engine.begin() as conn:
        ctx = company_ctx(conn)
        debit = ledger.account_by_number(ctx, "6300")["id"]
        credit = ledger.account_by_number(ctx, "1100")["id"]
        ledger.post(ctx, date(2026, 10, 26), "journal", f"seed-{new_id()[:8]}",
                    [ledger.Line(debit, debit=Decimal("10.00")),
                     ledger.Line(credit, credit=Decimal("10.00"))])


def _export_csv(engine):
    contract = REGISTRY.contracts["export_chart"]
    with engine.begin() as conn:
        ctx = company_ctx(conn)
        return contract.run(ctx, contract.input_model.model_validate({})).data["csv"]


def _lines(card):
    return {label: value for label, value in card.card["lines"]}


def test_add_three_accounts_is_batch_one(base_books):
    engine, before = base_books, _count(base_books)
    _hold(engine)
    card = _propose(engine, {"file": "chart.csv", "mode": "add"})
    assert card.status == "card", (card.status, card.text)
    assert card.card["title"] == "Import the chart"
    assert card.card["amounts"] == []
    assert card.card["books"] == ["Nothing is posted."]
    assert card.card.get("filled_in", []) == []
    lines = _lines(card)
    assert lines["File"] == "chart.csv"
    assert lines["Mode"] == "add"
    assert lines["Rows"] == "3 rows: 0 groups, 3 leaves"
    assert lines["Roots"] == "5 roots present"
    assert lines["Row 2"] == "1500 Equipment under 1000 Assets"
    assert lines["Row 3"] == "1510 Furniture under 1000 Assets"
    assert lines["Row 4"] == "2500 Bank Loan under 2000 Liabilities"
    assert "More" not in lines
    assert "Replace" not in card.card["footer"]
    out = _approve(engine, card)
    assert out.text == "Imported 3 accounts from chart.csv as batch 1."
    assert out.data == {"batch": 1, "mode": "add", "accounts": 3}
    assert _count(engine) == before + 3
    with engine.connect() as conn:
        row = conn.execute(select(m.account).where(m.account.c.number == "1500")).mappings().one()
        parent = conn.execute(select(m.account).where(m.account.c.number == "1000")).mappings().one()
        assert row["parent_id"] == parent["id"]
        assert row["is_group"] is False
        batch = conn.execute(select(movein_tables.batch)).mappings().one()
        assert (batch["number"], batch["kind"], batch["mode"], batch["file_name"], batch["row_count"]) == (
            1, "chart", "add", "chart.csv", 3)
        assert batch["column_map"] is None
        kept = conn.execute(select(movein_tables.batch_row.c.row_no, movein_tables.batch_row.c.local_kind,
                                   movein_tables.batch_row.c.label)
                            .order_by(movein_tables.batch_row.c.row_no)).all()
        assert [tuple(r) for r in kept] == [(2, "account", "1500 Equipment"), (3, "account", "1510 Furniture"),
                                            (4, "account", "2500 Bank Loan")]


def test_a_second_kind_is_batch_two(base_books):
    engine = base_books
    _hold(engine)
    card = _propose(engine, {"file": "chart.csv", "mode": "add"})
    out = _approve(engine, card)
    assert out.data["batch"] == 1
    number = plant_batch(engine, kind="balances", name="trial.csv",
                         data=b"Account,Debit,Credit\n1500,5.00,\n3900,,5.00\n",
                         rows=[{"row_no": 2, "local_kind": "account", "label": "1500 Equipment"},
                               {"row_no": 3, "local_kind": "account",
                                "label": "3900 Opening Balance Equity"}],
                         column_map={"Account": "account", "Debit": "debit", "Credit": "credit"})
    assert number == 2


def test_replace_with_a_posting_refuses_first(base_books):
    engine = base_books
    _post_one(engine)
    _hold(engine)
    with pytest.raises(Refusal) as err:
        _propose(engine, {"file": "chart.csv", "mode": "replace"})
    assert err.value.code == "chart_replace_with_postings"


def test_unknown_parent_refuses_with_row_and_number(base_books):
    engine = base_books
    _hold(engine, "badparent.csv", BADPARENT)
    with pytest.raises(Refusal) as err:
        _propose(engine, {"file": "badparent.csv", "mode": "add"})
    assert err.value.code == "chart_parent_missing"
    assert "Row 2" in err.value.message and "9999" in err.value.message


def test_number_twice_in_one_file_refuses(base_books):
    engine = base_books
    _hold(engine, "dupe.csv", DUPE)
    with pytest.raises(Refusal) as err:
        _propose(engine, {"file": "dupe.csv", "mode": "add"})
    assert err.value.code == "chart_duplicate"
    assert "Row 3" in err.value.message and "1520" in err.value.message


def test_wrong_header_refuses_with_the_header(base_books):
    engine = base_books
    _hold(engine, "badheader.csv", BADHEADER)
    with pytest.raises(Refusal) as err:
        _propose(engine, {"file": "badheader.csv", "mode": "add"})
    assert err.value.code == "chart_columns"
    assert "number,name,root,role,group,parent,frozen" in err.value.message


def test_four_refusals_store_no_batch_and_keep_the_count(base_books):
    engine, before = base_books, _count(base_books)
    _post_one(engine)
    _hold(engine)
    _hold(engine, "badparent.csv", BADPARENT)
    _hold(engine, "dupe.csv", DUPE)
    _hold(engine, "badheader.csv", BADHEADER)
    codes = []
    for name, mode in (("chart.csv", "replace"), ("badparent.csv", "add"), ("dupe.csv", "add"),
                       ("badheader.csv", "add")):
        with pytest.raises(Refusal) as err:
            _propose(engine, {"file": name, "mode": mode})
        codes.append(err.value.code)
    assert codes == ["chart_replace_with_postings", "chart_parent_missing", "chart_duplicate", "chart_columns"]
    assert before == 33
    assert _count(engine) == before
    with engine.connect() as conn:
        assert conn.execute(select(movein_tables.batch)).all() == []


def test_add_then_replace_with_the_export_keeps_the_text(base_books):
    engine = base_books
    _hold(engine)
    first = _propose(engine, {"file": "chart.csv", "mode": "add"})
    out = _approve(engine, first)
    assert out.data == {"batch": 1, "mode": "add", "accounts": 3}
    first_csv = _export_csv(engine)
    assert first_csv.splitlines()[0] == "number,name,root,role,group,parent,frozen"
    assert len(first_csv.splitlines()) == 37
    _hold(engine, "export.csv", first_csv)
    second = _propose(engine, {"file": "export.csv", "mode": "replace"})
    assert second.status == "card", (second.status, second.text)
    lines = _lines(second)
    assert lines["Mode"] == "replace"
    assert lines["Rows"] == "36 rows: 6 groups, 30 leaves"
    assert not any(label.startswith("Row ") for label in lines)
    assert second.card["footer"].startswith(
        "Replace keeps every account of the books; it adds 0 new ones.")
    assert second.card["books"] == ["Nothing is posted."]
    assert second.card["amounts"] == []
    out = _approve(engine, second)
    assert out.data["mode"] == "replace"
    assert out.data["accounts"] == 36
    assert out.data["batch"] == 2
    assert _export_csv(engine) == first_csv


def test_header_must_match_exactly(base_books):
    engine = base_books
    _hold(engine, "swapped.csv",
          "name,number,root,role,group,parent,frozen\nEquipment,1500,asset,,false,1000,false\n")
    with pytest.raises(Refusal) as err:
        _propose(engine, {"file": "swapped.csv", "mode": "add"})
    assert err.value.code == "chart_columns"
    assert err.value.message == ("Row 1 must be the header: "
                                 "number,name,root,role,group,parent,frozen.")


def test_short_row_refuses_as_its_empty_cell(base_books):
    engine = base_books
    _hold(engine, "short.csv",
          "number,name,root,role,group,parent,frozen\n"
          "1500,Equipment,asset,,false,1000,false\n"
          "1510,Furniture,asset,,false,1000\n")
    with pytest.raises(Refusal) as err:
        _propose(engine, {"file": "short.csv", "mode": "add"})
    assert err.value.code == "import_row"
    assert err.value.message == "Row 3: the frozen value is empty."


def test_group_and_frozen_take_true_or_false(base_books):
    engine = base_books
    _hold(engine, "maybe.csv",
          "number,name,root,role,group,parent,frozen\n"
          "1500,Equipment,asset,,false,1000,false\n"
          "1510,Furniture,asset,,false,1000,false\n"
          "1520,Lathe,asset,,maybe,1000,false\n")
    with pytest.raises(Refusal) as err:
        _propose(engine, {"file": "maybe.csv", "mode": "add"})
    assert err.value.code == "import_row"
    assert err.value.message == "Row 4: maybe is not one of: true, false."
    _hold(engine, "froze.csv",
          "number,name,root,role,group,parent,frozen\n"
          "1520,Lathe,asset,,false,1000,yes\n")
    with pytest.raises(Refusal) as err:
        _propose(engine, {"file": "froze.csv", "mode": "add"})
    assert err.value.code == "import_row"
    assert err.value.message == "Row 2: yes is not one of: true, false."


def test_unknown_root_names_the_cell(base_books):
    engine = base_books
    _hold(engine, "root.csv",
          "number,name,root,role,group,parent,frozen\n"
          "1500,Equipment,asset,,false,1000,false\n"
          "1510,Furniture,asset,,false,1000,false\n"
          "1520,Lathe,assets,,false,1000,false\n")
    with pytest.raises(Refusal) as err:
        _propose(engine, {"file": "root.csv", "mode": "add"})
    assert err.value.code == "import_row"
    assert err.value.message == "Row 4: assets is not one of: asset, liability, equity, income, expense."


def test_header_only_refuses_as_a_blank_file(base_books):
    engine = base_books
    _hold(engine, "empty.csv", "number,name,root,role,group,parent,frozen\n")
    with pytest.raises(Refusal) as err:
        _propose(engine, {"file": "empty.csv", "mode": "add"})
    assert err.value.code == "import_blank_file"
    assert err.value.message == "The file holds no rows."


def test_a_column_named_twice_refuses_as_the_map(base_books):
    engine = base_books
    _hold(engine, "twice.csv",
          "number,name,root,role,group,parent,number\n"
          "1500,Equipment,asset,,false,1000,1500\n")
    with pytest.raises(Refusal) as err:
        _propose(engine, {"file": "twice.csv", "mode": "add"})
    assert err.value.code == "import_map_unknown"


def test_flags_and_roots_read_in_any_case(base_books):
    engine, before = base_books, _count(base_books)
    _hold(engine, "upper.csv",
          "number,name,root,role,group,parent,frozen\n"
          "1520,Lathe,Asset,,FALSE,1000,False\n")
    card = _propose(engine, {"file": "upper.csv", "mode": "add"})
    assert card.status == "card", (card.status, card.text)
    assert _lines(card)["Row 2"] == "1520 Lathe under 1000 Assets"
    _approve(engine, card)
    assert _count(engine) == before + 1
    with engine.connect() as conn:
        row = conn.execute(select(m.account).where(m.account.c.number == "1520")).mappings().one()
        assert (row["root_type"], row["is_group"], row["frozen"]) == ("asset", False, False)


def test_left_out_mode_is_filled_as_add(base_books):
    engine = base_books
    _hold(engine)
    card = _propose(engine, {"file": "chart.csv"})
    assert card.status == "card", (card.status, card.text)
    filled = {item["field"]: item["value"] for item in card.card.get("filled_in", [])}
    assert filled.get("mode") == "add"
    assert _lines(card)["Mode"] == "add"
    out = _approve(engine, card)
    assert out.data["mode"] == "add"


def test_same_bytes_twice_refuses_as_imported(base_books):
    engine = base_books
    _hold(engine)
    card = _propose(engine, {"file": "chart.csv", "mode": "add"})
    _approve(engine, card)
    with pytest.raises(Refusal) as err:
        _propose(engine, {"file": "chart.csv", "mode": "add"})
    assert err.value.code == "file_already_imported"


def test_header_matches_the_export():
    from erpclaw_export.areas import CHART_HEADER as EXPORT_HEADER

    from erpclaw_move_in.chart_file import CHART_HEADER

    assert CHART_HEADER == EXPORT_HEADER
    assert CHART_HEADER == ("number", "name", "root", "role", "group", "parent", "frozen")


def test_the_card_shows_twenty_new_rows_then_the_rest(base_books):
    engine = base_books
    rows = "".join(f"15{i:02d},Machine {i},asset,,false,1000,false\n" for i in range(25))
    _hold(engine, "many.csv", "number,name,root,role,group,parent,frozen\n" + rows)
    card = _propose(engine, {"file": "many.csv", "mode": "add"})
    assert card.status == "card", (card.status, card.text)
    lines = _lines(card)
    assert lines["Rows"] == "25 rows: 0 groups, 25 leaves"
    assert [label for label in lines if label.startswith("Row ")] == [f"Row {n}" for n in range(2, 22)]
    assert lines["Row 21"] == "1519 Machine 19 under 1000 Assets"
    assert lines["More"] == "and 5 more rows"


def test_a_group_and_its_child_in_one_file(base_books):
    engine, before = base_books, _count(base_books)
    _hold(engine, "tree.csv", "number,name,root,role,group,parent,frozen\n"
                              "1600,Vehicles,asset,,true,1000,false\n"
                              "1610,Van,asset,,false,1600,false\n")
    card = _propose(engine, {"file": "tree.csv"})
    lines = _lines(card)
    assert lines["Rows"] == "2 rows: 1 group, 1 leaf"
    assert lines["Row 3"] == "1610 Van under 1600 Vehicles"
    out = _approve(engine, card)
    assert out.text == "Imported 2 accounts from tree.csv as batch 1."
    assert _count(engine) == before + 2


def test_more_than_five_hundred_rows_refuses(base_books):
    engine = base_books
    rows = "".join(f"7{i:03d},Cost {i},expense,,false,6000,false\n" for i in range(501))
    _hold(engine, "big.csv", "number,name,root,role,group,parent,frozen\n" + rows)
    with pytest.raises(Refusal) as err:
        _propose(engine, {"file": "big.csv", "mode": "add"})
    assert err.value.code == "import_too_many"
