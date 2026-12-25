"""Tax plugin: tax rates and customer tax exemptions."""
from __future__ import annotations

from erpclaw_core.declarations import AreaDecl, PostingType, ToolPlace
from erpclaw_core.manifest import PUBLISHER, Capabilities, Manifest, ServiceDecl, Source
from erpclaw_core.plugins import Plugin

from . import compute as compute
from . import item_tax as item_tax
from . import numbers as numbers
from . import payments as payments
from . import rates as rates
from . import report as report
from . import sales_tax_report as sales_tax_report


MANIFEST = Manifest(
    uses=["bank.unlink_voucher?", "sales.voucher_numbers?", "purchases.voucher_numbers?",
          "sales.voucher_line_ids?", "sales.sale_totals?", "purchases.bill_totals?", "purchases.voucher_line_ids?", "sales.recurring_taxes?", "pos.till_taxes?"],
    name="tax", version="0.0.1", publisher=PUBLISHER, distribution="erpclaw-tax",
    licence="GPL-3.0-only", source=Source(repository="workspace", commit="workspace"),
    engine=">=0.0.2", after_core_revision="0026", depends={}, conflicts=[],
    owned_tables=["tax_rate", "tax_exempt_party", "tax_line", "tax_line_tax", "tax_item"],
    contracts={"add_tax_rate": "write", "change_tax_rate": "write", "list_tax_rates": "read",
               "set_customer_tax_exempt": "write", "set_item_tax": "write", "record_tax_payment": "write",
               "record_tax_refund": "write", "reverse_tax_payment": "write"},
    calls=[],
    slots={}, voucher_types=["tax_payment"],
    capabilities=Capabilities(network=[], files=[]), metrics=["tax_owed"],
    # Cleanup is a deletion and rate seeding is routine. Both register as write services.
    # Approval uses the policy class of the calling card.
    # remove_unposted asks the owning app for the voucher's line IDs. Older callers may omit them.
    # seed_rate_facts lists stored names and liability accounts. add_rates inserts new seed rates.
    services=[ServiceDecl(name=s.name, effect=s.effect) for s in (*compute.SERVICES, *item_tax.SERVICES, numbers.SERVICE)],
    plugin_contract="plugin/6", tier="default", series=["TPAY", "TREF"],
    reports=["sales_tax"],
    areas=[AreaDecl(key="tax", words="tax rates, tax-exempt customers, payments to the tax office", place=90)],
    tool_areas={"add_tax_rate": ToolPlace(area="tax", place=10),
                "change_tax_rate": ToolPlace(area="tax", place=20),
                "list_tax_rates": ToolPlace(area="tax", place=30),
                "record_tax_payment": ToolPlace(area="tax", place=40),
                "record_tax_refund": ToolPlace(area="tax", place=50),
                "reverse_tax_payment": ToolPlace(area="tax", place=60),
                "set_customer_tax_exempt": ToolPlace(area="tax", place=70),
                "set_item_tax": ToolPlace(area="tax", place=80)},
    posting_types={"tax_payment": PostingType(moves="protected", label="a tax payment",
                                              undo="reverse the tax payment", undo_action="reverse_tax_payment")},
    rights={"reverse_tax_payment": "reverse"},
    approval_amounts=["record_tax_payment", "record_tax_refund", "reverse_tax_payment"],
)
PLUGIN = Plugin(manifest=MANIFEST, kind="business-module", contracts=[*rates.CONTRACTS, *item_tax.CONTRACTS, *payments.CONTRACTS],
                metrics=[report.TAX_OWED], reports=[sales_tax_report.REPORT],
                services=[*compute.SERVICES, *item_tax.SERVICES, numbers.SERVICE], title="Tax",
                # its migrations read, and guard against, the invoices, credit notes and bills behind a tax row
                migrates_after=("sales", "purchases"),
                adds="Tax rates, customer tax exemptions, tax payments and the sales tax report.", sends="")
