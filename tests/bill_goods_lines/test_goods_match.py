"""Match tolerances and the clearing maths, with no database.

Quantities, rates and money use fixed synthetic figures; every refusal
text asserted here is the wording the bill shows.
"""
from __future__ import annotations

from datetime import date
from decimal import Decimal
from types import SimpleNamespace

import pytest

from erpclaw_core.common import Refusal
from erpclaw_purchases import bill_goods
from erpclaw_purchases import match as matchbox
from erpclaw_purchases.bills import BillLineInput
from erpclaw_purchases.orders import line_amount

D = Decimal
ITEM = "Copper Widget"
ORDER = "PO-2026-00001"
SUPPLIER = "Harbor Metals"


class _NoRows:
    def mappings(self):
        return self

    def first(self):
        return None

    def all(self):
        return []


def _ctx():
    return SimpleNamespace(conn=SimpleNamespace(execute=lambda *a, **k: _NoRows()),
                            company_id="co", company_name="Co", currency="USD",
                            today=date(2026, 11, 15))


def _line(**fields):
    base = {"account": None, "amount": None, "item": None, "quantity": None, "rate": None,
            "order": None, "receipt": None}
    base.update(fields)
    return BillLineInput(**base)


def test_line_kind_plain_goods_mixed_and_neither():
    assert bill_goods.line_kind(_line(account="Electricity", amount=D("10.00"))) == "service"
    assert bill_goods.line_kind(_line(item=ITEM, quantity=D("2"))) == "goods"
    with pytest.raises(Refusal) as both:
        bill_goods.line_kind(_line(account="Electricity", amount=D("10.00"), item=ITEM,
                                   quantity=D("2")))
    assert both.value.code == "bill_line_mixed"
    with pytest.raises(Refusal) as neither:
        bill_goods.line_kind(_line())
    assert neither.value.code == "bill_line_mixed"
    with pytest.raises(Refusal) as half:
        bill_goods.line_kind(_line(item=ITEM))
    assert half.value.code == "bill_line_mixed"


def test_parse_qty_and_rate_bounds():
    assert bill_goods.parse_qty("6") == D("6")
    assert bill_goods.parse_qty("2.5000") == D("2.5000")
    assert bill_goods.parse_rate("30.00") == D("30.00")
    for bad in ("0", "-1", "1.00001", "words"):
        with pytest.raises(Refusal) as exc:
            bill_goods.parse_qty(bad)
        assert exc.value.code == "bad_quantity"
    for bad in ("0", "-2", "1.00001"):
        with pytest.raises(Refusal) as exc:
            bill_goods.parse_rate(bad)
        assert exc.value.code == "bad_rate"


def test_net_rate_and_line_amount():
    assert bill_goods.net_rate({"amount": D("180.00"), "quantity": D("6")}) == D("30.0000")
    assert line_amount(D("6"), D("30.00"), None, "USD")[1] == D("180.00")
    assert line_amount(D("1"), D("3.3333"), None, "USD")[1] == D("3.33")
    assert bill_goods.rate_spelling(D("60.0000"), "USD") == "60.00"
    assert bill_goods.rate_spelling(D("3.3333"), "USD") == "3.3333"


def test_settings_default_without_a_row(monkeypatch):
    class _FakeWhere:
        def where(self, *args, **kwargs):
            return self

    class _FakeTable:
        class c:
            company_id = "company_id"

        def select(self):
            return _FakeWhere()

    monkeypatch.setattr(matchbox, "metadata",
                        SimpleNamespace(tables={matchbox.TABLE: _FakeTable()}))
    assert matchbox.read_settings(_ctx()) == {"qty_pct": D("0"), "price_pct": D("0"),
                                              "needs_order": False, "needs_receipt": True}


def test_quantity_check_passes_inside_and_fails_with_figures():
    allowed = matchbox.check_quantity(item=ITEM, order=ORDER, ordered=D("10"), received=D("6"),
                                      billed_before=D("0"), this_bill=D("6"), pct=D("0"))
    assert allowed == D("6")
    with pytest.raises(Refusal) as exc:
        matchbox.check_quantity(item=ITEM, order=ORDER, ordered=D("10"), received=D("6"),
                                billed_before=D("0"), this_bill=D("8"), pct=D("0"))
    assert exc.value.code == "bill_outside_tolerance"
    assert exc.value.data.get("next_action") == "set_match_tolerances"
    assert exc.value.message == (
        f"{ITEM} on {ORDER}: ordered 10, received 6, billed 0; this bill 8, "
        "at most 6 may be billed. Receive the rest first, or widen the tolerance.")


