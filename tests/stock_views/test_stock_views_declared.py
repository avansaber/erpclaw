"""The stock views as registered: contracts, services, tool schemas and declarations."""
from __future__ import annotations

import json
from datetime import date


def _original(fn):
    return getattr(fn, "_approval_scope_original", fn)


def test_contracts_have_their_names_effects_and_amounts():
    from erpclaw_stock import stock_views as views

    assert [(c.name, c.effect) for c in views.CONTRACTS] == [("list_stock", "read"), ("stock_vs_books", "read")]
    assert views.LIST_STOCK.amounts == ("on_hand", "reserved", "available", "on_orders", "free_after_orders", "value",
                                      "lot_on_hand", "no_lot_on_hand", "average_cost")
    assert views.STOCK_VS_BOOKS.amounts == ("ledger", "stock_value", "gap")
    assert _original(views.LIST_STOCK.run) is views.list_stock
    assert _original(views.STOCK_VS_BOOKS.run) is views.stock_vs_books
    assert views.ListStock().model_dump() == {"item": None, "warehouse": None, "lot": None, "page": 1}
    assert views.StockVsBooks().model_dump() == {}


def test_tool_schemas_name_the_fields():
    from erpclaw_stock import stock_views as views

    list_schema = views.LIST_STOCK.tool_schema()
    assert list_schema["function"]["name"] == "list_stock"
    assert sorted(list_schema["function"]["parameters"]["properties"]) == ["item", "lot", "page", "warehouse"]
    assert list_schema["function"]["parameters"].get("required", []) == []
    books_schema = views.STOCK_VS_BOOKS.tool_schema()
    assert books_schema["function"]["name"] == "stock_vs_books"
    assert books_schema["function"]["parameters"]["properties"] == {}
    print(f"list_stock schema: {len(json.dumps(list_schema))} chars; "
          f"stock_vs_books schema: {len(json.dumps(books_schema))} chars")


def test_due_work_service_takes_a_date_and_returns_a_count_with_a_summary():
    from erpclaw_stock import expiry_watch as watch

    assert [(s.name, s.effect) for s in watch.SERVICES] == [("due_work", "read")]
    assert watch.DUE_WORK.input_model is watch.DueWorkIn
    assert watch.DUE_WORK.output_model is watch.DueWorkOut
    assert set(watch.DueWorkIn.model_fields) == {"date"}
    assert set(watch.DueWorkOut.model_fields) == {"count", "summary"}
    assert watch.DueWorkIn.model_validate({"date": date(2026, 11, 1)}).date == date(2026, 11, 1)
    assert watch.DueWorkIn.model_validate({}).date is None
    out = watch.DueWorkOut.model_validate({"count": 2, "summary": "2 lots expire within 30 days."})
    assert (out.count, out.summary) == (2, "2 lots expire within 30 days.")


def test_declarations_place_the_tools_and_the_watch():
    from erpclaw_core.declarations import DueWork, ToolPlace
    from erpclaw_stock import expiry_watch as watch
    from erpclaw_stock import stock_views as views

    assert views.DECLARES["tool_areas"] == {"list_stock": ToolPlace(area="stock_setup", place=40),
                                            "stock_vs_books": ToolPlace(area="stock_counts", place=40)}
    assert watch.DECLARES["due_work"] == [DueWork(service="due_work", batches=[])]
