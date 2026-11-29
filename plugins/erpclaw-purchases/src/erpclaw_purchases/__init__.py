"""Purchases plugin: supplier bills."""
from erpclaw_core.manifest import PUBLISHER, Capabilities, Events, Manifest, ServiceDecl, Source
from erpclaw_core.plugins import Plugin

from . import bills
from . import cancel
from . import numbers
from . import queries
from . import submit
from . import tables as t


MANIFEST = Manifest(
    name="purchases", version="0.0.1", publisher=PUBLISHER, distribution="erpclaw-purchases",
    licence="GPL-3.0-only", source=Source(repository="workspace", commit="workspace"),
    engine=">=0.0.2", after_core_revision="0026", depends={}, conflicts=[],
    owned_tables=[tbl.name for tbl in t.TABLES],
    contracts={bills.CONTRACT.name: bills.CONTRACT.effect,
               submit.CONTRACT.name: submit.CONTRACT.effect,
               queries.CONTRACT.name: queries.CONTRACT.effect,
               cancel.CANCEL_CONTRACT.name: cancel.CANCEL_CONTRACT.effect,
               cancel.DELETE_CONTRACT.name: cancel.DELETE_CONTRACT.effect}, calls=[],
    events=Events(emits=[], consumes=[]), slots={}, voucher_types=["supplier_bill"],
    capabilities=Capabilities(network=[], files=[]), metrics=[],
    uses=["currency.lookup_rate?", "currency.convert?", "tax.compute?", "tax.store?",
          "tax.remove_unposted?"],
    services=[ServiceDecl(name=numbers.SERVICE.name, effect=numbers.SERVICE.effect)],
)
PLUGIN = Plugin(manifest=MANIFEST, kind="business-module",
                contracts=[bills.CONTRACT, submit.CONTRACT, queries.CONTRACT,
                           cancel.CANCEL_CONTRACT, cancel.DELETE_CONTRACT],
                services=[numbers.SERVICE])
PLUGIN.title, PLUGIN.adds, PLUGIN.sends = "Purchases", "Supplier bills.", ""
