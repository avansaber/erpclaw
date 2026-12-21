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


@pytest.mark.parametrize("more", [{}, {"taxes": None}, {"taxes": []}], ids=["left-out", "null", "empty-list"])
def test_a_time_bill_that_names_no_tax_still_takes_none(harbor, more):
    _limit(harbor)

    out = harbor.act("bill_project_time", project="Harbor", **more)
    assert out["kind"] == "posted", out
    assert out["data"]["total"] == "960.00"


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
