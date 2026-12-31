"""Sell or scrap an asset in one approved card, and undo that card in one more."""
from calendar import monthrange
from collections import defaultdict
from datetime import date
from decimal import Decimal
from typing import Literal

from pydantic import Field
from sqlalchemy import select

from erpclaw_core import accounts, ledger, models as m
from erpclaw_core.common import Refusal, audit, new_id
from erpclaw_core.contracts import ApprovalNeeds, Preview, Result, Shown, WriteContract, state_token
from erpclaw_core.document_numbers import posting_of_number
from erpclaw_core.money import MoneyError, canonical, fmt, quantize, to_amount
from erpclaw_core.outcomes import committed_result
from erpclaw_core.plugins import call_service
from erpclaw_core.previews import show_budget_rows

from ..schedule import active_disposal, disposed_refusal, label, line_label, lines_of, scheduled_day
from ..services import counting_account, counts_line, counts_posting, line_chain, standing_disposals
from ..tables import asset, category, disposal, disposal_line as dline, schedule_line as line
from .asset import AssetNumber, find_asset, reversed_source
from .category import APP, Account, by_id, check_gain_loss
from .depreciation import VOUCHER, at_line, tag_reads

DISPOSAL = "asset_disposal"
# A posted credit counted as sale proceeds is income already in the books: a sales
# invoice line, or a journal that banked the receipt. Any other credit (a bill's
# payable, a loan, a tax line) is never a sale of this asset.
PROCEEDS_VOUCHERS = ("sales_invoice", "journal")


class Dispose(AssetNumber):
    disposal_date: date = Field(description="Date of the sale or scrap.")
    kind: Literal["sell", "scrap"] = Field(description="Sell the asset for proceeds, or scrap it for none.")
    proceeds_account: Account | None = Field(
        default=None, description="Account receiving a sale's proceeds now. Give this or a posted credit, not both.")
    proceeds_amount: str | None = Field(default=None, description="Amount received now, in books currency.")
    proceeds_document: str | None = Field(
        default=None, description="Books document number of one posted credit counted as the proceeds.")
    proceeds_line: int | None = Field(default=None, ge=1, description="Ledger line of that credit.")
    gain_loss_account: Account | None = Field(
        default=None, description="Account taking the gain or loss, when the category names none.")


class ReverseDisposal(AssetNumber):
    reversal_date: date | None = Field(default=None, description="Date of the reversal. Defaults to today.")


def _live_account(row, words):
    if row["is_group"] or row["frozen"]:
        raise Refusal(words, "fa_proceeds_account")
    return row


def _earlier_disposals(ctx, row, when):
    """The reversed disposals of every asset that held this asset's cost, its own included: a line removed and
    registered again, or a line a journal moved the cost from or to, is the same cost. One reversed after its own
    date stays in the books until the reversal date, so a disposal dated before that would count the cost, the
    proceeds and the gain twice in between. One reversed on its own date stands on no day."""
    cost_line = line_chain(ctx, row["source_posting_id"], row["ledger_line"])[0]
    reversed_ones = ctx.conn.execute(select(disposal, asset.c.number.label("asset_number"), asset.c.source_posting_id,
        asset.c.ledger_line).join(asset, disposal.c.asset_id == asset.c.id).where(
        disposal.c.company_id == ctx.company_id, asset.c.company_id == ctx.company_id,
        disposal.c.status == "reversed").order_by(disposal.c.reversal_date.desc(), disposal.c.id)).mappings().all()
    earlier = [r for r in reversed_ones
               if line_chain(ctx, r["source_posting_id"], r["ledger_line"])[0] == cost_line]
    last = next((r for r in earlier if r["disposal_date"] < r["reversal_date"]), None)
    if last is not None and when < last["reversal_date"]:
        raise Refusal(f"{last['asset_number']} was disposed of on {last['disposal_date']} and that disposal was "
                      f"reversed on {last['reversal_date']}. Give a disposal date on or after {last['reversal_date']}.",
                      "asset_disposal_overlaps", field="disposal_date")
    return earlier


def _check_date(ctx, row, source, when):
    """A disposal credits the cost account, so it is dated no earlier than the cost it takes off; nor earlier than an
    earlier disposal of that cost allows. The later of the two limits answers, so the date a refusal gives works."""
    booked = source["posting_date"]
    earlier = _earlier_disposals(ctx, row, max(when, booked))
    if when < booked:
        raise Refusal(f"{row['number']} cannot be disposed of on {when}: its cost document {row['source_document']} "
                      f"is posted on {booked}. Give a disposal date on or after {booked}.",
                      "asset_disposal_before_cost", field="disposal_date")
    return earlier


def _check_cost(ctx, row, source, rows):
    """A reversed cost posting leaves nothing for a disposal to take off, on any date, so this answers before the date.
    The reversal cannot itself be reversed: the asset comes off the line, and a cost recorded again is a new asset."""
    if not reversed_source(ctx, source):
        return
    posted = ", ".join(line_label(row["number"], rows, r) for r in rows if r["status"] == "posted")
    first = (f"Reverse its posted depreciation first ({posted}), then remove the asset." if posted
             else "Remove the asset.")
    raise Refusal(f"{row['number']} cannot be disposed of: its cost document {row['source_document']} is reversed, "
                  f"so there is no cost to take off. {first} If the cost was right, record it again, add the asset "
                  "from the new document and dispose of that one.", "fa_source_reversed", field="asset")


