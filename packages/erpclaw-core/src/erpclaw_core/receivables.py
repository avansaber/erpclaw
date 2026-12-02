"""Receivable source rule for customer ledger lines."""
from sqlalchemy import select
from . import models as m
from .common import Refusal
from .payables import _opening_approved



def sources() -> tuple[str, ...]:
    """The voucher types the loaded plugins declare as receivable sources, in registry order."""
    from .plugins import owed_sources

    return tuple(decl.voucher_type for _, decl in owed_sources('receivable'))


def check_receivable_source(ctx, voucher_type, lines, *, preview=False):
    if voucher_type == 'opening':
        if preview or _opening_approved(ctx):
            return
    elif voucher_type in sources():
        return
    ids = {line.account_id for line in lines if line.party_id is not None}
    if ids and ctx.conn.execute(select(m.account.c.id).where(
        m.account.c.company_id == ctx.company_id, m.account.c.id.in_(ids),
        m.account.c.account_type == 'receivable').limit(1)).first():
        raise Refusal('Only an approved opening or a sales document can change what a customer owes. '
                      'For a wrong customer amount, receive or reverse against the actual items, '
                      'or ask your accountant; do not journal the receivable account.',
                      'receivable_source_not_allowed')
