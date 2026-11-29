"""No-money scenarios for the document address actions: setting the
company profile and a billing address writes one row and posts nothing."""
from __future__ import annotations


def set_company_profile(request, engine):
    return ({"address_line1": "12 Main Street", "city": "Springfield", "country": "US"},
            "Set our address to 12 Main Street, Springfield.")


def set_billing_address(request, engine):
    return ({"customer": "Hooli", "address_line1": "1 Infinite Loop", "city": "Cupertino",
             "country": "US"},
            "Set Hooli's billing address to 1 Infinite Loop, Cupertino.")


NO_MONEY_SCENARIOS = {
    "set_company_profile": set_company_profile,
    "set_billing_address": set_billing_address,
}