def _depreciation_through(ctx, row, rows, when):
    after = [r for r in rows if r["status"] == "posted" and r["date"] > when]
    if after:
        names = ", ".join(line_label(row["number"], rows, r) for r in after)
        raise Refusal(f"{row['number']} has depreciation posted after {when}: {names}. Reverse them first.",
                      "asset_disposal_backdated")
    plan = []
    for month in rows:
        if month["status"] != "planned" or month["frozen"]:
            continue
        if month["date"] <= when:
            amount = Decimal(month["amount"])
            if amount > 0:
                plan.append(dict(action="existing", line=month, date=month["date"], amount=amount))
            continue
        if month["date"].replace(day=1) <= when < month["date"]:
            days = monthrange(when.year, when.month)[1]
            amount = quantize(Decimal(month["amount"]) * when.day / days, ctx.currency)
            if amount > 0:
                plan.append(dict(action="part", line=month, date=when, amount=amount))
        break
    # a whole month moved to the day of its reversal, because its own month was not open, is due in full: a disposal
    # before that day would cut it, and a part month on that day cannot share the day with it. The refusal names the
    # last such line, so that the day it gives works.
    moved = [month for month in rows if month["status"] in ("planned", "posted") and not month["frozen"]
             and month["date"] >= when and scheduled_day(rows, month) != month["date"]]
    if any(m["date"] > when for m in moved) or (moved and any(p["action"] == "part" for p in plan)):
        last = max(moved, key=lambda m: m["date"])
        state = "due" if last["status"] == "planned" else "posted"
        raise Refusal(f"{row['number']} has the depreciation of {label(row['number'], scheduled_day(rows, last))} "
                      f"{state} on {last['date']}. Give a disposal date after {last['date']}.",
                      "asset_disposal_before_depreciation", field="disposal_date")
    return plan


def _credited(ctx, rows):
    """What the asset's standing depreciation postings credited to each accumulated account. The category may name
    another account by now."""
    ids = [r["posting_id"] for r in rows if r["status"] == "posted"]
    totals: dict[str, Decimal] = defaultdict(Decimal)
    if ids:
        entry = m.ledger_entry
        for credit in ctx.conn.execute(select(entry.c.account_id, entry.c.functional_credit).where(
                entry.c.company_id == ctx.company_id, entry.c.posting_id.in_(ids))):
            if credit.functional_credit > 0:  # money is stored as text, so the sign is read here
                totals[credit.account_id] += credit.functional_credit
    return totals


def _line_moves(ctx, posting_id, line_no):
    """The standing moves that took the ledger line to another account and what undoes them; nothing when the
    transactions app is off in these books."""
    try:
        return call_service(ctx, APP, "transactions.line_moves", {"posting_id": posting_id, "line": line_no})
    except Refusal as exc:
        if exc.code != "plugin_not_enabled" or exc.data.get("plugin") != "transactions":
            raise
        return {"moves": [], "undo": [], "moved_on": None}


def _named(account):
    return f"{account['number']} {account['name']}"


def _bring_back(account):
    return f"bring back {_named(account)}, which is archived"


def _sentence(words):
    return words[0].upper() + words[1:]


def _moved_to(ctx, moves):
    account = by_id(ctx, m.account, moves[-1]["account_id"])
    journals = ", ".join(move["journal"] for move in moves)
    return f"was moved to {_named(account)} by {'journal' if len(moves) == 1 else 'journals'} {journals}"


def _took(ctx, posting_id, line_no):
    """The standing disposals that already took off the amount of this line: one that counts a line it has been on as
    its proceeds, or whose asset's cost such a line is."""
    return standing_disposals(ctx, *(condition for held in line_chain(ctx, posting_id, line_no)
                                     for condition in counts_line(*held)))


def _reversal_way(ctx, standing):
    """How to reverse these disposals: the archived accounts to bring back first, the steps in words, the sentences on
    the dates, and whether a date leaves days in between. None when the books allow no reversal of one of them: an
    account it posted to is merged away, or no day is open for it."""
    archived, steps, dated, gap = {}, [], [], False
    for gone in standing:
        postings = [gone["posting_id"], *ctx.conn.execute(select(line.c.posting_id).join(
            dline, dline.c.schedule_line_id == line.c.id).where(
            dline.c.company_id == ctx.company_id, dline.c.disposal_id == gone["id"],
            line.c.status == "posted")).scalars().all()]
        entry = m.ledger_entry
        for account_id in ctx.conn.execute(select(entry.c.account_id).where(entry.c.company_id == ctx.company_id,
                entry.c.posting_id.in_(postings))).scalars().all():
            account = by_id(ctx, m.account, account_id)
            if account["merged_into_id"] is not None:
                return None
            if account["frozen"]:
                archived[account_id] = account
        own = gone["disposal_date"]
        day = _open_day(ctx, own)
        if day is None:
            return None
        name = f"the disposal of {gone['asset_number']}"
        steps.append(f"reverse {name}")
        if day == own:
            dated.append(f"Give the reversal of {name} the date {day}, its own disposal date.")
        else:
            gap = True
            dated.append(f"The books are not open on {own}, so give the reversal of {name} the date {day} and date "
                         "the new disposal on or after it.")
    return archived, steps, dated, gap


def _open_day(ctx, since):
    """The date to give the undo of what is dated `since`: that day, or today when the books are closed on it. None
    when neither can be posted to."""
    for day in (since, ctx.today):
        if day >= since:
            try:
                ledger.open_period(ctx, day)
            except Refusal:
                continue
            return day
    return None


