"""Shared inspection contract helpers."""
import json

from sqlalchemy import select

from erpclaw_core import models
from erpclaw_core.contracts import Result, state_token

APP = "quality"
ATTACHMENT_TYPE = "quality_inspection"
RECORDS_ONLY = "Nothing posts and no stock moves."


def token(*parts) -> str:
    return state_token(json.dumps(parts, sort_keys=True, default=str))


def committed(ctx, key: str, action: str) -> Result | None:
    """The original approved result, even after the linked goods or certificates change."""
    outcome, approval = models.operation_outcome, models.approval
    raw = ctx.conn.execute(
        select(outcome.c.result_json).join(approval, outcome.c.approval_id == approval.c.id).where(
            outcome.c.company_id == ctx.company_id, approval.c.contract == action,
            outcome.c.key == key, outcome.c.status == "committed")
    ).scalar_one_or_none()
    if raw is None:
        return None
    kept = json.loads(raw)
    return Result(kept["text"], kept["data"])
