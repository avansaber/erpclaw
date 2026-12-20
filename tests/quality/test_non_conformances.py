"""Non-conformances, actions and their source documents through the books door."""
from concurrent.futures import ThreadPoolExecutor
from datetime import date, timedelta
from threading import Barrier

import pytest

from alembic import command

from erpclaw_core import approvals
from erpclaw_core.common import Refusal, company_ctx
from erpclaw_core.db import metadata
from erpclaw_core.migrate import config
from erpclaw_core.plugins import REGISTRY, call_service, disable_plugin, is_enabled

from test_inspections import BRACKET, MAIN, TODAY, WARNING, books

DUE = str(date.fromisoformat(TODAY) + timedelta(days=7))
RESOLUTIONS = [
    {"problem": "Check the seal press", "who": "Pat", "due_date": DUE},
    {"problem": "Check the remaining seals", "who": "Jo", "due_date": DUE},
]
RAISE = {"subject": "Torn seals", "details": "Seals tore at the edges."}


def _raise(b, kind, number, **pin):
    return b.play("raise_non_conformance", **RAISE, link_kind=kind, target=number, **pin)["number"]


def _get(b, number):
    return b.read("get_non_conformance", non_conformance=number)


def _play_once(b, action, **fields):
    card = b.card(action, **fields)
    first = b.approve(card)
    assert first["kind"] == "posted", first
    assert b.approve(card)["data"] == first["data"]
    return first["data"], b.bound_tables(card)


def _deliver(b, *, service=False):
    b.receive(BRACKET, "5")
    items = [{"item": BRACKET, "quantity": "5"}]
    if service:
        b.play("add_item", name="Packing advice", kind="service", price="2.00")
        items.append({"item": "Packing advice", "quantity": "1"})
    order = b.play("create_sales_order", customer="Hooli", delivery_date=TODAY, items=items)["number"]
    return order, b.play("deliver_order", order=order)["number"]


def _work_orders(b):
    b.enable("manufacturing")
    b.item("Finished Widget", lot_tracked=True)
    b.receive(BRACKET, "4")
    b.play("mfg_bom_save", finished_item="Finished Widget", warehouse=MAIN,
           lines=[{"component": BRACKET, "qty": "1"}])
    order, other = [b.play("create_work_order", item="Finished Widget", quantity="1")["number"] for _ in range(2)]
    b.play("release_work_order", order=order)
    b.play("complete_work_order", order=order, good="1", lot="FIN-1")
    return order, other


def _offer(data, name):
    return next((entry["fields"] for entry in data["next_cards"] if entry["action"] == name), None)