def _undo_way(ctx, found, took=()):
    """How to undo the moves: the steps in words and the sentences on the dates. The disposals in `took`, and those
    that count a move journal, are reversed first. None when the books allow no undo: an account of a journal
    or of such a disposal is merged away, or no day is open for it."""
    moved_on = date.fromisoformat(found["moved_on"])
    day = _open_day(ctx, moved_on)
    if day is None or day > ctx.today:  # a journal cannot be dated in the future, so neither can its undo
        return None
    accounts_used, holders = {}, {gone["id"]: gone for gone in took}
    for step in found["undo"]:
        entry = m.ledger_entry
        for account_id in ctx.conn.execute(select(entry.c.account_id).where(entry.c.company_id == ctx.company_id,
                entry.c.posting_id == step["posting_id"]).order_by(entry.c.line_no)).scalars().all():
            account = by_id(ctx, m.account, account_id)
            if account["merged_into_id"] is not None:
                return None
            if account["frozen"]:
                accounts_used[account_id] = account
        holders.update((gone["id"], gone) for gone in standing_disposals(ctx, *counts_posting(ctx, step["posting_id"])))
    reversal = _reversal_way(ctx, sorted(holders.values(), key=lambda gone: gone["asset_number"]))
    if reversal is None:
        return None
    archived, reverses, dated, gap = reversal
    accounts_used.update(archived)
    first = [_bring_back(account) for account in sorted(accounts_used.values(), key=lambda row: row["number"])]
    first += reverses
    undo = f"undo {', then '.join(step['journal'] for step in found['undo'])}"
    if not first:
        undo += " first"
    if day == moved_on:
        dated.append(f"Give the undo the date {day}, the day of the move{'' if gap else ', so that no gap stays'}.")
    else:
        dated.append(f"The books are not open on {moved_on}, so give the undo the date {day} and date the disposal on "
                     "or after it.")
    return ", then ".join([*first, undo]), " ".join(dated)


def _cost_taken(ctx, row, lead, took, options):
    """The refusal of a cost that another standing disposal already took off. Removing this asset always leaves the
    books right; reversing the other disposal is offered when the books allow it."""
    others = " and ".join(gone["asset_number"] for gone in took)
    rows = lines_of(ctx, row["id"])
    posted = ", ".join(line_label(row["number"], rows, r) for r in rows if r["status"] == "posted")
    words = (f"Reverse the posted depreciation of {row['number']} ({posted}), then remove it." if posted
             else f"Remove {row['number']}.")
    reversal = _reversal_way(ctx, took)
    if reversal is not None:
        archived, reverses, dated, gap = reversal
        steps = [*map(_bring_back, sorted(archived.values(), key=lambda account: account["number"])), *reverses]
        words += (f" Or {', then '.join(steps)}, then dispose of {row['number']}. {' '.join(dated)}"
                  f"{'' if gap else ' No gap stays then.'}")
    return Refusal(f"{lead} The disposal of {others} already took that cost off, so {row['number']} cannot take it off "
                   f"again. {words}", "moved_by_journal", field="asset", options=options)


def _unmoved_cost_account(ctx, row):
    """The account of a cost that stands where it was posted: its own, or the one that account was merged into."""
    account = by_id(ctx, m.account, row["cost_account_id"])
    if account["merged_into_id"] is None:
        return account["id"]
    stands = counting_account(ctx, account["id"])
    if stands["frozen"]:
        raise Refusal(f"{_named(account)} was merged into {_named(stands)}, which is archived. Bring it back first, "
                      f"then dispose of {row['number']}.", "frozen_account", field="asset")
    return stands["id"]


def _cost_account(ctx, row):
    """The account the disposal takes the cost off. A cost line that was moved away must be undone first, since
    clearing the cost account would take it off a second time. Where the books allow no undo, or the moves led back
    to the cost account or an account merged with it, the cost is taken off the account that counts it now; never
    when another standing disposal already took it off."""
    found = _line_moves(ctx, row["source_posting_id"], row["ledger_line"])
    took = _took(ctx, row["source_posting_id"], row["ledger_line"])
    words = f"Line {row['source_line']} of {row['source_document']}, the cost of asset {row['number']},"
    if not found["moves"]:
        if took:
            raise _cost_taken(ctx, row, f"{words} holds an amount that a journal moved there.", took,
                              [gone["asset_number"] for gone in took])
        return _unmoved_cost_account(ctx, row)
    stands = counting_account(ctx, found["moves"][-1]["account_id"])
    lead = f"{words} {_moved_to(ctx, found['moves'])}"
    journals = [move["journal"] for move in found["moves"]]
    if stands["id"] != counting_account(ctx, row["cost_account_id"])["id"]:
        way = _undo_way(ctx, found, took)
        if way is not None:
            steps, dated = way
            raise Refusal(f"{lead}, so the asset cannot be disposed of yet. {_sentence(steps)}, then dispose of "
                          f"{row['number']}. {dated}", "moved_by_journal", field="asset", options=journals)
    if took:
        raise _cost_taken(ctx, row, f"{lead}.", took, journals)
    if stands["frozen"]:
        raise Refusal(f"{lead}. {_named(stands)} is archived. Bring it back first, then dispose of "
                      f"{row['number']}.", "moved_by_journal", field="asset", options=journals)
    return stands["id"]


def _counted_already(ctx, words, took, field, code, options=None):
    """The refusal of a credit whose amount a standing disposal already counts."""
    others = " and ".join(gone["asset_number"] for gone in took)
    reversal = _reversal_way(ctx, took)
    if reversal is None:
        way = "Count another credit."
    else:
        archived, reverses, dated, gap = reversal
        steps = [*map(_bring_back, sorted(archived.values(), key=lambda account: account["number"])), *reverses]
        way = (f"{_sentence(', then '.join(steps))}{' first' if len(steps) == 1 else ''}, or count another credit. "
               f"{' '.join(dated)}")
    return Refusal(f"{words} {others}. {way}", code, field=field, options=options)


