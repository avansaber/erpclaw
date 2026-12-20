"""CRM records and the cards that turn leads into customers and opportunities into estimates."""
from erpclaw_core.declarations import AreaDecl, ToolPlace
from erpclaw_core.manifest import PUBLISHER, Capabilities, Manifest, Source
from erpclaw_core.plugins import Plugin

from .contracts import CONTRACTS
from .tables import activity, contact, lead, opportunity

MANIFEST = Manifest(
    name="crm", version="0.0.1", publisher=PUBLISHER, distribution="erpclaw-crm",
    licence="GPL-3.0-only", source=Source(repository="workspace", commit="workspace"),
    engine=">=0.0.2", after_core_revision="0026", depends={}, conflicts=[],
    owned_tables=[table.name for table in (lead, contact, opportunity, activity)],
    contracts={contract.name: contract.effect for contract in CONTRACTS}, calls=[],
    slots={}, voucher_types=[], capabilities=Capabilities(network=[], files=[]), metrics=[],
    plugin_contract="plugin/6", tier="optional", series=["LD", "CTC", "OPP", "ACT"],
    areas=[AreaDecl(key="crm", words="leads, contacts, opportunities and activities", place=180)],
    planned_areas=["planned.crm"],
    tool_areas={contract.name: ToolPlace(area="crm", place=position * 10)
                for position, contract in enumerate(CONTRACTS, start=1)},
    uses=["sales_quotes.preview_make_estimate?", "sales_quotes.make_estimate?"],
    name_columns=["crm_contact.name", "crm_lead.name", "crm_lead.company"],
)

PLUGIN = Plugin(manifest=MANIFEST, kind="business-module", contracts=CONTRACTS, title="CRM",
                adds="Leads, contacts, opportunities and activities.", sends="")
