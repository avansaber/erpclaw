"""Open the drawer, count its tenders and post the counted difference."""
import json
import dataclasses
from dataclasses import dataclass
from decimal import Decimal
from itertools import combinations
from uuid import UUID
from sqlalchemy import and_, or_, select

from erpclaw_core import ledger, models
from erpclaw_core.common import Refusal, audit, new_id, now
from erpclaw_core.contracts import ApprovalNeeds, Contract, Input, Preview, Result, Shown, WriteContract, state_token
from erpclaw_core.document_numbers import numbers_for
from erpclaw_core.money import fmt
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
    # The numbers of the entries that are money of the open amount ([] = none of them), asked once at the close.
    between_sessions: list[str] | None = None
    # The open amount is lost: it goes to over and short, as its own line of the same posting.
    rest_is_lost: bool = False


# The money figures of a count, in the order the card, the list and the report give them.
COUNTED = ("float_counted", "cash_sales", "cash_refunds", "other_cash", "expected", "counted", "difference",
           "card_total", "card_refunds", "net_card_total")
WORDS = {"other_cash": "Other money in and out"}
ZERO = Decimal(0)
UNDO = ":reversal"
OWN_KINDS = ("pos_rounding", "pos_session_close")
# What a till's own refund or payment is found by when it is not a tender: the number kept with the return.
OWN_BY_NUMBER = ("sales_refund", "sales_payment", "sales_payment" + UNDO)
MOST_ENTRIES = 12
# Kept with the close for the next one; they are not shown.
KEPT_ONLY = ("seq", "cash_account")
SHARED = "Give each till its own cash account."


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
    last, kept = last_close(ctx, till["id"])
    if kept.get("counted") is not None and Decimal(kept["counted"]) != counted:
        said = shown.amount(kept["counted"])
        shown.line("Last close", f"The last close counted {said}. You typed {shown.amount(counted)}.")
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


def last_close(ctx, till_id, not_session=None):
    """The latest closed session of the till, with its stored figures."""
    statement = query(ctx, t.session).where(t.session.c.till_id == till_id, t.session.c.closed_at.is_not(None))
    if not_session is not None:
        statement = statement.where(t.session.c.id != not_session)
    row = ctx.conn.execute(statement.order_by(t.session.c.closed_at.desc(), t.session.c.number.desc())).mappings().first()
    return (row, json.loads(row["close_figures"] or "{}")) if row else (None, {})


@dataclass
class Say:
    """What the person said at the close about the open amount, and what the plan came to."""
    between: list | None = None
    lost: bool = False
    plan: "Drawer | None" = None


@dataclass
class Drawer:
    entries: list = dataclasses.field(default_factory=list)   # the entries typed in the window: label, amount
    filled: list = dataclasses.field(default_factory=list)    # the labels of those taken as the open amount
    other: Decimal = ZERO                             # the part of them that counts in this close
    open_amount: Decimal = ZERO                       # what stays open after this close
    lost: Decimal = ZERO                              # the open amount sent to over and short
    since: str | None = None                          # the first close of the open amount
    shared: bool = False                              # another till has the same cash account
    question: Refusal | None = None


def money_words(ctx, amount, since):
    verb = "left" if amount < 0 else "came into"
    return f"{fmt(abs(amount), ctx.currency)} {verb} the drawer since {since}"


