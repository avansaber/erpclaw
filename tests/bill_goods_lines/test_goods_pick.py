"""The order and receipt pick with synthetic books, with no database.

A fake book holds orders, order lines, receipts and the billed figures;
the tests patch the reading seams to it, so the real pick, tolerance,
clearing and posting code runs without stored rows.
"""
from __future__ import annotations

from datetime import date
from decimal import Decimal
from types import SimpleNamespace

import pytest

from erpclaw_core import masters
from erpclaw_core.common import Refusal
from erpclaw_purchases import bill_goods, line_balance
from erpclaw_purchases import match as matchbox

D = Decimal
ITEM = "Copper Widget"
SUPPLIER = {"id": "supplier-1", "name": "Harbor Metals"}


class FakeBooks:
    def __init__(self):
        self.orders = {}
        self.order_lines = {}
        self.receipts = {}
        self.receipt_lines = {}
        self.billed_order = {}
        self.billed_receipt = {}
        self.cleared_receipt = {}
        self.deliveries = []
        self.settings = {"qty_pct": D("0"), "price_pct": D("0"),
                         "needs_order": False, "needs_receipt": True}

    def order(self, number, status="open", supplier_id="supplier-1"):
        self.orders[number] = {"id": f"order-{number}", "number": number,
                               "supplier_id": supplier_id, "status": status}
        return self.orders[number]

    def order_line(self, order_number, name, qty, amount, line_no=1, account=None):
        order = self.orders[order_number]
        line_id = f"line-{order_number}-{line_no}-{name}"
        self.order_lines[line_id] = {"id": line_id, "order_id": order["id"],
                                     "order_number": order_number, "line_no": line_no,
                                     "item_id": f"item-{name}", "quantity": D(qty),
                                     "amount": D(amount), "account_id": account,
                                     "dimension_set_id": None}
        return self.order_lines[line_id]

    def receipt(self, number, order_number):
        self.receipts[number] = {"id": f"receipt-{number}", "number": number,
                                 "order_id": self.orders[order_number]["id"]}
        return self.receipts[number]

    def receipt_line(self, receipt_number, order_line_id, accepted, value, line_no=1,
                     returned="0"):
        line_id = f"rline-{receipt_number}-{line_no}-{order_line_id}"
        self.receipt_lines[line_id] = {
            "id": line_id, "receipt_id": self.receipts[receipt_number]["id"],
            "receipt_number": receipt_number, "order_line_id": order_line_id,
            "line_no": line_no, "accepted": D(accepted), "returned": D(returned),
            "value": D(value)}
        return self.receipt_lines[line_id]


