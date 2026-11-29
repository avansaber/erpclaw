"""purchases_by_vendor: ranked spend per supplier, submitted bills only."""
from __future__ import annotations

import pytest

from erpclaw_core import door


@pytest.fixture
def fresh():
    from conftest import drop_everything, empty_books
    from erpclaw_core.db import mark_demo
    from erpclaw_core.setup import create_company

    eng = empty_books()
    create_company(eng, "Test Co")
    mark_demo(eng)
    yield eng
    drop_everything(eng)
    eng.dispose()


def _owner(engine):
    return door.person(engine)


def _post(engine, action, fields):
    owner = _owner(engine)
    card = door.act(engine, action, fields, owner)
    assert card["kind"] == "card", card
    done = door.approve(engine, card["card_id"], card["digest"], owner)
    assert done["kind"] == "posted", done
    return done


def _supplier(engine, name):
    _post(engine, "add_supplier", {"name": name})


def _bill(engine, supplier, amount, bill_date="2026-03-10", submit=True):
    fields = {"supplier": supplier,
              "lines": [{"account": "Electricity", "amount": amount}],
              "date": bill_date}
    if not submit:
        fields["submit"] = False
    return _post(engine, "record_bill", fields)["data"]["number"]


def _report(engine, **fields):
    return door.act(engine, "get_report", {"report": "purchases_by_vendor", **fields}, _owner(engine))


YEAR = {"kind": "year", "year": 2026}


def test_1_worked_example_ranks_and_totals(fresh):
    _supplier(fresh, "City Power")
    _supplier(fresh, "Berlin Supply")
    _bill(fresh, "City Power", "250.00", "2026-02-10")
    _bill(fresh, "City Power", "250.00", "2026-05-10")
    _bill(fresh, "Berlin Supply", "800.00", "2026-03-10")
    res = _report(fresh, period=YEAR)
    assert res["kind"] == "read"
    assert res["data"]["total"] == "1300.00"
    assert res["data"]["currency"] == "USD"
    assert (res["data"]["from"], res["data"]["to"]) == ("2026-01-01", "2026-12-31")
    assert [(r["supplier"], r["billed"]) for r in res["data"]["rows"]] == [
        ("Berlin Supply", "800.00"),
        ("City Power", "500.00"),
    ]
    assert res["text"] == (
        "1,300.00 spend in 2026 with 2 suppliers; biggest is Berlin Supply at 800.00.\n"
        "  Berlin Supply  800.00\n"
        "  City Power  500.00"
    )
    assert [(a["what"], a["of"], a["value"]) for a in res["amounts"]] == [
        ("total", "spend", "1300.00"),
        ("row", "Berlin Supply", "800.00"),
        ("row", "Berlin Supply", "800.00"),
        ("row", "City Power", "500.00"),
    ]


def test_2_single_bill_is_all_billed(fresh):
    _supplier(fresh, "Solo Supply")
    _bill(fresh, "Solo Supply", "1000.00")
    res = _report(fresh, period=YEAR)
    assert res["kind"] == "read"
    (row,) = res["data"]["rows"]
    assert (row["supplier"], row["billed"]) == ("Solo Supply", "1000.00")
    assert res["data"]["total"] == "1000.00"


def test_3_two_bills_sum_and_draft_excluded(fresh):
    _supplier(fresh, "Solo Supply")
    _bill(fresh, "Solo Supply", "250.00", "2026-02-10")
    _bill(fresh, "Solo Supply", "250.00", "2026-04-10")
    _bill(fresh, "Solo Supply", "999.00", "2026-06-10", submit=False)
    res = _report(fresh, period=YEAR)
    assert res["kind"] == "read"
    (row,) = res["data"]["rows"]
    assert row["billed"] == "500.00"
    assert res["data"]["total"] == "500.00"


def test_4_supplier_filter_limits_rows_and_total(fresh):
    _supplier(fresh, "City Power")
    _supplier(fresh, "Berlin Supply")
    _bill(fresh, "City Power", "250.00")
    _bill(fresh, "Berlin Supply", "800.00")
    res = _report(fresh, period=YEAR, supplier="berlin supply")
    assert res["kind"] == "read"
    assert [(r["supplier"], r["billed"]) for r in res["data"]["rows"]] == [("Berlin Supply", "800.00")]
    assert res["data"]["total"] == "800.00"
    assert "with 1 supplier;" in res["text"]
    unknown = _report(fresh, period=YEAR, supplier="Nobody Here")
    assert unknown["kind"] == "refusal"
    assert unknown["code"] == "supplier_unknown"


def test_5_empty_period_answers_no_entries(fresh):
    _supplier(fresh, "Solo Supply")
    _bill(fresh, "Solo Supply", "1000.00")
    res = _report(fresh, period={"kind": "from_to", "start": "2025-01-01", "end": "2025-12-31"})
    assert res["kind"] == "read"
    assert res["data"]["rows"] == []
    assert res["data"]["total"] == "0"
    assert res["text"] == "No entries in that period."


def test_6_ties_break_by_name(fresh):
    _supplier(fresh, "Zebra Power")
    _supplier(fresh, "Alpha Power")
    _supplier(fresh, "Mango Power")
    _bill(fresh, "Zebra Power", "100.00")
    _bill(fresh, "Alpha Power", "100.00")
    _bill(fresh, "Mango Power", "100.00")
    res = _report(fresh, period=YEAR)
    assert res["kind"] == "read"
    assert [r["supplier"] for r in res["data"]["rows"]] == ["Alpha Power", "Mango Power", "Zebra Power"]
    assert res["data"]["total"] == "300.00"
