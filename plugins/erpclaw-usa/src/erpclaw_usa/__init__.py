"""USA country pack: US chart of accounts and checked state sales-tax rates."""
from erpclaw_core.manifest import PUBLISHER, Capabilities, Manifest, ServiceDecl, SlotDecl, Source
from erpclaw_core.plugins import Plugin

from .seed import seed_country_setup
from .setup_service import SERVICES, SeedUsBooksIn, seed_us_books


MANIFEST = Manifest(
    name="usa", version="0.0.1", publisher=PUBLISHER, distribution="erpclaw-usa",
    licence="GPL-3.0-only", source=Source(repository="workspace", commit="workspace"),
    engine=">=0.0.2", after_core_revision="0026", depends={"tax": ">=0.0.1"}, conflicts=[], owned_tables=[],
    contracts={}, calls=[],
    uses=["tax.seed_rate_facts", "tax.add_rates"],
    slots={"seed_country_books": SlotDecl(cardinality="many", selection="the pack serving the stated country")},
    voucher_types=[],
    capabilities=Capabilities(network=[], files=[]), metrics=[],
    services=[ServiceDecl(name=s.name, effect=s.effect) for s in SERVICES],
    plugin_contract="plugin/6", countries=["US"],
)


PLUGIN = Plugin(manifest=MANIFEST, kind="country-pack", contracts=[], title="United States", adds="", sends="",
                services=SERVICES, slots={"seed_country_books": seed_country_setup})
