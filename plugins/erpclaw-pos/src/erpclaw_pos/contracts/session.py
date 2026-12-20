"""Open the drawer, count its tenders and post the counted difference."""
import json
from decimal import Decimal
from sqlalchemy import select

from erpclaw_core import ledger, models
from erpclaw_core.common import Refusal, audit, new_id, now
from erpclaw_core.contracts import ApprovalNeeds, Contract, Input, Preview, Result, Shown, WriteContract, state_token
from erpclaw_core.numbering import next_number
from erpclaw_core.outcomes import committed_result
from erpclaw_core.previews import require_bank_or_clearing

from .. import tables as t
from .till import check_account, find_till, money, nonnegative, open_session, query, refuse_open


class Open(Input):
    till: str
    float_counted: str

    def takes_no_date(self, ctx):
        return True


class Close(Input):
    session: str
    counted_cash: str


# The money figures of a count, in the order the card, the list and the report give them.
COUNTED = ("float_counted", "cash_sales", "cash_refunds", "expected", "counted", "difference", "card_total",
           "card_refunds", "net_card_total")


def opening(ctx, inp, lock=False):
    till = find_till(ctx, inp.till, lock=lock)
    if open_session(ctx, till, lock=lock):
        refuse_open(till["name"])
    return till, nonnegative(ctx, inp.float_counted, "float_counted")


def preview_open(ctx, inp):
    till, counted = opening(ctx, inp)
    shown = Shown(ctx.currency)
    shown.title("Open a till session")
    shown.line("Till", till["name"])
    shown.line("Float", f"{shown.amount(counted)} {ctx.currency}")
    shown.book("The float is cash already in the till account. Nothing is posted.")
    return Preview(shown.card(), state_token(till["id"], ctx.today))


def save_open(ctx, inp, key):
    till, counted = opening(ctx, inp, lock=True)
    number = next_number(ctx, "CS", ctx.today)
    identifier = new_id()
    ctx.conn.execute(t.session.insert().values(company_id=ctx.company_id, id=identifier, number=number,
                                              till_id=till["id"], opened_by=ctx.actor, opened_at=now(),
                                              float_counted=money(ctx, counted)))
    audit(ctx, "open_till_session", "pos_session", identifier, detail={"number": number})
    return Result(f"Opened {number} at {till['name']}.", {"number": number, "float_counted": money(ctx, counted)})


def by_number(ctx, number, lock=False):
    statement = select(t.session).where(t.session.c.company_id == ctx.company_id, t.session.c.number == number.upper())
    session = ctx.conn.execute(ledger.for_update(ctx, statement) if lock else statement).mappings().one_or_none()
    if not session:
        raise Refusal(f"There is no till session {number}.", "pos_session_unknown")
    return session


def totals(ctx, session, counted=None):
    sales = ctx.conn.execute(query(ctx, t.sale).where(t.sale.c.session_id == session["id"])
                             .order_by(t.sale.c.number)).mappings().all()
    sale_ids = [s["id"] for s in sales]
    tenders = ctx.conn.execute(query(ctx, t.tender).where(t.tender.c.sale_id.in_(sale_ids))
                               .order_by(t.tender.c.sale_id, t.tender.c.position)).mappings().all()
    cash = sum((Decimal(json.loads(s["figures"])["cash_due"]) for s in sales), Decimal(0))
    card = sum((Decimal(row["amount"]) for row in tenders if row["kind"] == "card"), Decimal(0))
    returns = ctx.conn.execute(query(ctx, t.sale_return).where(t.sale_return.c.sale_id.in_(sale_ids))
                               .order_by(t.sale_return.c.number)).mappings().all()
    returned = [json.loads(row["details"]) for row in returns]
    refunds, card_refunds = (sum((Decimal(r["payout"]) for r in returned if r["tender"] == kind), Decimal(0))
                             for kind in ("cash", "card"))
    expected = Decimal(session["float_counted"]) + cash - refunds
    figures = {"float_counted": session["float_counted"], "cash_sales": money(ctx, cash),
               "cash_refunds": money(ctx, refunds), "expected": money(ctx, expected), "card_total": money(ctx, card),
               "card_refunds": money(ctx, card_refunds), "net_card_total": money(ctx, card - card_refunds),
               "counted": money(ctx, counted) if counted is not None else None,
               "difference": money(ctx, counted - expected) if counted is not None else None,
               "sale_count": len(sales), "tender_totals": {"cash": money(ctx, cash), "card": money(ctx, card)}}
    return figures, [*(("pos_sale", sid) for sid in sale_ids), *(("pos_sale_tender", r["id"]) for r in tenders),
                    *(("pos_sale_return", r["id"]) for r in returns)]


def account(ctx, identifier):
    return ctx.conn.execute(query(ctx, models.account).where(models.account.c.id == identifier)).mappings().one()


def difference_legs(ctx, cash_id, other_id, difference):
    if not difference:
        return []
    debit, credit = (cash_id, other_id) if difference > 0 else (other_id, cash_id)
    return [ledger.Line(debit, debit=abs(difference)), ledger.Line(credit, credit=abs(difference))]


def show_legs(ctx, shown, legs):
    for line in legs:
        row = account(ctx, line.account_id)
        side = "Debit" if line.debit else "Credit"
        shown.book(f"{side} {row['number']} {row['name']} {shown.amount(line.debit or line.credit)} {ctx.currency}")


