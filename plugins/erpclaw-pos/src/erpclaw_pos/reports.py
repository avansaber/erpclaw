"""Show the session register through the reports app."""
from erpclaw_core.common import Refusal
from erpclaw_core.declarations import Report

from .contracts.session import register, session_rows


def session_report(ctx, inp):
    if inp.period or inp.as_of:
        raise Refusal("The till register shows the sessions as they stand today.", "report_date_unsupported")
    result = register(ctx, session_rows(ctx))
    result.data["report"] = "pos_session_report"
    return result


REPORT = Report("pos_session_report", "Till sessions", session_report)
