"""What other apps ask of the pay runs: which run a posting pays."""
from __future__ import annotations

from erpclaw_core.common import Ctx
from erpclaw_core.contracts import Service, ServiceModel

from . import settlement as s
from . import tables as t


class PostingIn(ServiceModel):
    posting_id: str


class PostingRuns(ServiceModel):
    runs: list[str]


def links_of_posting(ctx: Ctx, inp: PostingIn) -> dict:
    """The numbers of the pay runs a standing link names the posting as a payment of."""
    rows = s.links(ctx, t.pay_run_payment.c.posting_id == inp.posting_id)
    return {"runs": list(dict.fromkeys(r["run_number"] for r in rows))}


SERVICES = [Service("links_of_posting", "read", PostingIn, PostingRuns, links_of_posting)]