def close_plan(ctx, inp, lock=False):
    session = by_number(ctx, inp.session, lock=lock)
    if session["closed_at"]:
        raise Refusal(f"Session {session['number']} is already closed.", "pos_session_closed")
    till = ctx.conn.execute(query(ctx, t.till).where(t.till.c.id == session["till_id"])).mappings().one()
    figures, rows = totals(ctx, session, nonnegative(ctx, inp.counted_cash, "counted_cash"))
    cash_id, other_id = till["cash_account"], till["over_short_account"]
    require_bank_or_clearing(account(ctx, cash_id))
    check_account("over_short_account", account(ctx, other_id))
    legs = difference_legs(ctx, cash_id, other_id, Decimal(figures["difference"]))
    if legs:
        ledger.check_post(ctx, ctx.today, "pos_session_close", session["id"], legs)
    rows += [("pos_till", till["id"]), ("pos_session", session["id"]), ("account", cash_id),
             ("account", other_id), ("fiscal_period", ledger.find_period(ctx, ctx.today)["id"])]
    return session, figures, rows, legs


def preview_close(ctx, inp):
    session, figures, rows, legs = close_plan(ctx, inp)
    shown = Shown(ctx.currency)
    shown.title("Close a till session")
    shown.line("Session", session["number"])
    shown.line("Posting date", ctx.today.isoformat())
    for key in COUNTED:
        shown.line(key.replace("_", " ").capitalize(), f"{shown.amount(figures[key])} {ctx.currency}")
    show_legs(ctx, shown, legs)
    if not legs:
        shown.book("The count matches. Nothing is posted.")
    return Preview(shown.card(), state_token(rows, figures), needs=ApprovalNeeds(amount=abs(Decimal(figures["difference"]))))


def save_close(ctx, inp, key):
    session, figures, _, legs = close_plan(ctx, inp, lock=True)
    if legs:
        ledger.post(ctx, ctx.today, "pos_session_close", session["id"], legs, operation_key=key)
    ctx.conn.execute(t.session.update().where(t.session.c.company_id == ctx.company_id, t.session.c.id == session["id"])
                     .values(close_figures=json.dumps(figures), closed_at=now(), closed_by=ctx.actor))
    audit(ctx, "close_till_session", "pos_session", session["id"], detail={"number": session["number"], **figures})
    shown = Shown(ctx.currency)
    difference = shown.amount(figures["difference"], "difference", session["number"])
    return Result(f"Closed {session['number']} with a counted difference of {difference} {ctx.currency}.",
                  {"number": session["number"], **figures}, amounts=shown.amounts)


class Sessions(Input):
    till: str | None = None


def session_rows(ctx, till_name=None):
    statement = query(ctx, t.session)
    if till_name is not None:
        statement = statement.where(t.session.c.till_id == find_till(ctx, till_name)["id"])
    rows = []
    for session in ctx.conn.execute(statement.order_by(t.session.c.opened_at.desc(), t.session.c.number.desc())).mappings():
        # The stored count stands; a figure it does not hold is read from the session's rows.
        figures = totals(ctx, session)[0] | json.loads(session["close_figures"] or "{}")
        till = ctx.conn.execute(query(ctx, t.till).where(t.till.c.id == session["till_id"])).mappings().one()
        rows.append({"number": session["number"], "till": till["name"], "opened_at": session["opened_at"].isoformat(),
                     "opened_by": session["opened_by"], "closed_by": session["closed_by"],
                     "closed_at": session["closed_at"].isoformat() if session["closed_at"] else None,
                     "status": "closed" if session["closed_at"] else "open", **figures})
    return rows


def register(ctx, rows):
    shown = Shown(ctx.currency)
    lines = []
    for row in rows:
        number = row["number"]
        lines.append(f"{number} · {row['till']} · {row['status']}")
        for field in COUNTED:
            if row[field] is not None:
                value = shown.amount(row[field], "row", number)
                lines.append(f"{field.replace('_', ' ').capitalize()} {value} {ctx.currency}")
        lines.append(f"Sales {shown.quantity(row['sale_count'], 'row', number)}")
    return Result("\n".join(lines) or "No till sessions.", {"sessions": rows}, amounts=shown.amounts)


def list_sessions(ctx, inp):
    return register(ctx, session_rows(ctx, inp.till))


CONTRACTS = [
    WriteContract("open_till_session", "pos", "write", "Open a till session with its counted float.", Open,
                  preview=preview_open, commit=save_open, read_set=lambda ctx, inp: [("pos_till", opening(ctx, inp)[0]["id"])],
                  find_by_operation_key=lambda ctx, key: committed_result(ctx, key, contract="open_till_session"),
                  no_date_reason={"en": "the float is cash already in the till."}, moves_money=False, policy_class="routine"),
    WriteContract("close_till_session", "pos", "write", "Count the till and post its difference.", Close,
                  preview=preview_close, commit=save_close, read_set=lambda ctx, inp: close_plan(ctx, inp)[2],
                  find_by_operation_key=lambda ctx, key: committed_result(ctx, key, contract="close_till_session"),
                  moves_money=True, policy_class="ask", amounts=("difference",)),
    Contract("list_till_sessions", "pos", "read", "Show till sessions and their counts.", Sessions, run=list_sessions,
             amounts=("row",)),
]
