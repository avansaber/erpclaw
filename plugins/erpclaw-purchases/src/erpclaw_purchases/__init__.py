"""Purchases plugin: supplier bills."""
from erpclaw_core.declarations import AreaDecl, ExportFile, OwedSource, PostingType, ToolPlace
from erpclaw_core.manifest import PUBLISHER, Capabilities, Manifest, ServiceDecl, Source
from erpclaw_core.plugins import Plugin

from . import bills
from . import cancel
from . import export_files
from . import make_bill
from . import numbers
from . import queries
from . import submit
from . import suppliers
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
               cancel.DELETE_CONTRACT.name: cancel.DELETE_CONTRACT.effect,
               suppliers.SET_BANK_CONTRACT.name: suppliers.SET_BANK_CONTRACT.effect,
               suppliers.GET_SUPPLIER_CONTRACT.name: suppliers.GET_SUPPLIER_CONTRACT.effect}, calls=[],
    slots={}, voucher_types=["supplier_bill"],
    capabilities=Capabilities(network=[], files=[]), metrics=[],
    uses=["currency.lookup_rate?", "currency.convert?", "tax.compute?", "tax.store?",
          "tax.remove_unposted?"],
    services=[ServiceDecl(name=sv.name, effect=sv.effect) for sv in (numbers.SERVICE, *make_bill.SERVICES)],
    plugin_contract="plugin/5", tier="default", series=["BILL"],
    areas=[AreaDecl(key="purchases", words="suppliers, their bills, expenses and payments to suppliers", place=60)],
    tool_areas={"record_bill": ToolPlace(area="purchases", place=10),
                "submit_bill": ToolPlace(area="purchases", place=20),
                "cancel_bill": ToolPlace(area="purchases", place=30),
                "delete_draft_bill": ToolPlace(area="purchases", place=40),
                "list_bills": ToolPlace(area="purchases", place=50),
                "set_supplier_bank": ToolPlace(area="purchases", place=120),
                "get_supplier": ToolPlace(area="purchases", place=130)},
    posting_types={"supplier_bill": PostingType(moves="movable")},
    rights={"cancel_bill": "reverse"},
    export_files=["bills.csv"],
    owed_sources=[OwedSource("supplier_bill", "payable", item=True), OwedSource("supplier_bill:reversal", "payable")],
)
PLUGIN = Plugin(manifest=MANIFEST, kind="business-module",
                contracts=[bills.CONTRACT, submit.CONTRACT, queries.CONTRACT,
                           cancel.CANCEL_CONTRACT, cancel.DELETE_CONTRACT,
                           suppliers.SET_BANK_CONTRACT, suppliers.GET_SUPPLIER_CONTRACT],
                services=[numbers.SERVICE, *make_bill.SERVICES],
                exports=[ExportFile("bills", "bills.csv", 80, export_files._bills)])
PLUGIN.title, PLUGIN.adds, PLUGIN.sends = "Purchases", "Supplier bills.", ""
