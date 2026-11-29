"""The ``usa.seed_us_books`` write service: the US chart plus checked state rates.

Called once by core's approved set-up commit for US books, after the ``usa``
plugin is switched on. It inserts the US leaves into the groups-only pending
chart, then seeds only the hand-checked state rates: an unchecked rate must
never reach US books silently.
"""
from __future__ import annotations

from erpclaw_core.common import Ctx
from erpclaw_core.contracts import Service, ServiceModel

from .seed import insert_usa_chart, seed_usa_rates


class SeedUsBooksIn(ServiceModel):
    pass


class SeedUsBooksOut(ServiceModel):
    accounts: int
    rates: list[str]


def seed_us_books(ctx: Ctx, inp: SeedUsBooksIn) -> dict:
    """Insert the US chart, then seed the checked state rates. Fresh US books only."""
    chart = insert_usa_chart(ctx)
    rates = seed_usa_rates(ctx, checked_only=True)
    return {"accounts": chart["accounts"], "rates": rates["rates"]}


SERVICES = [
    Service("seed_us_books", "write", SeedUsBooksIn, SeedUsBooksOut, seed_us_books),
]
