"""A blank tax name on a project's time bill is refused, never dropped, so that the time is not billed without the
tax. Leaving the taxes out, null and an empty list still name none.

Harbor's books hold 960.00 of unbilled time, a VAT of 10 and a posting limit of 5,000.00.
"""
import pytest
from sqlalchemy import func, select

from erpclaw_core import approvals
from erpclaw_core import models as m
from erpclaw_projects import tables as t
from erpclaw_projects.contracts import billing as billing_module

from test_project_billing import BILL, _invoice_count, harbor  # noqa: F401 (the harbor fixture)

BLANK = "A tax name is blank. Name the tax, or leave it out."
ENDED = "Something changed since that card was made, so nothing was saved: "


def _limit(books):
    books.play("set_policy_limit", amount="5000.00")


def _counts(books) -> list[int]:
    with books.engine.connect() as conn:
        return [conn.scalar(select(func.count()).select_from(table)) for table in (t.billing, m.posting)]


@pytest.mark.parametrize("names", [[""], ["   "], ["\t"], ["VAT", ""], [" ", "VAT"]],
                         ids=["empty", "spaces", "tab", "beside-a-name", "before-a-name"])
def test_a_blank_tax_name_on_a_time_bill_is_refused(harbor, names):
    _limit(harbor)
    before = (_invoice_count(harbor), _counts(harbor))

    out = harbor.act("bill_project_time", **{**BILL, "taxes": names})
    assert (out["kind"], out.get("code"), out.get("field")) == ("refusal", "invalid_field", "taxes"), out
    assert out["text"] == BLANK
    assert (_invoice_count(harbor), _counts(harbor)) == before


NO_TAX_ON_INVOICE = "This invoice adds no tax. If tax is due, name it and ask for a new card."


@pytest.mark.parametrize("more", [{}, {"taxes": None}, {"taxes": []}], ids=["left-out", "null", "empty-list"])
def test_a_time_bill_that_names_no_tax_asks_before_it_takes_none(harbor, more):
    """Books that charge VAT and a bill that names no tax: the card asks, also within the posting limit, and the
    time is billed at 960.00 once the owner says Yes."""
    _limit(harbor)

    out = harbor.act("bill_project_time", project="Harbor", **more)
    assert out["kind"] == "card", out
    assert NO_TAX_ON_INVOICE in out["warnings"]
    no_tax = [row["value"] for row in out["rows"] if row["label"] == "No tax"]
    assert "No tax on any line." in no_tax
    assert ("Time: Build: no tax is set. Give all items that have no tax yet a tax, or set the normal tax of these "
            "books with set_item_tax.") in no_tax
    posted = harbor.approve(out)
    assert posted["kind"] == "posted", posted
    assert posted["data"]["total"] == "960.00"


def test_a_time_bill_that_says_no_tax_asks_too(harbor):
    """"No tax" is its own field. A word that was only sent keeps the Yes."""
    _limit(harbor)

    out = harbor.act("bill_project_time", project="Harbor", no_tax=True)
    assert out["kind"] == "card", out
    assert NO_TAX_ON_INVOICE in out["warnings"]
    assert harbor.approve(out)["data"]["total"] == "960.00"


def test_a_waiting_time_bill_card_with_a_blank_tax_name_ends_with_the_refusal(harbor, monkeypatch):
    with monkeypatch.context() as earlier:  # an older build: other app files, and no check of blank tax names
        earlier.setattr(approvals, "impl_version", lambda contract: "older")
        earlier.setattr(billing_module, "refuse_blank_tax", lambda *args: None)
        card = harbor.card("bill_project_time", **{**BILL, "taxes": [""]})
    before = (_invoice_count(harbor), _counts(harbor))

    out = harbor.approve(card)
    assert (out["kind"], out.get("code")) == ("refusal", "invalid_field"), out
    assert out["text"] == ENDED + BLANK
    assert (_invoice_count(harbor), _counts(harbor)) == before
    assert harbor.play("bill_project_time", **BILL)["data"]["total"] == "1056.00"


def test_time_takes_the_normal_tax_of_the_books_and_the_answer_names_each_line(harbor):
    """Time has no item, so it takes the normal tax of the books: said in the answer, not asked."""
    _limit(harbor)
    harbor.play("set_item_tax", normal_tax=True, taxes=[{"tax": "VAT"}])

    out = harbor.act("bill_project_time", project="Harbor")
    assert out["kind"] == "posted", out
    assert out["data"]["total"] == "1056.00"
    assert out["data"]["tax_notes"] == [
        "Time: Design took the normal tax of the books, VAT.", "Time: Build took the normal tax of the books, VAT."]
    assert " ".join(out["data"]["tax_notes"]) in out["text"]


def test_the_card_of_a_time_bill_says_no_tax_on_any_line_and_the_lasting_way(harbor):
    card = harbor.card("bill_project_time", project="Harbor")
    rows = [(row["label"], row["value"]) for row in card["rows"]]
    assert ("No tax", "No tax on any line.") in rows
    assert NO_TAX_ON_INVOICE in card["warnings"]


def test_a_tax_at_zero_percent_is_a_row_of_the_card_of_a_time_bill_with_its_source(harbor):
    """A tax that is named and charges 0% shows as its own row, with where it came from, and the total stays 960.00."""
    harbor.play("add_tax_rate", name="Zero", kind="sale", rate="0", start="2026-01-01")

    card = harbor.card("bill_project_time", project="Harbor", taxes=["Zero"])
    rows = [(row["label"], row["value"]) for row in card["rows"]]
    assert ("Tax", "Zero on 960.00 = 0.00") in rows
    assert ("Tax source", "Zero, as named: Time: Design, Time: Build") in rows
    posted = harbor.approve(card)
    assert posted["kind"] == "posted", posted
    assert posted["data"]["total"] == "960.00"
