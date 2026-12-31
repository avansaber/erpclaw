"""The cash due of a counter sale rounds a half step up: the cash is never rounded to the even step."""
from tests.pos.scenarios import Counter, TILL


def test_the_cash_due_rounds_half_a_step_up_not_to_even(engine):
    c = Counter(engine).start(setup=False, opened=False)
    c.play("set_up_till", **(TILL | dict(cash_step="0.10")))
    c.session = c.play("open_till_session", till="Front", float_counted="100.00")["number"]
    for rate, due, rounding in (("12.85", "12.90", "0.05"), ("12.95", "13.00", "0.05")):
        sale = c.approve(c.sale(lines=[dict(item="Gift Wrap", quantity="1", rate=rate, taxes=[])],
                                cash_tendered="40.00"))["data"]
        assert (sale["total"], sale["cash_due"], sale["rounding"]) == (rate, due, rounding)