def test_purchase_complaint_actions_and_open_report(books):
    """1, 2, 8 and 9. One open record per pin, with action status derived from each resolution."""
    receipt = books.purchase()
    before = books.counts()
    fields = {**RAISE, "link_kind": "purchase_receipt", "target": receipt, "line": 1}
    cards = [books.card("raise_non_conformance", **fields) for _ in range(2)]
    ready = Barrier(len(cards), timeout=10)

    def approve(card):
        ready.wait()
        return books.approve(card)

    with ThreadPoolExecutor(max_workers=len(cards)) as pool:
        outcomes = list(pool.map(approve, cards))
    first, = [result for result in outcomes if result["kind"] == "posted"]
    second, = [result for result in outcomes if result.get("code") == "quality_nc_open_exists"]
    card = cards[outcomes.index(first)]
    raised, bound = first["data"], books.bound_tables(card)
    assert books.approve(card)["data"] == raised
    assert raised["number"] in second["text"]
    assert {"purchase_receipt", "purchase_receipt_line", "purchase_order_line", "item", "party"} <= bound
    number = raised["number"]
    assert number.startswith("NC-") and raised["status"] == "open"
    info = _get(books, number)
    assert (info["rejected"], info["reason"]) == ("2", "dented")
    assert _offer(info, "return_to_supplier") == {"receipt": receipt, "lines": [{"line": 1, "item": BRACKET}]}
    assert number in books.refuse("raise_non_conformance", "quality_nc_open_exists", **fields)["text"]
    books.refuse("plan_action", "quality_no_resolution", non_conformance=number, kind="corrective", resolutions=[])
    early_close = books.card("resolve_non_conformance", non_conformance=number)
    planned, bound = _play_once(books, "plan_action", non_conformance=number, kind="corrective",
                                resolutions=RESOLUTIONS)
    assert "quality_non_conformance" in bound
    assert books.approve(early_close)["code"] == "quality_action_open"
    action = planned["number"]
    assert action.startswith("QA-")
    _, bound = _play_once(books, "complete_resolution", action_number=action, position=1, resolution="Replaced the die.")
    assert {"quality_non_conformance", "quality_action", "quality_resolution"} <= bound
    assert books.read("get_action", action_number=action)["status"] == "open"
    assert [a["number"] for a in books.read("list_actions", non_conformance=number, status="open")["actions"]] == [action]
    books.refuse("complete_resolution", "quality_resolution_done", action_number=action, position=1, resolution="Again")
    books.refuse("resolve_non_conformance", "quality_action_open", non_conformance=number)
    report = {"report": "quality_open_non_conformances"}
    row, = books.read("get_report", **report)["rows"]
    assert row["number"] == number
    assert row["actions"] == [{"number": action, "kind": "corrective", "status": "open",
                               "open_resolutions": 1, "next_due_date": DUE}]
    books.play("complete_resolution", action_number=action, position=2, resolution="Checked the batch.")
    closed, bound = _play_once(books, "resolve_non_conformance", non_conformance=number)
    assert {"quality_non_conformance", "quality_action", "quality_resolution"} <= bound
    assert (closed["status"], closed["closed_by"], closed["closed_date"]) == ("resolved", books.owner["name"], TODAY)
    assert books.read("list_actions", kind="corrective", status="completed")["actions"][0]["number"] == action
    resolutions = _get(books, number)["actions"][0]["resolutions"]
    assert [(r["who"], r["position"], r["due_date"], r["completed_date"]) for r in resolutions] == [
        ("Pat", 1, DUE, TODAY), ("Jo", 2, DUE, TODAY)]
    assert books.read("get_report", **report)["rows"] == []
    books.refuse("cancel_non_conformance", "quality_nc_closed", non_conformance=number)
    assert books.counts() == before
    with books.engine.begin() as conn, pytest.raises(RuntimeError, match="would lose quality non-conformance"):
        command.downgrade(config(conn), "quality_0001_inspections")
    books.play("return_to_supplier", receipt=receipt, lines=[{"line": 1, "item": BRACKET, "quantity": "10"}])
    assert books.counts() != before
    assert _offer(_get(books, number), "return_to_supplier") is None


def test_delivery_read_complaint_and_offer(books):
    """3 and 11. A separate sales return changes the books and removes its offer."""
    order, delivery = _deliver(books, service=True)
    with books.engine.connect() as conn:
        ctx = company_ctx(conn)
        doc = call_service(ctx, "quality", "sales.delivery", {"number": delivery})
        assert (doc["number"], doc["order_number"], doc["posting_date"]) == (delivery, order, TODAY)
        line, service = doc["lines"]
        assert (line["line"], line["item"], line["delivered"], line["uninvoiced"], line["warehouse"]) == (
            1, BRACKET, "5", "5", MAIN)
        assert line["id"] and line["order_line_id"] and service["warehouse"] is None
        with pytest.raises(Refusal, match=r"There is no delivery DN-2099-00001\."):
            call_service(ctx, "quality", "sales.delivery", {"number": "DN-2099-00001"})
    before = books.counts()
    n = _raise(books, "delivery", delivery, line=1, item=BRACKET)
    assert _offer(_get(books, n), "record_sales_return") == {"delivery": delivery}
    action = books.play("plan_action", non_conformance=n, kind="preventive", resolutions=RESOLUTIONS[:1])["number"]
    books.play("complete_resolution", action_number=action, position=1, resolution="Added a second seal check.")
    books.play("resolve_non_conformance", non_conformance=n)
    assert books.counts() == before
    books.play("record_sales_return", delivery=delivery, items=[{"item": BRACKET, "quantity": "5"}])
    assert books.counts() != before
    assert _get(books, n)["next_cards"] == []

    invoiced_order, invoiced_delivery = _deliver(books)
    invoice = books.play("create_invoice", customer="Hooli", order=invoiced_order)["number"]
    complaint = _raise(books, "delivery", invoiced_delivery, line=1)
    assert _offer(_get(books, complaint), "create_credit_note") == {"invoice": invoice}
    assert _offer(_get(books, complaint), "record_sales_return") is None
    books.play("create_credit_note", invoice=invoice, items=[{"item": BRACKET, "quantity": "5"}])
    assert _get(books, complaint)["next_cards"] == []


