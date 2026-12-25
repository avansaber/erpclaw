"""A pay run that is in the books is not posted again under another company name, run number or map; a run
of near the same time shows as one plain line on the card; an empty list names the companies of the books."""
from __future__ import annotations

from datetime import date
from decimal import Decimal

import pytest
from sqlalchemy import select

from erpclaw_core import approvals
from erpclaw_core.common import Refusal
from erpclaw_core.plugins import REGISTRY
from erpclaw_payroll_import import tables as pt

from test_pay_runs import ADDS, Books, _books, _map, _typed  # noqa: E402

LINE = "In the books for this time"
ONE = {"GROSS": "6110", "TAX": "6120", "NET": "2120", "WH": "2130"}
TWO = {"GROSS": "6110", "TAX": "6110", "NET": "2120", "WH": "2130"}  # a second map, made from memory


def _pay(gross: str) -> list[dict]:
    """A balanced run: wages and tax in, net pay and withholding out."""
    gross = Decimal(gross)
    tax = (gross * Decimal("0.0765")).quantize(Decimal("0.01"))
    held = (gross * Decimal("0.2")).quantize(Decimal("0.01"))
    return [{"code": "GROSS", "debit": str(gross)}, {"code": "TAX", "debit": str(tax)},
            {"code": "NET", "credit": str(gross - held)}, {"code": "WH", "credit": str(held + tax)}]


def _set_map(b: Books, provider: str, codes: dict, adds=None) -> None:
    _, out = b.run("set_payroll_map", provider=provider,
                   rows=[{"code": code, "account": number, "net_pay": code == "NET"} for code, number in codes.items()],
                   add_accounts=adds or [])
    assert out.status == "committed", out.text


def _setup(engine, providers=("Paylark", "PL")) -> Books:
    b = _books(engine)
    _set_map(b, providers[0], ONE, adds=ADDS)
    for provider in providers[1:]:
        _set_map(b, provider, ONE)
    return b


def _send(b: Books, engine, provider: str, run_id: str, day: int, period: tuple[int, int], lines, month=10, **over):
    return _typed(b, engine, lines, provider=provider, run_id=run_id, pay_date=date(2026, month, day).isoformat(),
                  period_start=date(2026, month, period[0]).isoformat(),
                  period_end=date(2026, month, period[1]).isoformat(), **over)


def _post(b: Books, engine, *args, **kwargs):
    card = _send(b, engine, *args, **kwargs)
    out = approvals.approve(b.engine, card.approval_id, card.digest)
    assert out.status == "committed", out.text
    return card, out


def _card_text(card) -> str:
    return " ".join(text for _label, text in card.card["lines"])


def _standing(b: Books) -> list[str]:
    with b.engine.connect() as conn:
        return [r[0] for r in conn.execute(select(pt.pay_run.c.number).where(
            pt.pay_run.c.company_id == b.company, pt.pay_run.c.status == "posted")
            .order_by(pt.pay_run.c.number)).all()]


def _reverse(b: Books, number: str) -> None:
    card = approvals.propose(b.engine, REGISTRY.contracts["reverse_pay_run"], {"run": number}, company_id=b.company)
    assert approvals.approve(b.engine, card.approval_id, card.digest).status == "committed"


OLD, NEW = _pay("1000.00"), _pay("1100.00")
BIG = [{"code": "GROSS", "debit": "5000.00"}, {"code": "TAX", "debit": "382.51"},
       {"code": "NET", "credit": "3911.37"}, {"code": "WH", "credit": "1471.14"}]  # 5,382.51
SPLIT = [{"code": "GROSS", "debit": "600.00"}, {"code": "GROSS", "debit": "400.00"}, *OLD[1:]]
PART_A = [{"code": "GROSS", "debit": "600.00"}, {"code": "TAX", "debit": "45.90"},
          {"code": "NET", "credit": "480.00"}, {"code": "WH", "credit": "165.90"}]
PART_B = [{"code": "GROSS", "debit": "400.00"}, {"code": "TAX", "debit": "30.60"},
          {"code": "NET", "credit": "320.00"}, {"code": "WH", "credit": "110.60"}]