def _moved_proceeds(ctx, document, entry, found, took):
    """The refusal of a moved credit. It offers only what works: the last move's own line when that is income, undoing
    the moves, and when the books allow neither, a new journal with a credit to count."""
    moves = found["moves"]
    last = moves[-1]["journal"]
    journals = [move["journal"] for move in moves]
    stands = counting_account(ctx, moves[-1]["account_id"])
    lead = f"Line {entry['line_no']} of {document} {_moved_to(ctx, moves)}, so it cannot be counted for a sale."

    def refusal(words):
        return Refusal(f"{lead} {words}", "moved_by_journal", field="proceeds_line", options=journals)

    if took:
        moved_to = posting_of_number(ctx, APP, last)["id"]
        at_end = any(gone["proceeds_posting_id"] == moved_to and gone["proceeds_line"] == 2 for gone in took)
        what = f"Line 2 of {last}" if at_end else "Its amount"
        return _counted_already(ctx, f"{lead} {what} is already counted for", took, "proceeds_line",
                                "moved_by_journal", journals)
    count = None
    if stands["root_type"] == "income":
        count = f"count line 2 of {last} instead"
        if stands["frozen"]:
            count = f"{_bring_back(stands)}, then {count}"
    way = _undo_way(ctx, found)
    if way is not None:
        steps, dated = way
        return refusal(f"{_sentence(count)}, or {steps}. {dated}" if count else f"{_sentence(steps)}. {dated}")
    if count:
        return refusal(f"{_sentence(count)}.")
    back = f"{_sentence(_bring_back(stands))}. Then record" if stands["frozen"] else "Record"
    return refusal(f"{back} a journal that debits {_named(stands)} and credits an income account with "
                   f"{fmt(entry['functional_credit'], ctx.currency)}, then count its credit line.")


def _income_left(ctx, posting_id, line_no):
    """What the sales app says is left of this income line of an invoice, after its standing credits and discounts;
    nothing when that app is off in these books."""
    taken = [{"line": gone["proceeds_line"], "amount": gone["proceeds"]}
             for gone in standing_disposals(ctx, disposal.c.proceeds_posting_id == posting_id)]
    try:
        return call_service(ctx, APP, "sales.income_left", {"posting_id": posting_id, "line": line_no,
                                                             "taken": taken})
    except Refusal as exc:
        if exc.code != "plugin_not_enabled" or exc.data.get("plugin") != "sales":
            raise
        return None


def _nothing_left(ctx, document, line_no, found):
    """The refusal of an invoice line of which nothing is left to count. Its figures are what is taken off this line,
    which can be less than what was given back on the invoice."""
    why = (f"all of its {fmt(Decimal(found['given_back']), ctx.currency)} {ctx.currency} is taken off this line by "
           "credit notes and discounts.")
    if Decimal(found["unsure"]) > 0:
        why += (f" The books cannot tell which line {fmt(Decimal(found['unsure']), ctx.currency)} {ctx.currency} of "
                "that belongs to, so it is taken off this one.")
        if found["others"]:
            why += f" Another line of this invoice can still be counted: line {found['others'][0]}."
    return Refusal(f"Line {line_no} of {document} cannot be counted for a sale: {why} Scrap the asset, or give the "
                   "amount received.", "fa_proceeds_given_back", field="proceeds_line")


def _proceeds(ctx, inp, row):
    given = [inp.proceeds_account is not None or inp.proceeds_amount is not None,
             inp.proceeds_document is not None or inp.proceeds_line is not None]
    if inp.kind == "scrap":
        if any(given):
            raise Refusal("A scrap takes no proceeds.", "invalid_field", field="kind")
        return Decimal(0), None, None, None, None, None
    if given[0] == given[1]:
        raise Refusal("A sale takes the amount received now or one posted credit, not both and not neither.",
                      "invalid_field", field="proceeds_account")
    if given[0]:
        if inp.proceeds_account is None or inp.proceeds_amount is None:
            raise Refusal("Give the account and the amount received now.", "invalid_field",
                          field="proceeds_account")
        try:
            amount = to_amount(inp.proceeds_amount, ctx.currency)
        except MoneyError:
            raise Refusal("The proceeds amount is not a money amount.", "invalid_field",
                          field="proceeds_amount") from None
        if amount <= 0:
            raise Refusal("The proceeds amount must be more than zero.", "invalid_field",
                          field="proceeds_amount")
        account = _live_account(accounts.find_account(ctx, inp.proceeds_account),
                                "That account cannot receive sale proceeds.")
        return amount, account, None, None, None, None
    if inp.proceeds_document is None or inp.proceeds_line is None:
        raise Refusal("Give the document number and its credit line.", "invalid_field",
                      field="proceeds_document")
    document = inp.proceeds_document.strip().upper()
    posting = posting_of_number(ctx, APP, document)
    if posting is None:
        raise Refusal(f"I can't find {document} in these books.", "voucher_unknown", field="proceeds_document")
    if reversed_source(ctx, posting):
        raise Refusal(f"{document} is reversed, so its credit cannot be counted for a sale.",
                      "fa_source_reversed", field="proceeds_document")
    if posting["voucher_type"] not in PROCEEDS_VOUCHERS:
        raise Refusal(f"Line {inp.proceeds_line} of {document} cannot be counted as the proceeds of a sale.",
                      "fa_proceeds_source", field="proceeds_document")
    entry = ctx.conn.execute(select(m.ledger_entry).where(m.ledger_entry.c.company_id == ctx.company_id,
        m.ledger_entry.c.posting_id == posting["id"],
        m.ledger_entry.c.line_no == inp.proceeds_line)).mappings().first()
    if entry is None:
        raise Refusal(f"Line {inp.proceeds_line} of {document} is not in these books.", "fa_wrong_line",
                      field="proceeds_line")
    if entry["functional_credit"] <= 0:
        raise Refusal(f"Line {inp.proceeds_line} of {document} is not a credit.", "fa_wrong_line",
                      field="proceeds_line")
    account = by_id(ctx, m.account, entry["account_id"])
    if account["root_type"] != "income":
        raise Refusal(f"Line {inp.proceeds_line} of {document} cannot be counted as the proceeds of a sale.",
                      "fa_proceeds_source", field="proceeds_line")
    claim = standing_disposals(ctx, counts_line(posting["id"], inp.proceeds_line)[0])
    if claim:
        raise Refusal(f"That line is already counted for {claim[0]['asset_number']}.", "asset_line_taken",
                      field="proceeds_line")
    took = _took(ctx, posting["id"], inp.proceeds_line)
    found = _line_moves(ctx, posting["id"], inp.proceeds_line)
    if found["moves"]:
        raise _moved_proceeds(ctx, document, entry, found, took)
    if took:
        raise _counted_already(ctx, f"The amount of line {inp.proceeds_line} of {document} is already counted for",
                               took, "proceeds_line", "asset_line_taken")
    stands = counting_account(ctx, account["id"])
    if stands["frozen"]:
        raise Refusal(f"Line {inp.proceeds_line} of {document} is counted on {_named(stands)}, which is archived. "
                      "Bring it back first, then count the line.", "frozen_account", field="proceeds_line")
    amount, found = entry["functional_credit"], None
    if posting["voucher_type"] == "sales_invoice":
        found = _income_left(ctx, posting["id"], inp.proceeds_line)
    if found is not None:
        if Decimal(found["left"]) <= 0:
            raise _nothing_left(ctx, document, inp.proceeds_line, found)
        amount = Decimal(found["left"])
    return amount, stands, posting, entry, document, found