def test_work_order_completion_and_cancelled_source(books):
    """4, 10 and 11. Completion ownership is checked and cancellation suppresses the offer."""
    order, other = _work_orders(books)
    before = books.counts()
    just_order = _raise(books, "work_order", order)
    assert _get(books, just_order)["target_number"] == order
    books.refuse("raise_non_conformance", "quality_pin_mismatch", **RAISE, link_kind="work_order",
                 target=other, lot="FIN-1")
    inspection = books.inspection("Finished Widget", work_order=order, finished_lot="FIN-1")
    n = books.play("raise_non_conformance", **RAISE, inspection=inspection)["number"]
    pin = _get(books, n)
    assert (pin["link_kind"], pin["target_number"], pin["lot"]) == ("work_order", order, "FIN-1")
    assert pin["lot_id"] and pin["inspection"] == inspection
    assert _offer(pin, "move_between_bins") == {"item": "Finished Widget", "warehouse": MAIN}
    assert n != just_order
    qa = books.play("plan_action", non_conformance=n, kind="corrective", resolutions=RESOLUTIONS[:1])["number"]
    books.play("complete_resolution", action_number=qa, position=1, resolution="Adjusted the mold.")
    books.play("resolve_non_conformance", non_conformance=n)
    assert books.counts() == before
    books.play("cancel_work_order", order=order)
    assert _get(books, n)["linked_state"] == "cancelled"
    assert not _get(books, n)["next_cards"]


def test_inspection_pin_survives_stock_and_cancel_freezes_actions(books):
    """5, 7 and 10. Preserve an inspection pin, even off stock, and freeze a cancelled record."""
    number = books.inspection()
    books.play("record_verdict", inspection=number, verdict="reject", note="Chipped")
    receipt_record = _raise(books, "stock_receipt", books.stock_receipt, line=1)
    card = books.card("raise_non_conformance", **RAISE, inspection=number)
    assert card["warnings"].count(WARNING) == 1
    assert books.approve(card)["kind"] == "posted"
    lot_record, = [n for n in books.read("list_non_conformances", status="open", link_kind="lot",
                                          subject="torn")["non_conformances"]]
    lot_number = lot_record["number"]
    assert lot_number != receipt_record
    act = books.play("plan_action", non_conformance=lot_number, kind="preventive",
                     resolutions=RESOLUTIONS[:1])["number"]
    closed, bound = _play_once(books, "cancel_non_conformance", non_conformance=lot_number)
    assert {"quality_non_conformance", "quality_action", "quality_resolution"} <= bound
    assert closed["status"] == "cancelled"
    for action, fields in (("resolve_non_conformance", {"non_conformance": lot_number}),
                           ("plan_action", {"non_conformance": lot_number, "kind": "corrective",
                                            "resolutions": RESOLUTIONS}),
                           ("complete_resolution", {"action_number": act, "position": 1, "resolution": "Done"})):
        books.refuse(action, "quality_nc_closed", **fields)
    assert _get(books, lot_number)["actions"][0]["resolutions"][0]["status"] == "open"
    assert lot_number not in {r["number"] for r in books.read("get_report", report="quality_open_non_conformances")["rows"]}
    before = books.read("get_inspection", inspection=number)
    books.play("reverse_goods_received", delivery=books.stock_receipt)
    new = books.play("raise_non_conformance", **RAISE, inspection=number)["number"]
    live = _get(books, new)
    assert (live["inspection"], live["lot_id"], live["linked_state"]) == (number, before["pin_id"], "no longer on hand")
    assert live["next_cards"] == []
    assert _get(books, receipt_record)["linked_state"] == "reversed"
    assert _get(books, receipt_record)["next_cards"] == []
    assert len(books.read("list_inspections")["inspections"]) == 1