def window_entries(ctx, till, session, after_seq):
    """The entries on the till's cash account that were typed since the last close (its kept posting number), or
    since the opening when no close kept one. The till's own postings are not among them; an entry and its undo,
    both in the window, are nothing."""
    p, le = models.posting, models.ledger_entry
    since = p.c.seq > after_seq if after_seq is not None else p.c.created_at >= session["opened_at"]
    rows = ctx.conn.execute(
        select(p.c.id, p.c.seq, p.c.voucher_type, p.c.voucher_id, p.c.reverses_posting_id, le.c.functional_debit,
               le.c.functional_credit).join(le, le.c.posting_id == p.c.id)
        .where(le.c.company_id == ctx.company_id, le.c.account_id == till["cash_account"], since)
        .order_by(p.c.seq, le.c.line_no)).mappings().all()
    found = {}
    for row in rows:
        entry = found.setdefault(row["id"], dict(id=row["id"], seq=row["seq"], kind=row["voucher_type"],
                                                 voucher=row["voucher_id"], undoes=row["reverses_posting_id"],
                                                 amount=ZERO))
        entry["amount"] += row["functional_debit"] - row["functional_credit"]
    entries = [e for e in found.values() if e["amount"] and e["kind"] not in OWN_KINDS]
    paid = {e["voucher"] for e in entries if e["kind"] == "sales_payment"}
    tendered = set(ctx.conn.scalars(query(ctx, t.tender).with_only_columns(t.tender.c.payment_id)
                                    .where(t.tender.c.payment_id.in_(paid)))) if paid else set()
    entries = [e for e in entries if not (e["kind"] == "sales_payment" and e["voucher"] in tendered)]
    numbers = numbers_for(ctx, "pos", {(e["kind"], e["voucher"]) for e in entries})
    for e in entries:
        e["label"] = numbers.get((e["kind"], e["voucher"])) or (str(e["seq"]) if is_id(e["voucher"]) else e["voucher"])
    # A refund, or the payments an older refund took back and made again, is the till's own: its number is kept with
    # the return.
    wanted = {e["label"] for e in entries if e["kind"] in OWN_BY_NUMBER}
    own = set()
    if wanted:
        for text in ctx.conn.scalars(query(ctx, t.sale_return).with_only_columns(t.sale_return.c.details)
                                     .where(or_(*(t.sale_return.c.details.contains(f'"{n}"') for n in wanted)))):
            kept = json.loads(text)
            own |= {kept.get(key) for key in ("refund_number", "reversed", "new_payment")}
    entries = [e for e in entries if not (e["kind"] in OWN_BY_NUMBER and e["label"] in own)]
    here = {e["id"] for e in entries}
    gone = {e["id"] for e in entries if e["undoes"] in here} | {e["undoes"] for e in entries if e["undoes"] in here}
    return [e for e in entries if e["id"] not in gone]


def is_id(text):
    """Whether a voucher id is an internal id, which no person can read, and not a number as written."""
    try:
        return UUID(text).version is not None
    except ValueError:
        return False


def only_set(entries, amount):
    """The one set of entries that comes to the amount, or None when none or more than one does, or when there are
    more than MOST_ENTRIES entries."""
    if len(entries) > MOST_ENTRIES:
        return None
    found = None
    for size in range(1, len(entries) + 1):
        for some in combinations(entries, size):
            if sum((e["amount"] for e in some), ZERO) == amount:
                if found is not None:
                    return None
                found = list(some)
    return found