def test_quantity_check_honours_a_widened_percentage():
    allowed = matchbox.check_quantity(item=ITEM, order=ORDER, ordered=D("10"), received=D("6"),
                                      billed_before=D("0"), this_bill=D("8"), pct=D("50"))
    assert allowed == D("9")
    with pytest.raises(Refusal):
        matchbox.check_quantity(item=ITEM, order=ORDER, ordered=D("10"), received=D("6"),
                                billed_before=D("0"), this_bill=D("10"), pct=D("50"))


def test_price_check_passes_inside_and_fails_with_figures():
    matchbox.check_price(item=ITEM, order=ORDER, bill_rate=D("30.00"), base_rate=D("30.00"),
                         pct=D("0"), currency="USD")
    with pytest.raises(Refusal) as exc:
        matchbox.check_price(item=ITEM, order=ORDER, bill_rate=D("36.00"), base_rate=D("30.00"),
                             pct=D("0"), currency="USD")
    assert exc.value.code == "bill_outside_tolerance"
    assert exc.value.data.get("next_action") == "set_match_tolerances"
    assert "36.00" in exc.value.message and exc.value.message.count("30.00") == 2
    assert "at most 30.00 may be billed" in exc.value.message
    with pytest.raises(Refusal) as low:
        matchbox.check_price(item=ITEM, order=ORDER, bill_rate=D("24.00"), base_rate=D("30.00"),
                             pct=D("0"), currency="USD")
    assert "at least 30.00 may be billed" in low.value.message


def test_verdict_words():
    assert matchbox.verdict(billed_after=D("6"), base=D("6")) == (
        "within the tolerance: billed 6 of 6 received")
    assert matchbox.verdict(billed_after=D("2"), base=D("10"), received=False) == (
        "within the tolerance: billed 2 of 10 ordered")


def test_clearing_splits_rounding_across_bills():
    first = bill_goods.clearing_for(receipt_value=D("10.00"), accepted=D("3"), returned=D("0"),
                                    returns_value=D("0"), billed_before=D("0"), this_qty=D("1"),
                                    cleared_before=D("0"), currency="USD")
    second = bill_goods.clearing_for(receipt_value=D("10.00"), accepted=D("3"), returned=D("0"),
                                     returns_value=D("0"), billed_before=D("1"), this_qty=D("1"),
                                     cleared_before=first, currency="USD")
    third = bill_goods.clearing_for(receipt_value=D("10.00"), accepted=D("3"), returned=D("0"),
                                    returns_value=D("0"), billed_before=D("2"), this_qty=D("1"),
                                    cleared_before=first + second, currency="USD")
    assert (first, second, third) == (D("3.33"), D("3.34"), D("3.33"))
    assert first + second + third == D("10.00")


def test_clearing_snaps_to_what_is_left_and_goes_on_past_it():
    at_net = bill_goods.clearing_for(receipt_value=D("180.00"), accepted=D("6"), returned=D("2"),
                                     returns_value=D("60.00"), billed_before=D("3"), this_qty=D("1"),
                                     cleared_before=D("90.00"), currency="USD")
    assert at_net == D("30.00")
    past_net = bill_goods.clearing_for(receipt_value=D("180.00"), accepted=D("6"), returned=D("2"),
                                       returns_value=D("60.00"), billed_before=D("4"), this_qty=D("2"),
                                       cleared_before=D("120.00"), currency="USD")
    assert past_net == D("60.00")


def test_clearing_without_accepted_clears_nothing():
    assert bill_goods.clearing_for(receipt_value=D("0"), accepted=D("0"), returned=D("0"),
                                   returns_value=D("0"), billed_before=D("0"), this_qty=D("1"),
                                   cleared_before=D("0"), currency="USD") == D("0.00")