# (case, steps, expected). A step: (provider, run id, pay day, period, lines, another_run), or "undo".
# Expected, for the last step that matters: "refused", "line" (posted, one plain line) or "plain" (posted, no line).
CASES = [
    ("the same file again", [("Paylark", "1001", 15, (1, 15), OLD, False)], "refused"),
    ("another name and number", [("PL", "77", 15, (1, 15), OLD, False)], "refused"),
    ("a second map", [("PL", "77", 15, (1, 15), OLD, False)], "refused"),
    ("one line in two", [("PL", "77", 15, (1, 15), SPLIT, False)], "refused"),
    ("in two parts", [("PL", "77", 15, (1, 15), PART_A, False), ("PL", "78", 15, (1, 15), PART_B, False)], "line"),
    ("the pay day typed 16", [("PL", "77", 16, (1, 15), OLD, False)], "line"),
    ("the period typed to 14", [("PL", "77", 15, (1, 14), OLD, False)], "line"),
    ("the day 16 and the period 2 to 16", [("PL", "77", 16, (2, 16), OLD, False)], "line"),
    ("undo, corrected, then the old file", ["undo", ("Paylark", "1001-B", 15, (1, 15), NEW, False),
                                            ("PL", "77", 15, (1, 15), OLD, False)], "line"),
    ("undo, then the same run", ["undo", ("Paylark", "1002", 15, (1, 15), OLD, False)], "plain"),
    ("the next pay day", [("Paylark", "1002", 31, (16, 31), OLD, False)], "plain"),
    ("a second crew", [("Paylark", "1002", 15, (1, 15), NEW, False)], "line"),
    ("a second crew, the same figures, another_run", [("Paylark", "1002", 15, (1, 15), OLD, True)], "line"),
]


@pytest.mark.parametrize("case,steps,expected", CASES, ids=[c[0] for c in CASES])
def test_the_pay_runs_after_a_run_of_the_same_time(engine, case, steps, expected):
    b = _setup(engine)
    if case == "a second map":
        _set_map(b, "PL", TWO)
    _post(b, engine, "Paylark", "1001", 15, (1, 15), OLD)
    last = None
    for step in steps:
        if step == "undo":
            _reverse(b, "PR-2026-00001")
            continue
        provider, run_id, day, period, lines, another = step
        try:
            card = _send(b, engine, provider, run_id, day, period, lines, another_run=another)
        except Refusal as refusal:
            assert refusal.code in ("pay_run_exists", "pay_run_in_books"), refusal
            last = ("refused", "")
            continue
        out = approvals.approve(b.engine, card.approval_id, card.digest)
        assert out.status == "committed", out.text
        last = ("line" if LINE in _card_text(card) else "plain", _card_text(card))
    assert last is not None and last[0] == expected, last
    if expected == "line":  # the line names the run in the books, never a run that was taken back
        assert "PR-2026-0000" in last[1] and "of Paylark" in last[1]
    if case == "undo, corrected, then the old file":
        assert "PR-2026-00001 of" not in last[1] and "PR-2026-00002 of Paylark" in last[1]


def test_the_refusal_and_the_line_use_the_words_of_the_books(engine):
    b = _setup(engine, providers=("Acme Payroll", "Carolina Pay Service"))
    _post(b, engine, "Acme Payroll", "R-0101", 13, (1, 15), BIG, month=11)
    with pytest.raises(Refusal) as caught:
        _send(b, engine, "Carolina Pay Service", "PR-9", 13, (1, 15), BIG, month=11)
    assert caught.value.code == "pay_run_in_books"
    assert caught.value.args[0] == (
        "This run is in the books already: PR-2026-00001 of Acme Payroll, pay day 13 Nov 2026, "
        "period 1 to 15 Nov, total 5,382.51. If it is another group of people, send another_run.")
    again = _send(b, engine, "Carolina Pay Service", "PR-9", 13, (1, 15), BIG, month=11, another_run=True)
    assert ("In the books for this time: PR-2026-00001 of Acme Payroll, pay day 13 Nov 2026, 5,382.51."
            in _card_text(again))
    assert "5382.51" in [row["value"] if isinstance(row, dict) else row.value for row in again.card["amounts"]]