def test_bad_documents_and_owner_apps_off(books):
    """6. Unknown and incomplete pins do not write, and a stored record survives app switch-off."""
    _, delivery = _deliver(books)
    order, _ = _work_orders(books)
    purchase = books.purchase()
    unknowns = [("delivery", "DN-2099-00001", "delivery_unknown", "delivery"),
                ("work_order", "WO-2099-00001", "order_unknown", "work order")]
    for kind, number, code, words in unknowns:
        result = books.refuse("raise_non_conformance", code, **RAISE, link_kind=kind, target=number, line=1)
        assert f"There is no {words} {number}." in result["text"]
    for kind, number in (("purchase_receipt", purchase), ("delivery", delivery)):
        books.refuse("raise_non_conformance", "quality_pin_missing", **RAISE, link_kind=kind, target=number)
    books.refuse("raise_non_conformance", "quality_pin_mismatch", **RAISE, link_kind="purchase_receipt",
                 target=purchase, line=999)
    assert books.read("list_non_conformances")["non_conformances"] == []
    with books.engine.begin() as conn:
        for dependent in ("pos", "shop_link", "maintenance", "warehouse", "sales_documents", "payments"):
            if is_enabled(conn, dependent):
                disable_plugin(conn, dependent)
    for app, kind, number, pin in (("purchases", "purchase_receipt", purchase, {"line": 1}),
                                   ("sales", "delivery", delivery, {"line": 1}),
                                   ("manufacturing", "work_order", order, {}),
                                   ("stock", "stock_receipt", books.stock_receipt, {"line": 1})):
        n = _raise(books, kind, number, **pin)
        if app == "purchases":
            books.play("cancel_purchase_receipt", receipt=number)
            cancelled = _get(books, n)
            assert cancelled["linked_state"] == "cancelled" and cancelled["next_cards"] == []
        # The books can retain owner rows from before the app was disabled.
        with books.engine.begin() as conn:
            disable_plugin(conn, app)
        out = books.act("raise_non_conformance", **RAISE, link_kind=kind, target=number, **pin)
        assert out["kind"] == "switch_on" and out["next_fields"] == {"plugin": app}
        contract = REGISTRY.contracts["raise_non_conformance"]
        with pytest.raises(Refusal, match=f"The {app} app is not enabled") as refused:
            approvals.propose(books.engine, contract, {**RAISE, "link_kind": kind, "target": number, **pin})
        assert refused.value.code == "plugin_not_enabled"
        stored = _get(books, n)
        assert stored["linked_state"] == f"The {app} app is not enabled in these books."
        assert stored["next_cards"] == []
        if app in ("purchases", "sales"):
            books.enable(app)


def test_unknown_non_conformance_and_action_refuse(books):
    """An unissued number is refused by every tool that takes one, and nothing is stored."""
    for action, fields in (("get_non_conformance", {}), ("resolve_non_conformance", {}),
                           ("cancel_non_conformance", {}),
                           ("plan_action", {"kind": "corrective", "resolutions": RESOLUTIONS[:1]})):
        out = books.refuse(action, "quality_unknown_nc", non_conformance="NC-2026-99999", **fields)
        assert "There is no non-conformance NC-2026-99999." in out["text"]
    for action, fields in (("get_action", {}), ("complete_resolution", {"position": 1, "resolution": "Done."})):
        out = books.refuse(action, "quality_unknown_action", action_number="QA-2026-99999", **fields)
        assert "QA-2026-99999" in out["text"]
    assert books.read("list_non_conformances")["non_conformances"] == []
    assert books.read("list_actions")["actions"] == []
