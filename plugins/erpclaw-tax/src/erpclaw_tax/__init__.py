"""Tax plugin: tax rates and customer tax exemptions."""
from __future__ import annotations

from erpclaw_core.manifest import PUBLISHER, Capabilities, Events, Manifest, ServiceDecl, Source
from erpclaw_core.plugins import Plugin

from . import compute as compute
from . import numbers as numbers
from . import payments as payments
from . import rates as rates
from . import report as report


MANIFEST = Manifest(
    uses=["bank.unlink_voucher?"],
    name="tax", version="0.0.1", publisher=PUBLISHER, distribution="erpclaw-tax",
    licence="GPL-3.0-only", source=Source(repository="workspace", commit="workspace"),
    engine=">=0.0.2", after_core_revision="0026", depends={}, conflicts=[],
    owned_tables=["tax_rate", "tax_exempt_party", "tax_line", "tax_line_tax"],
    contracts={"add_tax_rate": "write", "change_tax_rate": "write", "list_tax_rates": "read",
               "set_customer_tax_exempt": "write", "record_tax_payment": "write",
               "record_tax_refund": "write", "reverse_tax_payment": "write"},
    calls=[],
    events=Events(emits=[], consumes=[]), slots={}, voucher_types=["tax_payment"],
    capabilities=Capabilities(network=[], files=[]), metrics=["tax_owed"],
    services=[ServiceDecl(name=s.name, effect=s.effect) for s in (*compute.SERVICES, numbers.SERVICE)],
)
PLUGIN = Plugin(manifest=MANIFEST, kind="business-module", contracts=[*rates.CONTRACTS, *payments.CONTRACTS],
                metrics=[report.TAX_OWED],
                services=[*compute.SERVICES, numbers.SERVICE], title="Tax",
                adds="Tax rates, customer tax exemptions, tax payments and the tax owed report.", sends="")