def test_another_run_posts(engine):
    b = _setup(engine)
    _post(b, engine, "Paylark", "1001", 15, (1, 15), OLD)
    with pytest.raises(Refusal) as caught:
        _send(b, engine, "Paylark", "1002", 15, (1, 15), OLD)
    assert caught.value.code == "pay_run_in_books" and "send another_run" in caught.value.args[0]
    card, out = _post(b, engine, "Paylark", "1002", 15, (1, 15), OLD, another_run=True)
    assert LINE in _card_text(card) and out.data["number"] == "PR-2026-00002"
    assert _standing(b) == ["PR-2026-00001", "PR-2026-00002"]


def test_a_run_taken_back_does_not_count_and_keeps_its_run_number(engine):
    b = _setup(engine)
    _post(b, engine, "Paylark", "1001", 15, (1, 15), OLD)
    _reverse(b, "PR-2026-00001")
    _post(b, engine, "Paylark", "1001-B", 15, (1, 15), NEW)
    card = _send(b, engine, "PL", "77", 15, (1, 15), OLD)  # the old file again: a line, not a refusal
    text = _card_text(card)
    assert LINE in text and "PR-2026-00002 of Paylark" in text and "PR-2026-00001" not in text
    for lines in (OLD, NEW):  # the run number stays used, and the text says so
        with pytest.raises(Refusal) as caught:
            _send(b, engine, "Paylark", "1001", 15, (1, 15), lines)
        assert caught.value.args[0] == "PR-2026-00001 was taken back. Import it again under a new run number."


def test_at_most_five_lines_then_the_rest(engine):
    b = _setup(engine)
    for n in range(6):
        _post(b, engine, "Paylark", f"R-{n}", 15, (1, 15), _pay(f"{1000 + n}.00"))
    card = _send(b, engine, "PL", "77", 15, (1, 15), _pay("2000.00"))
    text = _card_text(card)
    assert text.count(LINE) == 5 and "and 1 more" in text


def test_a_run_that_waits_for_yes_does_not_post_when_the_same_run_went_in(engine):
    b = _setup(engine)
    waiting = _send(b, engine, "Paylark", "1001", 15, (1, 15), OLD)
    _post(b, engine, "PL", "77", 15, (1, 15), OLD)  # the same run, under another name
    try:
        out = approvals.approve(b.engine, waiting.approval_id, waiting.digest)
    except Refusal as refusal:
        assert refusal.code == "pay_run_in_books"
    else:
        assert out.status != "committed", out.text
    assert _standing(b) == ["PR-2026-00001"]


def test_an_empty_list_and_a_missing_map_name_the_companies(engine):
    b = _setup(engine, providers=("Carolina Pay Service",))
    contract = REGISTRY.contracts["list_pay_runs"]

    def listed(**args):
        with b.engine.connect() as conn:
            return contract.run(b.ctx(conn), contract.input_model(**args))

    assert listed(provider="Carolina").text == (
        "No pay runs from Carolina. These books have no pay runs yet.")
    _post(b, engine, "Carolina Pay Service", "1001", 15, (1, 15), OLD)
    out = listed(provider="Carolina")
    assert out.text == "No pay runs from Carolina. These books have runs from: Carolina Pay Service."
    assert out.data["matching"] == 0
    with pytest.raises(Refusal) as caught:
        _send(b, engine, "Carolina", "1002", 31, (16, 31), OLD)
    assert caught.value.code == "pay_unmapped"
    assert caught.value.args[0].endswith("These books have a map for: Carolina Pay Service.")


def test_an_empty_list_with_no_provider_says_why(engine):
    b = _setup(engine, providers=("Carolina Pay Service",))
    contract = REGISTRY.contracts["list_pay_runs"]

    def listed(**args):
        with b.engine.connect() as conn:
            return contract.run(b.ctx(conn), contract.input_model(**args))

    assert listed().text == "These books have no pay runs yet."
    _post(b, engine, "Carolina Pay Service", "1001", 15, (1, 15), OLD)
    out = listed(status="reversed")
    assert out.text == "No pay runs with status reversed. These books have runs from: Carolina Pay Service."
    assert out.data["matching"] == 0
