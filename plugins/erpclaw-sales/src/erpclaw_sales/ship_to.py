"""Set a customer's shipping address for the documents.

One row for each customer beside the billing row, told apart by the row's
kind: setting it posts nothing and changes no order that exists. Each field
left out keeps its stored value. The card, read set and commit are the
billing address's, with the shipping kind; the replay reads the card's
committed outcome.
"""
from __future__ import annotations

from functools import partial

from pydantic import Field

from erpclaw_core.common import Ctx
from erpclaw_core.contracts import Input, WriteContract
from erpclaw_core.declarations import ToolPlace
from erpclaw_core.outcomes import committed_result

from .addresses import commit_billing_address, preview_billing_address, read_set_billing_address


class SetShipToAddress(Input):
    """A customer's shipping address for the documents: where its orders go,
    beside the billing address the invoices show. Each field left out keeps
    its stored value."""
    customer: str = Field(description="Customer name exactly as the owner said it.", max_length=200)
    address_line1: str | None = Field(
        default=None, min_length=1, max_length=200, description="The first line of the shipping address.")
    address_line2: str | None = Field(
        default=None, min_length=1, max_length=200, description="The second line of the shipping address.")
    city: str | None = Field(
        default=None, min_length=1, max_length=100, description="The city of the shipping address.")
    postcode: str | None = Field(
        default=None, min_length=1, max_length=20, description="The postcode of the shipping address.")
    country: str | None = Field(
        default=None, min_length=1,
        description="The 2-letter country code of the shipping address, e.g. US.")

    def takes_no_date(self, ctx: Ctx) -> bool:
        """Setting a shipping address posts nothing, so it takes no date."""
        return True


SHIP_TO_CONTRACT = WriteContract(
    "set_ship_to_address", "sales", "write",
    "Set a customer's shipping address for the documents.",
    SetShipToAddress,
    preview=partial(preview_billing_address, kind="shipping"),
    commit=partial(commit_billing_address, kind="shipping"),
    find_by_operation_key=partial(committed_result, contract="set_ship_to_address"),
    read_set=partial(read_set_billing_address, kind="shipping"),
    amounts=(), moves_money=False, policy_class="routine",
    no_date_reason={"en": "Setting a shipping address posts nothing."})

CONTRACTS = [SHIP_TO_CONTRACT]

DECLARES = {"tool_areas": {"set_ship_to_address": ToolPlace(area="customers_items", place=45)}}