def drawer_plan(ctx, session, till, counted, sales, say):
    """The money that came into or left the drawer outside the till, and what stays open. `counted` None = the
    session is not counted yet."""
    float_counted = Decimal(session["float_counted"])
    last, kept = last_close(ctx, till["id"], session["id"])
    anchored = last is not None and "seq" in kept and kept.get("cash_account") == till["cash_account"]
    p, le = models.posting, models.ledger_entry
    if anchored:
        was_open = Decimal(kept.get("open_amount") or 0)
        last_counted = Decimal(kept["counted"])
        before, hole = last_counted - was_open, was_open + float_counted - last_counted
        since = kept.get("open_since") if was_open else last["number"]
    else:
        # The first session of a till, a changed cash account, a close that kept no posting number: the books at
        # the opening say what the drawer should hold, and what is left over is dropped.
        lines = ctx.conn.execute(
            select(le.c.functional_debit, le.c.functional_credit).join(p, p.c.id == le.c.posting_id)
            .where(le.c.company_id == ctx.company_id, le.c.account_id == till["cash_account"],
                   p.c.created_at < session["opened_at"])).all()
        before = sum((row.functional_debit - row.functional_credit for row in lines), ZERO)
        hole, since = float_counted - before, None
    entries = window_entries(ctx, till, session, kept["seq"] if anchored else None)
    typed = sum((e["amount"] for e in entries), ZERO)
    plan = Drawer(entries=entries, since=since)
    if ctx.conn.execute(select(t.till.c.id).where(t.till.c.company_id == ctx.company_id,
                                                  t.till.c.cash_account == till["cash_account"],
                                                  t.till.c.id != till["id"])).first():
        plan.shared, plan.other = True, ZERO     # two tills on one account: the count of today, the entries named
        return plan
    plan.other = typed
    if say.between is not None:
        known = {e["label"]: e for e in entries}
        for label in say.between:
            if label not in known:
                raise Refusal(f"{label} is not one of the entries since {since or 'the opening'}.",
                              "pos_entry_unknown", field="between_sessions")
    if not hole:
        return plan
    if counted is not None and counted == before + sales + typed:       # all that is typed explains the count
        plan.other = typed - hole
        return plan
    if counted is not None and counted == float_counted + sales + typed:  # this day is right by itself
        plan.open_amount = hole if anchored else ZERO
        return plan
    filled = []
    if entries:
        whole = next((e for e in entries if e["amount"] == hole), None)
        some = None if whole or typed == hole else only_set(entries, hole)
        if whole:
            filled = [whole]
        elif typed == hole:
            filled = entries
        elif some:
            filled = some
        elif anchored and counted is not None:
            if say.between is None:
                plan.question = ask(ctx, hole, since, entries)
            else:
                filled = [e for e in entries if e["label"] in say.between]
    gone = sum((e["amount"] for e in filled), ZERO)
    plan.filled = [e["label"] for e in filled]
    plan.other = typed - gone
    plan.open_amount = hole - gone if anchored else ZERO
    return plan


def ask(ctx, hole, since, entries):
    """The one question: the whole open amount, the first close of it, and every entry as a choice."""
    def shown(entry):
        same = (entry["amount"] < 0) == (hole < 0)
        return f"{entry['label']} ({'' if same else '-'}{fmt(abs(entry['amount']), ctx.currency)})"
    labels = [e["label"] for e in entries]
    words = ", ".join(shown(e) for e in entries)
    return Refusal(f"{money_words(ctx, hole, since)} and is not in the books. "
                   f"Which of these entries are a part of it: {words}, or none?", "pos_open_amount", options=labels,
                   field="between_sessions",
                   choices=[*({"label": label, "ref": {"between_sessions": [label]}} for label in labels),
                            {"label": "none", "ref": {"between_sessions": []}}])


