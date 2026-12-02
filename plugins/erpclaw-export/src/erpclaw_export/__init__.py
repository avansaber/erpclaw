"""Export plugin: all books data as a ZIP of CSV files."""
from erpclaw_core.declarations import ExportFile, ToolPlace
from erpclaw_core.manifest import PUBLISHER, Capabilities, Manifest, Source
from erpclaw_core.plugins import Plugin

from .areas import _chart, _customers, _items, _journal, _suppliers
from .chart_export import EXPORT_CHART
from .export import CONTRACT


MANIFEST = Manifest(
    name="export", version="0.0.1", publisher=PUBLISHER, distribution="erpclaw-export",
    licence="GPL-3.0-only", source=Source(repository="workspace", commit="workspace"),
    engine=">=0.0.2", after_core_revision="0026", depends={}, conflicts=[], owned_tables=[],
    contracts={"export_books": "read", "export_chart": "read"}, calls=[],
    slots={}, voucher_types=[],
    capabilities=Capabilities(network=[], files=["exports/"]), metrics=[],
    plugin_contract="plugin/5", tier="default",
    tool_areas={"export_books": ToolPlace(area="year_end", place=50),
                "export_chart": ToolPlace(area="year_end", place=60)},
    export_files=["chart.csv", "journal.csv", "customers.csv", "suppliers.csv", "items.csv"],
)
PLUGIN = Plugin(manifest=MANIFEST, kind="business-module", contracts=[CONTRACT, EXPORT_CHART],
                title="Export", adds="Exporting all books data as files.", sends="",
                exports=[ExportFile("accounts", "chart.csv", 10, _chart),
                         ExportFile("journal", "journal.csv", 20, _journal),
                         ExportFile("customers", "customers.csv", 30, _customers),
                         ExportFile("suppliers", "suppliers.csv", 40, _suppliers),
                         ExportFile("items", "items.csv", 50, _items)])