def _gain_account(ctx, inp, cat, gain):
    said = inp.gain_loss_account
    if said is not None:
        account = accounts.find_account(ctx, said)
        check_gain_loss(account)
        return account
    if gain == 0:
        return None
    if cat.get("gain_loss_account_id"):
        account = by_id(ctx, m.account, cat["gain_loss_account_id"])
        check_gain_loss(account)
        return account
    raise Refusal("Say which account takes the gain or loss on this disposal.", "fa_gain_loss_account",
                  field="gain_loss_account")


def disposal_plan(ctx, inp):
    row = find_asset(ctx, inp.asset)
    if row["status"] == "removed":
        raise Refusal(f"Asset {row['number']} has been removed.", "invalid_field", field="asset")
    if row["status"] == "disposed":
        raise disposed_refusal(ctx, row)
    cat = by_id(ctx, category, row["category_id"])
    rows = lines_of(ctx, row["id"])
    when = inp.disposal_date
    source = by_id(ctx, m.posting, row["source_posting_id"])
    _check_cost(ctx, row, source, rows)
    earlier = _check_date(ctx, row, source, when)
    depr = _depreciation_through(ctx, row, rows, when)
    credited = _credited(ctx, rows)
    for item in depr:
        credited[cat["accumulated_account_id"]] += item["amount"]
    accumulated = sum(credited.values(), Decimal(0))
    unscheduled = (when >= row["in_use_date"].replace(day=1)
                   and not any(r["status"] in ("planned", "posted") for r in rows))
    cost = Decimal(row["cost"])
    book = cost - accumulated
    cost_account_id = _cost_account(ctx, row)
    proceeds, proceeds_account, proceeds_posting, proceeds_entry, proceeds_document, counted = _proceeds(ctx, inp, row)
    given_back = Decimal(counted["given_back"]) if counted else Decimal(0)
    gain = proceeds - book
    gain_account = _gain_account(ctx, inp, cat, gain)
    tags = {"Asset": row["number"]}
    for item in depr:
        month = item["line"]
        entries = [ledger.Line(cat["depreciation_account_id"], debit=item["amount"], dimensions=tags),
                   ledger.Line(cat["accumulated_account_id"], credit=item["amount"], dimensions=tags)]
        item["entries"] = entries
        item["voucher_id"] = month["id"] if item["action"] == "existing" else new_id()
        try:
            ledger.check_post(ctx, item["date"], VOUCHER, item["voucher_id"], entries)
        except Refusal as exc:
            raise at_line(row["number"], month["date"], exc) from exc
    entries = []
    if proceeds > 0:
        entries.append(ledger.Line(proceeds_account["id"], debit=proceeds, dimensions=tags))
    for account_id in sorted(credited, key=lambda key: by_id(ctx, m.account, key)["number"]):
        entries.append(ledger.Line(account_id, debit=credited[account_id], dimensions=tags))
    entries.append(ledger.Line(cost_account_id, credit=cost, dimensions=tags))
    if gain > 0:
        entries.append(ledger.Line(gain_account["id"], credit=gain, dimensions=tags))
    elif gain < 0:
        entries.append(ledger.Line(gain_account["id"], debit=-gain, dimensions=tags))
    ledger.check_post(ctx, when, DISPOSAL, new_id(), entries)
    source_entry = ctx.conn.execute(select(m.ledger_entry).where(
        m.ledger_entry.c.company_id == ctx.company_id, m.ledger_entry.c.posting_id == source["id"],
        m.ledger_entry.c.line_no == row["ledger_line"])).mappings().one()
    reads = [(asset.name, row["id"]), (category.name, cat["id"]), ("posting", source["id"]),
             ("ledger_entry", source_entry["id"]), ("posting_chain_head", ctx.company_id),
             ("account", row["cost_account_id"]), ("account", cat["accumulated_account_id"]),
             *[("posting", r["posting_id"]) for r in rows if r["status"] == "posted"],
             ("fiscal_period", ledger.open_period(ctx, when)["id"]), *tag_reads(ctx, row)]
    reads.extend((line.name, r["id"]) for r in rows)
    reads.extend((disposal.name, r["id"]) for r in earlier)
    for item in depr:
        reads.append((line.name, item["line"]["id"]))
        reads.append(("fiscal_period", ledger.open_period(ctx, item["date"])["id"]))
        reads.extend(("account", entry.account_id) for entry in item["entries"])
    reads.extend(("account", entry.account_id) for entry in entries)
    if proceeds_posting is not None:
        reads.extend([("posting", proceeds_posting["id"]), ("ledger_entry", proceeds_entry["id"])])
    return dict(row=row, cat=cat, rows=rows, depr=depr, accumulated=accumulated, cost=cost, book=book,
                proceeds=proceeds, proceeds_account=proceeds_account, proceeds_posting=proceeds_posting,
                proceeds_entry=proceeds_entry, proceeds_document=proceeds_document, gain=gain,
                given_back=given_back, unsure=Decimal(counted["unsure"]) if counted else Decimal(0),
                gain_account=gain_account, entries=entries, unscheduled=unscheduled,
                total=sum((entry.debit for entry in entries), Decimal(0)), reads=reads)