@pytest.fixture
def books(monkeypatch):
    from decimal import ROUND_HALF_UP
    fake = FakeBooks()
    ctx = SimpleNamespace(company_id="co", company_name="Co", currency="USD",
                          today=date(2026, 11, 15), conn=None)

    def _fake_net_rate(order_line):
        qty = D(order_line.get("quantity") or 0)
        if qty <= 0:
            raise AssertionError("order line has no quantity")
        step = D("0.0001")
        return (D(order_line.get("amount") or 0) / qty).quantize(step, rounding=ROUND_HALF_UP)

    def _fake_totals(ctx, receipt_line_id):
        line = fake.receipt_lines[receipt_line_id]
        accepted = D(line.get("accepted") or 0)
        returned = D(line.get("returned") or 0)
        billed = D(fake.billed_receipt.get(receipt_line_id, D("0")))
        rest = accepted - returned - billed
        value = D(line.get("value") or 0)
        if accepted > 0:
            rate = (value / accepted).quantize(D("0.0001"), rounding=ROUND_HALF_UP)
        else:
            order_line = fake.order_lines[line["order_line_id"]]
            rate = _fake_net_rate(order_line)
        return {"accepted": accepted, "returned": returned, "billed": billed,
                "rest": rest, "rate": rate, "value": value}

    stock_on = {"on": True}
    fake.stock_on = stock_on
    monkeypatch.setattr(bill_goods, "is_enabled", lambda conn, name: stock_on["on"])
    monkeypatch.setattr(bill_goods, "net_rate", _fake_net_rate)
    monkeypatch.setattr(bill_goods, "receipt_line_totals", _fake_totals)
    monkeypatch.setattr(masters, "find_item",
                        lambda ctx, said: {"id": f"item-{said}", "name": said, "kind": "stock"})
    monkeypatch.setattr(bill_goods, "open_order_lines",
                        lambda ctx, supplier_id, item_id: [
                            ln for ln in fake.order_lines.values()
                            if ln["item_id"] == item_id
                            and fake.orders[ln["order_number"]]["supplier_id"] == supplier_id
                            and fake.orders[ln["order_number"]]["status"] not in ("cancelled",
                                                                                 "closed")
                            and fake.billed_order.get(ln["id"], D("0")) < ln["quantity"]])
    def _fake_find_order(ctx, said):
        want = said.strip().upper()
        for order in fake.orders.values():
            if order["number"].upper() == want:
                return dict(order)
        raise Refusal(f"I can't find a purchase order called '{said}'.", "order_unknown")

    def _fake_line_of(ctx, order, item_said, line=None):
        matches = [ln for ln in fake.order_lines.values()
                   if ln["order_id"] == order["id"] and ln["item_id"] == f"item-{item_said}"]
        if line is not None:
            for ln in matches:
                if str(ln.get("line_no")) == str(line):
                    return dict(ln)
            raise Refusal(f"{item_said} is on no line of {order.get('number')}.",
                          "goods_line_no_order")
        if len(matches) == 1:
            return dict(matches[0])
        if len(matches) > 1:
            labels = [str(ln.get("line_no")) for ln in matches]
            raise Refusal(f"More than one line of {order.get('number')} holds {item_said}. "
                          f"Which one?", "line_ambiguous", options=labels)
        raise Refusal(f"{item_said} is on no line of {order.get('number')}.",
                      "goods_line_no_order")

    monkeypatch.setattr(bill_goods, "find_order", _fake_find_order)
    monkeypatch.setattr(bill_goods, "line_of", _fake_line_of)
    monkeypatch.setattr(bill_goods, "_order_lines",
                        lambda ctx, order_id, item_id=None: [
                            ln for ln in fake.order_lines.values() if ln["order_id"] == order_id
                            and (item_id is None or ln["item_id"] == item_id)])
    monkeypatch.setattr(bill_goods, "open_deliveries", lambda ctx, supplier_id: list(fake.deliveries))
    monkeypatch.setattr(bill_goods, "receipt_by_number",
                        lambda ctx, said: next(
                            (dict(receipt) for receipt in fake.receipts.values()
                             if receipt["number"].upper() == said.strip().upper()), None))
    monkeypatch.setattr(bill_goods, "receipt_lines_of",
                        lambda ctx, order_line_id: sorted(
                            [dict(ln) for ln in fake.receipt_lines.values()
                             if ln["order_line_id"] == order_line_id],
                            key=lambda row: (str(row["receipt_number"]), row["line_no"])))
    monkeypatch.setattr(bill_goods, "billed_on_order_line",
                        lambda ctx, line_id: fake.billed_order.get(line_id, D("0")))
    monkeypatch.setattr(bill_goods, "is_service_order_line",
                        lambda ctx, line: bool(line.get("account_id")))
    monkeypatch.setattr(matchbox, "read_settings", lambda ctx: dict(fake.settings))
    monkeypatch.setattr(line_balance, "read", lambda ctx, ids: {})
    return fake, ctx


def _request(line_no=1, item=ITEM, quantity="6", **fields):
    req = {"line_no": line_no, "item": item, "quantity": quantity, "rate": None,
           "order": None, "receipt": None, "dimensions": None}
    req.update(fields)
    return req


def test_single_open_line_is_picked_and_filled_in(books):
    fake, ctx = books
    fake.order("PO-2026-00001")
    fake.order_line("PO-2026-00001", ITEM, "10", "300.00")
    fake.receipt("PRN-2026-00001", "PO-2026-00001")
    line_id = next(iter(fake.order_lines))
    fake.receipt_line("PRN-2026-00001", line_id, "6", "180.00")
    picks, pairs = bill_goods.resolve_all(ctx, SUPPLIER, [_request()], "USD")
    assert len(picks) == 1
    pick = picks[0]
    assert pick.order_number == "PO-2026-00001" and pick.rate == D("30.0000")
    assert pick.amount == D("180.00") and pick.receipt_number == "PRN-2026-00001"
    assert {pair["field"]: pair["value"] for pair in pairs} == {
        "lines.0.order": "PO-2026-00001", "lines.0.receipt": "PRN-2026-00001",
        "lines.0.receipt_line": "1", "lines.0.rate": "30.00"}
    assert pick.verdict == "within the tolerance: billed 6 of 6 received"


def test_two_orders_are_a_question_with_the_numbers_as_choices(books):
    fake, ctx = books
    fake.order("PO-2026-00001")
    fake.order("PO-2026-00002")
    fake.order_line("PO-2026-00001", ITEM, "10", "300.00")
    fake.order_line("PO-2026-00002", ITEM, "10", "300.00")
    with pytest.raises(Refusal) as exc:
        bill_goods.resolve_all(ctx, SUPPLIER, [_request()], "USD")
    assert exc.value.code == "order_ambiguous"
    assert exc.value.options == ["PO-2026-00001", "PO-2026-00002"]
    assert exc.value.data["choices"] == [{"label": "PO-2026-00001", "ref": "PO-2026-00001"},
                                         {"label": "PO-2026-00002", "ref": "PO-2026-00002"}]