def totals(ctx, session, counted=None, say=None):
    sales = ctx.conn.execute(query(ctx, t.sale).where(t.sale.c.session_id == session["id"])
                             .order_by(t.sale.c.number)).mappings().all()
    sale_ids = [s["id"] for s in sales]
    tenders = ctx.conn.execute(query(ctx, t.tender).where(t.tender.c.sale_id.in_(sale_ids))
                               .order_by(t.tender.c.sale_id, t.tender.c.position)).mappings().all()
    cash = sum((Decimal(json.loads(s["figures"])["cash_due"]) for s in sales), Decimal(0))
    card = sum((Decimal(row["amount"]) for row in tenders if row["kind"] == "card"), Decimal(0))
    # A return counts in the session that paid it out. One with no session of its own was paid in the session of
    # its sale.
    returns = ctx.conn.execute(
        query(ctx, t.sale_return).where(or_(t.sale_return.c.session_id == session["id"],
                                            and_(t.sale_return.c.session_id.is_(None),
                                                 t.sale_return.c.sale_id.in_(sale_ids))))
        .order_by(t.sale_return.c.number)).mappings().all()
    returned = [json.loads(row["details"]) for row in returns]
    refunds, card_refunds = (sum((Decimal(r["payout"]) for r in returned if r["tender"] == kind), Decimal(0))
                             for kind in ("cash", "card"))
    plan = None
    other = ZERO
    if not session["closed_at"]:
        # A closed session keeps the figures it was closed with; only a session that is open is read from the books.
        say = say or Say()
        till = ctx.conn.execute(query(ctx, t.till).where(t.till.c.id == session["till_id"])).mappings().one()
        plan = say.plan = drawer_plan(ctx, session, till, counted, cash - refunds, say)
        if say.lost and plan.question is None:
            plan.lost, plan.open_amount = plan.open_amount, ZERO
        other = plan.other
    expected = Decimal(session["float_counted"]) + cash - refunds + other
    figures = {"float_counted": session["float_counted"], "cash_sales": money(ctx, cash),
               "cash_refunds": money(ctx, refunds), "expected": money(ctx, expected), "card_total": money(ctx, card),
               "card_refunds": money(ctx, card_refunds), "net_card_total": money(ctx, card - card_refunds),
               "counted": money(ctx, counted) if counted is not None else None,
               "difference": money(ctx, counted - expected) if counted is not None else None,
               "sale_count": len(sales), "tender_totals": {"cash": money(ctx, cash), "card": money(ctx, card)}}
    if plan:
        figures |= {"other_cash": money(ctx, plan.other), "open_amount": money(ctx, plan.open_amount),
                    "open_since": plan.since if plan.open_amount else None, "lost": money(ctx, plan.lost)}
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
    if lock:
        ledger.lock_chain(ctx)   # the entries of the drawer are read as they stand when the close is saved
    till = ctx.conn.execute(query(ctx, t.till).where(t.till.c.id == session["till_id"])).mappings().one()
    say = Say(inp.between_sessions, inp.rest_is_lost)
    figures, rows = totals(ctx, session, nonnegative(ctx, inp.counted_cash, "counted_cash"), say)
    if say.plan.question:
        raise say.plan.question
    cash_id, other_id = till["cash_account"], till["over_short_account"]
    require_bank_or_clearing(account(ctx, cash_id))
    check_account("over_short_account", account(ctx, other_id))
    legs = [*difference_legs(ctx, cash_id, other_id, Decimal(figures["difference"])),
            *difference_legs(ctx, cash_id, other_id, say.plan.lost)]
    if legs:
        ledger.check_post(ctx, ctx.today, "pos_session_close", session["id"], legs)
    rows += [("pos_till", till["id"]), ("pos_session", session["id"]), ("account", cash_id),
             ("account", other_id), ("fiscal_period", ledger.find_period(ctx, ctx.today)["id"])]
    return session, figures, rows, legs, say.plan


def stays_open(shown, plan, what=None, of=None):
    """What stays open, in the words of the card and of the answer."""
    verb = "left" if plan.open_amount < 0 else "came into"
    amount = shown.amount(abs(plan.open_amount), what, of)
    return (f"{amount} {verb} the drawer since {plan.since}, and nothing in the books says where. When the entry "
            "comes, the next close finds it. If it is lost, send rest_is_lost, and it goes to over and short.")


def far_count(ctx, shown, figures):
    """One warning when the count is more than one tenth of the expected cash away from it. A closed session takes
    no sale and no refund, so a close made too early is hard to repair. It never blocks the close."""
    expected, difference = Decimal(figures["expected"]), Decimal(figures["difference"])
    if abs(difference) * 10 <= expected:
        return
    gap = f"{shown.amount(abs(difference))} {ctx.currency}"
    if difference > 0:
        count = figures["sale_count"]
        sales = "1 sale is" if count == 1 else f"{count} sales are"
        shown.warning(f"The count is {gap} over the expected cash. {sales} in this session. "
                      "Are all sales in? After the close it takes no more.")
    else:
        shown.warning(f"The count is {gap} under the expected cash. "
                      "Count again, or enter the money that left the drawer first.")