def _book_lines(shown, ctx, entries):
    for entry in entries:
        account = by_id(ctx, m.account, entry.account_id)
        side = "debit" if entry.debit else "credit"
        value = entry.debit if entry.debit else entry.credit
        shown.book(f"{account['number']} {account['name']}: {side} {shown.amount(value)}")


def _budget_preview(ctx, inp, plan):
    dated = [(item["date"], item["entries"]) for item in plan["depr"]] + [(inp.disposal_date, plan["entries"])]
    lines = [{"account_id": ln.account_id, "date": when.isoformat(),
              "debit": str(ln.debit), "credit": str(ln.credit), "dimensions": ln.dimensions}
             for when, entries in dated for ln in entries]
    try:
        return call_service(ctx, APP, "budgets.spend_left", {"lines": lines, "warn_only": True})
    except Refusal as exc:
        if exc.code != "plugin_not_enabled" or exc.data.get("plugin") != "budgets":
            raise
        return {"rows": [], "read_set": [], "asks": False}


def dispose_read_set(ctx, inp):
    plan = disposal_plan(ctx, inp)
    return [*plan["reads"], *map(tuple, _budget_preview(ctx, inp, plan)["read_set"])]


def preview_dispose(ctx, inp):
    plan = disposal_plan(ctx, inp)
    row = plan["row"]
    sh = Shown(ctx.currency)
    sh.title("Sell an asset" if inp.kind == "sell" else "Scrap an asset")
    sh.line("Asset", f"{row['number']} {row['name']}")
    sh.line("Date", inp.disposal_date.isoformat())
    extra = sum((item["amount"] for item in plan["depr"]), Decimal(0))
    if extra:
        sh.line("Depreciation through the date", f"{sh.amount(extra)} {ctx.currency}")
    if plan["unscheduled"]:
        sh.line("Schedule", f"No depreciation schedule covers the months to {inp.disposal_date}; "
                "no depreciation is posted for them.")
    sh.line("Accumulated depreciation", f"{sh.amount(plan['accumulated'])} {ctx.currency}")
    sh.line("Book value", f"{sh.amount(plan['book'])} {ctx.currency}")
    if inp.kind == "sell":
        sh.line("Proceeds", f"{sh.amount(plan['proceeds'])} {ctx.currency}")
        if plan["proceeds_entry"] is not None:
            account = by_id(ctx, m.account, plan["proceeds_entry"]["account_id"])
            whole = plan["proceeds"] + plan["given_back"]
            sh.line("Proceeds credit", f"{plan['proceeds_document']} line {plan['proceeds_entry']['line_no']}, "
                    f"account {account['number']} {account['name']}, {sh.amount(whole)} {ctx.currency}")
            if plan["given_back"]:
                sh.line("Given back", f"{sh.amount(plan['given_back'])} {ctx.currency} by credit notes and discounts")
                if plan["unsure"]:
                    sh.line("Cannot be told apart", f"The books cannot tell which line {sh.amount(plan['unsure'])} "
                            f"{ctx.currency} of what was given back belongs to, so it is taken off this one.")
                sh.line("Counted", f"{sh.amount(plan['proceeds'])} {ctx.currency}")
        gain = plan["gain"]
        shown_gain = sh.amount(abs(gain))
        sh.line("Gain" if gain >= 0 else "Loss", f"{shown_gain} {ctx.currency}")
    elif plan["gain"] < 0:
        sh.line("Loss", f"{sh.amount(-plan['gain'])} {ctx.currency}")
    for item in plan["depr"]:
        _book_lines(sh, ctx, item["entries"])
    _book_lines(sh, ctx, plan["entries"])
    budget = _budget_preview(ctx, inp, plan)
    show_budget_rows(sh, budget["rows"])
    return Preview(sh.card(), state_token(row["id"], inp.disposal_date.isoformat(), inp.kind, plan["unscheduled"]),
                   needs=ApprovalNeeds(amount=plan["total"]), policy_class="ask" if budget["asks"] else None)