def test_no_open_order_is_refused_with_the_named_sentence(books):
    _fake, ctx = books
    with pytest.raises(Refusal) as exc:
        bill_goods.resolve_all(ctx, SUPPLIER, [_request()], "USD")
    assert exc.value.code == "goods_line_no_order"
    assert exc.value.message == (f"{ITEM} is on no open order of Harbor Metals. "
                                 "If the goods were ordered, name the order. If they came without an order, record "
                                 "the delivery first with record_goods_received, then send goods_received with its "
                                 "number.")
    assert exc.value.data["next_action"] == "record_goods_received"


def test_no_open_order_names_the_one_open_delivery(books):
    fake, ctx = books
    fake.deliveries = [{"source_number": "GR-2026-00007", "outstanding": D("1480.50"), "currency": "USD"}]
    with pytest.raises(Refusal) as exc:
        bill_goods.resolve_all(ctx, SUPPLIER, [_request()], "USD")
    assert exc.value.code == "goods_line_no_order"
    assert exc.value.message == (f"{ITEM} is on no open order of Harbor Metals. GR-2026-00007 brought goods, and "
                                 "1,480.50 is still owed on it. Send goods_received GR-2026-00007.")
    fake.deliveries.append({"source_number": "GR-2026-00009", "outstanding": D("12.00"), "currency": "USD"})
    with pytest.raises(Refusal) as exc:
        bill_goods.resolve_all(ctx, SUPPLIER, [_request()], "USD")
    assert exc.value.message == (f"{ITEM} is on no open order of Harbor Metals. If the goods were ordered, name "
                                 "the order. If they came without an order, send goods_received with the number of "
                                 "the delivery: GR-2026-00007 or GR-2026-00009.")
    assert "next_action" not in exc.value.data


def test_five_open_deliveries_are_named_at_most_and_the_stock_app_off_leaves_the_delivery_out(books):
    fake, ctx = books
    fake.deliveries = [{"source_number": f"GR-2026-0000{n}", "outstanding": D("1.00"), "currency": "USD"}
                       for n in range(1, 8)]
    with pytest.raises(Refusal) as exc:
        bill_goods.resolve_all(ctx, SUPPLIER, [_request()], "USD")
    assert exc.value.message.endswith("with the number of the delivery: GR-2026-00001, GR-2026-00002, "
                                      "GR-2026-00003, GR-2026-00004 or GR-2026-00005.")
    fake.stock_on["on"] = False
    for deliveries in ([], fake.deliveries[:2]):
        fake.deliveries = deliveries
        with pytest.raises(Refusal) as exc:
            bill_goods.resolve_all(ctx, SUPPLIER, [_request()], "USD")
        assert exc.value.message == (f"{ITEM} is on no open order of Harbor Metals. If the goods were ordered, "
                                     "name the order.")
        assert "next_action" not in exc.value.data


def test_named_order_paths(books):
    fake, ctx = books
    fake.order("PO-2026-00001")
    fake.order("PO-2026-00002", supplier_id="supplier-9")
    fake.order("PO-2026-00003", status="cancelled")
    line = fake.order_line("PO-2026-00001", ITEM, "10", "300.00")
    fake.receipt("PRN-2026-00001", "PO-2026-00001")
    fake.receipt_line("PRN-2026-00001", line["id"], "10", "300.00")
    picks, pairs = bill_goods.resolve_all(
        ctx, SUPPLIER, [_request(quantity="2", order="PO-2026-00001")], "USD")
    assert picks[0].order_number == "PO-2026-00001"
    assert [pair["field"] for pair in pairs] == ["lines.0.receipt", "lines.0.receipt_line",
                                                 "lines.0.rate"]
    with pytest.raises(Refusal) as other:
        bill_goods.resolve_all(ctx, SUPPLIER, [_request(order="PO-2026-00002")], "USD")
    assert other.value.code == "order_other_supplier"
    with pytest.raises(Refusal) as cancelled:
        bill_goods.resolve_all(ctx, SUPPLIER, [_request(order="PO-2026-00003")], "USD")
    assert cancelled.value.code == "order_cancelled"
    with pytest.raises(Refusal) as unknown:
        bill_goods.resolve_all(ctx, SUPPLIER, [_request(order="PO-2026-00009")], "USD")
    assert unknown.value.code == "order_unknown"