def preview_close(ctx, inp):
    session, figures, rows, legs, plan = close_plan(ctx, inp)
    shown = Shown(ctx.currency)
    shown.title("Close a till session")
    shown.line("Session", session["number"])
    shown.line("Posting date", ctx.today.isoformat())
    for key in COUNTED:
        label = WORDS.get(key, key.replace("_", " ").capitalize())
        amount = shown.amount(figures[key])
        if key == "other_cash" and plan.entries:
            said = [e["label"] + (" taken as the open amount" if e["label"] in plan.filled else "") for e in plan.entries]
            amount = f"{amount} ({', '.join(said)})"
        else:
            amount = f"{amount} {ctx.currency}"
        shown.line(label, amount)
    show_legs(ctx, shown, legs)
    if plan.shared:
        shown.book(SHARED)
    if plan.open_amount:
        shown.line("Stays open", stays_open(shown, plan))
    if not legs:
        shown.book("The count matches. Nothing is posted.")
    far_count(ctx, shown, figures)
    token = state_token(rows, figures, [(e["label"], e["amount"]) for e in plan.entries])
    return Preview(shown.card(), token, needs=ApprovalNeeds(amount=abs(Decimal(figures["difference"])) + abs(plan.lost)))


def save_close(ctx, inp, key):
    session, figures, _, legs, plan = close_plan(ctx, inp, lock=True)
    if legs:
        ledger.post(ctx, ctx.today, "pos_session_close", session["id"], legs, operation_key=key)
    # The close posting is made before the session is marked closed: the next close starts after this number.
    seq = ctx.conn.scalar(select(models.posting_chain_head.c.last_seq)
                          .where(models.posting_chain_head.c.company_id == ctx.company_id))
    till = ctx.conn.execute(query(ctx, t.till).where(t.till.c.id == session["till_id"])).mappings().one()
    kept = figures | {"seq": seq, "cash_account": till["cash_account"]}
    ctx.conn.execute(t.session.update().where(t.session.c.company_id == ctx.company_id, t.session.c.id == session["id"])
                     .values(close_figures=json.dumps(kept), closed_at=now(), closed_by=ctx.actor))
    audit(ctx, "close_till_session", "pos_session", session["id"], detail={"number": session["number"], **figures})
    shown = Shown(ctx.currency)
    difference = shown.amount(figures["difference"], "difference", session["number"])
    text = f"Closed {session['number']} with a counted difference of {difference} {ctx.currency}."
    if plan.lost:
        verb = "left" if plan.lost < 0 else "came into"
        lost = shown.amount(abs(plan.lost), "lost", session["number"])
        text += f" {lost} {ctx.currency} that {verb} the drawer was sent to over and short as lost."
    if plan.open_amount:
        text += " " + stays_open(shown, plan, "open_amount", session["number"])
    return Result(text, {"number": session["number"], **figures}, amounts=shown.amounts)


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
        for key in KEPT_ONLY:
            figures.pop(key, None)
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
            if row.get(field) is not None:
                value = shown.amount(row[field], "row", number)
                lines.append(f"{WORDS.get(field, field.replace('_', ' ').capitalize())} {value} {ctx.currency}")
        if Decimal(row.get("lost") or 0):
            value = shown.amount(row["lost"], "row", number)
            lines.append(f"Lost {value} {ctx.currency}")
        if Decimal(row.get("open_amount") or 0):
            value = shown.amount(row["open_amount"], "row", number)
            lines.append(f"Open amount {value} {ctx.currency} since {row['open_since']}")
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
                  moves_money=True, policy_class="ask", amounts=("difference", "lost", "open_amount")),
    Contract("list_till_sessions", "pos", "read", "Show till sessions and their counts.", Sessions, run=list_sessions,
             amounts=("row",)),
]
