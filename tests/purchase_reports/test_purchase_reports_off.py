"""With the purchases plugin switched off in the books, its four reports are not offered: the list of
reports leaves them out, and naming one is refused with the plugin to switch on. The report names come
from the registry. Reports depends on purchases, so it is switched off first."""
from __future__ import annotations

import pytest

from erpclaw_core.common import Refusal, company_ctx
from erpclaw_core.plugins import REGISTRY, disable_plugin, load_plugins
from erpclaw_reports import GetReport, run_report


def _purchase_reports() -> list[str]:
    load_plugins()
    return [report.name for report in REGISTRY.plugins["purchases"].reports]


def test_with_purchases_off_its_reports_are_not_offered(engine):
    names = _purchase_reports()
    assert len(names) == 4
    with engine.begin() as conn:
        disable_plugin(conn, "reports")
        disable_plugin(conn, "purchases")
    with engine.connect() as conn:
        ctx = company_ctx(conn)
        with pytest.raises(Refusal) as unknown:
            run_report(ctx, GetReport(report="no_such_report"))
        assert unknown.value.code == "report_unknown"
        offered = unknown.value.message.split("The reports are: ", 1)[1]
        for name in names:
            assert name not in offered, name
            with pytest.raises(Refusal) as caught:
                run_report(ctx, GetReport(report=name))
            assert caught.value.code == "plugin_not_enabled", name
            assert caught.value.data == {"plugin": "purchases"}