def test_named_receipt_fills_in_no_pair_and_wrong_receipt_refuses(books):
    fake, ctx = books
    fake.order("PO-2026-00001")
    fake.order("PO-2026-00002")
    line = fake.order_line("PO-2026-00001", ITEM, "10", "300.00")
    other = fake.order_line("PO-2026-00002", ITEM, "10", "300.00")
    fake.receipt("PRN-2026-00001", "PO-2026-00001")
    fake.receipt("PRN-2026-00002", "PO-2026-00002")
    fake.receipt_line("PRN-2026-00001", line["id"], "6", "180.00")
    fake.receipt_line("PRN-2026-00002", other["id"], "6", "180.00")
    _picks, pairs = bill_goods.resolve_all(
        ctx, SUPPLIER,
        [_request(quantity="2", order="PO-2026-00001", receipt="PRN-2026-00001")], "USD")
    assert [pair["field"] for pair in pairs] == ["lines.0.rate"]
    with pytest.raises(Refusal) as exc:
        bill_goods.resolve_all(
            ctx, SUPPLIER,
            [_request(quantity="2", order="PO-2026-00001", receipt="PRN-2026-00002")], "USD")
    assert exc.value.code == "receipt_other_order"


def test_oldest_open_receipt_line_wins(books):
    fake, ctx = books
    fake.order("PO-2026-00001")
    line = fake.order_line("PO-2026-00001", ITEM, "10", "300.00")
    fake.receipt("PRN-2026-00001", "PO-2026-00001")
    fake.receipt("PRN-2026-00002", "PO-2026-00001")
    first = fake.receipt_line("PRN-2026-00001", line["id"], "4", "120.00")
    fake.receipt_line("PRN-2026-00002", line["id"], "4", "120.00")
    fake.billed_receipt[first["id"]] = D("4")
    picks, _pairs = bill_goods.resolve_all(ctx, SUPPLIER, [_request(quantity="2")], "USD")
    assert picks[0].receipt_number == "PRN-2026-00002"


def test_nothing_received_refuses_only_when_a_receipt_is_needed(books):
    fake, ctx = books
    fake.order("PO-2026-00001")
    fake.order_line("PO-2026-00001", ITEM, "10", "300.00")
    with pytest.raises(Refusal) as exc:
        bill_goods.resolve_all(ctx, SUPPLIER, [_request(quantity="2")], "USD")
    assert exc.value.code == "receipt_required"
    fake.settings["needs_receipt"] = False
    picks, _pairs = bill_goods.resolve_all(ctx, SUPPLIER, [_request(quantity="2")], "USD")
    assert picks[0].receipt_line_id is None
    assert bill_goods.clear_lines(ctx, picks, "USD")[0] == [D("60.00")]


def test_service_line_posts_to_its_account_and_takes_no_receipt(books):
    fake, ctx = books
    fake.order("PO-2026-00001")
    fake.order_line("PO-2026-00001", ITEM, "2", "120.00", account="account-6200")
    picks, _pairs = bill_goods.resolve_all(ctx, SUPPLIER, [_request(quantity="2")], "USD")
    assert picks[0].service is True and picks[0].receipt_line_id is None
    assert picks[0].amount == D("120.00")
    assert bill_goods.clear_lines(ctx, picks, "USD")[0] == [D("0.00")]
    with pytest.raises(Refusal) as exc:
        bill_goods.resolve_all(ctx, SUPPLIER, [_request(quantity="1", receipt="PRN-2026-00001")],
                               "USD")
    assert exc.value.code == "service_line_no_receipt"


def test_quantity_beyond_allowed_refuses_with_the_bill_total(books):
    fake, ctx = books
    fake.order("PO-2026-00001")
    fake.order_line("PO-2026-00001", ITEM, "10", "300.00")
    line_id = next(iter(fake.order_lines))
    fake.receipt("PRN-2026-00001", "PO-2026-00001")
    fake.receipt_line("PRN-2026-00001", line_id, "6", "180.00")
    with pytest.raises(Refusal) as exc:
        bill_goods.resolve_all(ctx, SUPPLIER, [_request(quantity="8")], "USD")
    assert exc.value.code == "bill_outside_tolerance"
    assert "ordered 10, received 6, billed 0" in exc.value.message
    assert "this bill 8, at most 6 may be billed" in exc.value.message


def test_sent_rate_stands_and_fills_in_no_pair(books):
    fake, ctx = books
    fake.order("PO-2026-00001")
    fake.order_line("PO-2026-00001", ITEM, "10", "300.00")
    line_id = next(iter(fake.order_lines))
    fake.receipt("PRN-2026-00001", "PO-2026-00001")
    fake.receipt_line("PRN-2026-00001", line_id, "10", "300.00")
    picks, pairs = bill_goods.resolve_all(
        ctx, SUPPLIER, [_request(quantity="2", rate="30.00")], "USD")
    assert picks[0].rate == D("30.00") and picks[0].rate_sent is True
    assert "lines.0.rate" not in {pair["field"] for pair in pairs}