def commit_dispose(ctx, inp, key):
    plan = disposal_plan(ctx, inp)
    row = plan["row"]
    linked, posting_ids = [], []
    for item in plan["depr"]:
        posted = ledger.post(ctx, item["date"], VOUCHER, item["voucher_id"], item["entries"])
        posting_ids.append(posted.posting_id)
        if item["action"] == "existing":
            linked.append((item["line"]["id"], False))
            ctx.conn.execute(line.update().where(line.c.company_id == ctx.company_id, line.c.id == item["line"]["id"])
                             .values(status="posted", posting_id=posted.posting_id))
        else:
            linked.append((item["voucher_id"], True))
            ctx.conn.execute(line.insert().values(id=item["voucher_id"], company_id=ctx.company_id, asset_id=row["id"],
                line_no=item["line"]["line_no"], date=inp.disposal_date,
                amount=canonical(item["amount"], ctx.currency), status="posted", posting_id=posted.posting_id))
    disposal_id = new_id()
    posted = ledger.post(ctx, inp.disposal_date, DISPOSAL, disposal_id, plan["entries"])
    try:
        call_service(ctx, APP, "budgets.check_spend", {
            "posting_ids": [*posting_ids, posted.posting_id], "operation_key": key,
            "document": f"Disposal of {row['number']}", "warn_only": True})
    except Refusal as exc:
        if exc.code != "plugin_not_enabled" or exc.data.get("plugin") != "budgets":
            raise
    ctx.conn.execute(disposal.insert().values(id=disposal_id, company_id=ctx.company_id, asset_id=row["id"],
        kind=inp.kind, disposal_date=inp.disposal_date, posting_id=posted.posting_id, status="active",
        cost=canonical(plan["cost"], ctx.currency), accumulated=canonical(plan["accumulated"], ctx.currency),
        book_value=canonical(plan["book"], ctx.currency), gain_loss=canonical(plan["gain"], ctx.currency),
        proceeds=canonical(plan["proceeds"], ctx.currency),
        proceeds_account_id=plan["proceeds_account"]["id"] if plan["proceeds_account"] else None,
        proceeds_posting_id=plan["proceeds_posting"]["id"] if plan["proceeds_posting"] else None,
        proceeds_line=plan["proceeds_entry"]["line_no"] if plan["proceeds_entry"] else None,
        gain_loss_account_id=plan["gain_account"]["id"] if plan["gain_account"] else None))
    if linked:
        ctx.conn.execute(dline.insert(), [dict(id=new_id(), company_id=ctx.company_id, disposal_id=disposal_id,
            schedule_line_id=line_id, is_part=is_part) for line_id, is_part in linked])
    ctx.conn.execute(asset.update().where(asset.c.company_id == ctx.company_id, asset.c.id == row["id"])
                     .values(status="disposed"))
    ctx.conn.execute(line.update().where(line.c.company_id == ctx.company_id, line.c.asset_id == row["id"],
                                         line.c.status == "planned").values(frozen=True))
    audit(ctx, "dispose_asset", asset.name, row["id"], detail={"disposal": disposal_id})
    sh = Shown(ctx.currency)
    proceeds = sh.amount(plan["proceeds"], "proceeds", row["number"])
    accum = sh.amount(plan["accumulated"], "accumulated", row["number"])
    gain = sh.amount(plan["gain"], "gain_loss", row["number"])
    text = (f"Disposed of asset {row['number']} on {inp.disposal_date}: proceeds {proceeds} {ctx.currency}, "
            f"accumulated depreciation {accum} {ctx.currency}, gain or loss {gain} {ctx.currency}.")
    data = {"asset": row["number"], "kind": inp.kind, "date": inp.disposal_date.isoformat(),
            "proceeds": canonical(plan["proceeds"], ctx.currency),
            "accumulated": canonical(plan["accumulated"], ctx.currency),
            "book_value": canonical(plan["book"], ctx.currency),
            "gain_loss": canonical(plan["gain"], ctx.currency), "status": "disposed"}
    if plan["proceeds_entry"] is not None:
        document, line_no = plan["proceeds_document"], plan["proceeds_entry"]["line_no"]
        if plan["given_back"]:
            text += (f" Proceeds are the {proceeds} {ctx.currency} left of the credit on line {line_no} of "
                     f"{document}: {sh.amount(plan['given_back'])} {ctx.currency} was given back.")
        else:
            text += f" Proceeds are the credit on line {line_no} of {document}."
        data.update(proceeds_document=document, proceeds_line=line_no)
    return Result(text, data, amounts=sh.amounts)


