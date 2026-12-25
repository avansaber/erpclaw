"""Core's manifest declarations: the areas it owns, where its contracts sit, its number series, its posting
types, the rights its contracts need, the account roles it owns, its voucher types that change what a party is
owed, and the services it offers other plugins."""
from __future__ import annotations

from . import models as m
from .declarations import AreaDecl, OwedSource, PostingType, RoleDecl, ToolPlace
from .manifest import ServiceDecl

AREAS = [AreaDecl(key="customers_items", words="customers and the items you sell", place=20),
         AreaDecl(key="tags", words="tags such as department or project on ledger lines", place=120),
         AreaDecl(key="company", words="company set-up: profile, people, opening balances", place=130)]

TOOL_AREAS = {
    "add_customer": ToolPlace(area="customers_items", place=10),
    "change_customer": ToolPlace(area="customers_items", place=20),
    "list_customers": ToolPlace(area="customers_items", place=30),
    "add_item": ToolPlace(area="customers_items", place=60),
    "change_item": ToolPlace(area="customers_items", place=70),
    "list_items": ToolPlace(area="customers_items", place=80),
    "add_unit": ToolPlace(area="customers_items", place=90),
    "set_item_units": ToolPlace(area="customers_items", place=100),
    "pay_supplier": ToolPlace(area="purchases", place=70),
    "reverse_supplier_payment": ToolPlace(area="purchases", place=80),
    "add_supplier": ToolPlace(area="purchases", place=90),
    "change_supplier": ToolPlace(area="purchases", place=100),
    "list_suppliers": ToolPlace(area="purchases", place=110),
    "resend_message": ToolPlace(area="invoices", place=160),
    "list_messages": ToolPlace(area="invoices", place=500),
    "add_cash_account": ToolPlace(area="bank", place=20),
    "add_dimension_kind": ToolPlace(area="tags", place=10),
    "add_dimension_value": ToolPlace(area="tags", place=20),
    "freeze_dimension_value": ToolPlace(area="tags", place=30),
    "list_dimensions": ToolPlace(area="tags", place=40),
    "list_tagged_lines": ToolPlace(area="tags", place=50),
    "set_up_company": ToolPlace(area="company", place=10),
    "set_company_profile": ToolPlace(area="company", place=20),
    "set_company_logo": ToolPlace(area="company", place=25),
    "add_person": ToolPlace(area="company", place=30),
    "record_opening_position": ToolPlace(area="company", place=40),
    "set_earlier_books": ToolPlace(area="company", place=45),
    "list_persons": ToolPlace(area="company", place=50),
    "list_audit": ToolPlace(area="company", place=60),
    "change_person": ToolPlace(area="company", place=70),
    "remove_person": ToolPlace(area="company", place=80),
    "add_app": ToolPlace(area="company", place=90),
    "get_company_profile": ToolPlace(area="company", place=500),
    "set_policy_limit": ToolPlace(area="company", place=550),
    "list_policy_limits": ToolPlace(area="company", place=560),
    "withdraw_hosted_consent": ToolPlace(area="company", place=570),
}

SERIES = ["JE", "OP", "SPAY"]

POSTING_TYPES = {
    "supplier_payment": PostingType(moves="protected", label="a supplier payment", undo="reverse the payment",
                                    undo_action="reverse_supplier_payment", source="that payment"),
    "opening": PostingType(moves="movable", source="the opening position"),
    "journal": PostingType(moves="movable"),
    "year_end_close": PostingType(moves="movable"),
}

RIGHTS = {"reverse_supplier_payment": "reverse", "add_person": "administer_users",
          "change_person": "administer_users", "remove_person": "administer_users",
          "switch_on_plugin": "install_plugins", "switch_off_plugin": "install_plugins",
           "add_app": "install_plugins", "consent_hosted_model": "manage_secrets", "withdraw_hosted_consent": "manage_secrets"}

# The older six roles take any root and side; every other role fixes both.
ACCOUNT_ROLES = [RoleDecl(name=n)
                 for n in ("receivable", "payable", "bank", "rounding", "retained_earnings", "income")]
ACCOUNT_ROLES += [RoleDecl(name=n, root=root, side=side) for n, (root, side) in m.ROLE_SIDES.items()]

# An approved opening position opens supplier items and changes what customers owe; a supplier payment and its
# reversal settle items. The opening rule (only inside an approved opening position) stays in code.
OWED_SOURCES = [OwedSource("opening", "payable", item=True),
                OwedSource("supplier_payment", "payable"),
                OwedSource("supplier_payment:reversal", "payable"),
                OwedSource("opening", "receivable")]

SERVICES = [ServiceDecl(name="preview_dimension_value", effect="read"),
            ServiceDecl(name="make_dimension_value", effect="write"),
            ServiceDecl(name="preview_supplier_payment", effect="read"),
            ServiceDecl(name="make_supplier_payment", effect="write"),
            ServiceDecl(name="preview_opening_balances", effect="read"),
            ServiceDecl(name="make_opening_balances", effect="write"),
            ServiceDecl(name="write_earlier_books", effect="write")]