def reversal_plan(ctx, inp):
    row = find_asset(ctx, inp.asset)
    if row["status"] != "disposed":
        raise Refusal(f"{row['number']} is not disposed of.", "fa_not_disposed", field="asset")
    gone = active_disposal(ctx, row["id"])
    if gone is None:
        raise Refusal(f"{row['number']} is not disposed of.", "fa_not_disposed", field="asset")
    when = inp.reversal_date or ctx.today
    entries = ledger.check_reverse(ctx, gone["posting_id"], when)
    depr_lines = []
    links = ctx.conn.execute(select(dline).where(dline.c.company_id == ctx.company_id,
        dline.c.disposal_id == gone["id"]).order_by(dline.c.id)).mappings().all()
    for link_row in links:
        candidate = by_id(ctx, line, link_row["schedule_line_id"])
        if candidate["status"] == "posted":
            depr_lines.append((candidate, ledger.check_reverse(ctx, candidate["posting_id"], when),
                               bool(link_row["is_part"])))
    depr_lines.sort(key=lambda item: (item[0]["date"], item[0]["line_no"]))
    frozen = ctx.conn.execute(select(line).where(line.c.company_id == ctx.company_id,
        line.c.asset_id == row["id"], line.c.frozen.is_(True)).order_by(line.c.date)).mappings().all()
    reads = [(asset.name, row["id"]), (disposal.name, gone["id"]), ("posting", gone["posting_id"]),
             ("posting_chain_head", ctx.company_id),
             ("fiscal_period", ledger.open_period(ctx, when)["id"]), *tag_reads(ctx, row)]
    reads.extend(("account", entry.account_id) for entry in entries)
    for depr_line, depr_entries, _is_part in depr_lines:
        reads.extend([(line.name, depr_line["id"]), ("posting", depr_line["posting_id"]),
                      (dline.name, next(r["id"] for r in links if r["schedule_line_id"] == depr_line["id"]))])
        reads.extend(("account", entry.account_id) for entry in depr_entries)
    reads.extend((line.name, r["id"]) for r in frozen)
    total = sum((entry.debit for entry in entries), Decimal(0))
    return dict(row=row, gone=gone, when=when, entries=entries, depr_lines=depr_lines,
                frozen=frozen, total=total, reads=reads)


def preview_reverse_disposal(ctx, inp):
    plan = reversal_plan(ctx, inp)
    row, gone = plan["row"], plan["gone"]
    sh = Shown(ctx.currency)
    sh.title("Reverse a disposal")
    sh.line("Asset", f"{row['number']} {row['name']}")
    sh.line("Disposal date", gone["disposal_date"].isoformat())
    sh.line("Reversal date", plan["when"].isoformat())
    if inp.reversal_date is None:
        iso = plan["when"].isoformat()
        sh.filled("reversal_date", iso, "today", f"{iso}: you did not send reversal_date, so today is used.")
    if plan["when"] > gone["disposal_date"]:
        sh.warning(f"The reversal is dated {plan['when']}. {row['number']} cannot be disposed of again before that "
                   f"date: a new disposal must be dated on or after it. To date a new disposal earlier than that, "
                   f"give {gone['disposal_date']} as the reversal date.")
    sh.line("Amount", f"{sh.amount(plan['total'])} {ctx.currency}")
    rows = lines_of(ctx, row["id"])
    for depr_line, depr_entries, _is_part in plan["depr_lines"]:
        sh.line("Depreciation", f"{line_label(row['number'], rows, depr_line)} will reverse too.")
        _book_lines(sh, ctx, depr_entries)
    _book_lines(sh, ctx, plan["entries"])
    return Preview(sh.card(), state_token(gone["id"], plan["when"].isoformat()),
                   needs=ApprovalNeeds(amount=plan["total"]))


def commit_reverse_disposal(ctx, inp, key):
    plan = reversal_plan(ctx, inp)
    row, gone, when = plan["row"], plan["gone"], plan["when"]
    reversal = ledger.reverse(ctx, gone["posting_id"], when)
    for depr, _entries, is_part in plan["depr_lines"]:
        reversed_posting = ledger.reverse(ctx, depr["posting_id"], when)
        ctx.conn.execute(line.update().where(line.c.company_id == ctx.company_id, line.c.id == depr["id"])
                         .values(status="reversed", reversal_posting_id=reversed_posting.posting_id))
        if not is_part:
            ctx.conn.execute(line.insert().values(id=new_id(), company_id=ctx.company_id, asset_id=row["id"],
                line_no=depr["line_no"], date=depr["date"], amount=depr["amount"], status="planned",
                replaces_id=depr["id"]))
    ctx.conn.execute(disposal.update().where(disposal.c.company_id == ctx.company_id, disposal.c.id == gone["id"])
                     .values(status="reversed", reversal_posting_id=reversal.posting_id, reversal_date=when))
    ctx.conn.execute(asset.update().where(asset.c.company_id == ctx.company_id, asset.c.id == row["id"])
                     .values(status="registered"))
    ctx.conn.execute(line.update().where(line.c.company_id == ctx.company_id, line.c.asset_id == row["id"],
                                         line.c.frozen.is_(True)).values(frozen=False))
    audit(ctx, "reverse_asset_disposal", asset.name, row["id"], detail={"disposal": gone["id"]})
    sh = Shown(ctx.currency)
    amount = sh.amount(plan["total"], "amount", row["number"])
    return Result(f"Reversed the disposal of asset {row['number']} for {amount} {ctx.currency}; "
                  f"the asset is in use again.",
                  {"asset": row["number"], "status": "registered",
                   "amount": canonical(plan["total"], ctx.currency)}, amounts=sh.amounts)


CONTRACTS = [
    WriteContract("dispose_asset", APP, "write", "Sell an asset for proceeds or scrap it, posting through the date.",
                  Dispose, preview=preview_dispose, commit=commit_dispose,
                  read_set=dispose_read_set,
                  find_by_operation_key=lambda ctx, key: committed_result(ctx, key, contract="dispose_asset"),
                  moves_money=True, policy_class="ask", amounts=("proceeds", "gain_loss", "accumulated")),
    WriteContract("reverse_asset_disposal", APP, "write", "Reverse a disposal and return the asset to use.",
                  ReverseDisposal, preview=preview_reverse_disposal, commit=commit_reverse_disposal,
                  read_set=lambda ctx, inp: reversal_plan(ctx, inp)["reads"],
                  find_by_operation_key=lambda ctx, key: committed_result(
                      ctx, key, contract="reverse_asset_disposal"),
                  moves_money=True, policy_class="ask", amounts=("amount",)),
]
