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
from erpclaw_core.money import MoneyError, canonical, quantize, to_amount
from erpclaw_core.outcomes import committed_result
from erpclaw_core.plugins import call_service

from ..schedule import active_disposal, disposed_refusal, label, lines_of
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
    """The reversed disposals of every asset that held this asset's cost line, its own included: a line removed and
    registered again is the same cost. One reversed after its own date stays in the books until the reversal date, so
    a disposal dated before that would count the cost, the proceeds and the gain twice in between. One reversed on its
    own date stands on no day."""
    earlier = ctx.conn.execute(select(disposal, asset.c.number.label("asset_number")).join(
        asset, disposal.c.asset_id == asset.c.id).where(disposal.c.company_id == ctx.company_id,
        asset.c.company_id == ctx.company_id, asset.c.source_posting_id == row["source_posting_id"],
        asset.c.ledger_line == row["ledger_line"], disposal.c.status == "reversed").order_by(
        disposal.c.reversal_date.desc(), disposal.c.id)).mappings().all()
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
    posted = ", ".join(label(row["number"], r["date"]) for r in rows if r["status"] == "posted")
    first = (f"Reverse its posted depreciation first ({posted}), then remove the asset." if posted
             else "Remove the asset.")
    raise Refusal(f"{row['number']} cannot be disposed of: its cost document {row['source_document']} is reversed, "
                  f"so there is no cost to take off. {first} If the cost was right, record it again, add the asset "
                  "from the new document and dispose of that one.", "fa_source_reversed", field="asset")


def _depreciation_through(ctx, row, rows, when):
    after = [r for r in rows if r["status"] == "posted" and r["date"] > when]
    if after:
        names = ", ".join(label(row["number"], r["date"]) for r in after)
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


def _proceeds(ctx, inp, row):
    given = [inp.proceeds_account is not None or inp.proceeds_amount is not None,
             inp.proceeds_document is not None or inp.proceeds_line is not None]
    if inp.kind == "scrap":
        if any(given):
            raise Refusal("A scrap takes no proceeds.", "invalid_field", field="kind")
        return Decimal(0), None, None, None, None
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
        return amount, account, None, None, None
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
    claim = ctx.conn.execute(select(disposal, asset.c.number.label("asset_number")).join(
        asset, disposal.c.asset_id == asset.c.id).where(disposal.c.company_id == ctx.company_id,
        disposal.c.status == "active", disposal.c.proceeds_posting_id == posting["id"],
        disposal.c.proceeds_line == inp.proceeds_line)).mappings().first()
    if claim is not None:
        raise Refusal(f"That line is already counted for {claim['asset_number']}.", "asset_line_taken",
                      field="proceeds_line")
    return entry["functional_credit"], account, posting, entry, document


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
    proceeds, proceeds_account, proceeds_posting, proceeds_entry, proceeds_document = _proceeds(ctx, inp, row)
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
    entries.append(ledger.Line(row["cost_account_id"], credit=cost, dimensions=tags))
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
    sh.line("Accumulated depreciation", f"{sh.amount(plan['accumulated'], 'accumulated', row['number'])} {ctx.currency}")
    sh.line("Book value", f"{sh.amount(plan['book'])} {ctx.currency}")
    if inp.kind == "sell":
        sh.line("Proceeds", f"{sh.amount(plan['proceeds'], 'proceeds', row['number'])} {ctx.currency}")
        if plan["proceeds_entry"] is not None:
            account = plan["proceeds_account"]
            sh.line("Proceeds credit", f"{plan['proceeds_document']} line {plan['proceeds_entry']['line_no']}, "
                    f"account {account['number']} {account['name']}, {sh.amount(plan['proceeds'])} {ctx.currency}")
        gain = plan["gain"]
        shown_gain = sh.amount(abs(gain), "gain_loss", row["number"])
        sh.line("Gain" if gain >= 0 else "Loss", f"{shown_gain} {ctx.currency}")
    elif plan["gain"] < 0:
        sh.line("Loss", f"{sh.amount(-plan['gain'], 'gain_loss', row['number'])} {ctx.currency}")
    for item in plan["depr"]:
        _book_lines(sh, ctx, item["entries"])
    _book_lines(sh, ctx, plan["entries"])
    budget = _budget_preview(ctx, inp, plan)
    for budget_row in budget["rows"]:
        sh.line("Budget left", budget_row["text"])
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
    gain = sh.amount(plan["gain"], "gain_loss", row["number"])
    accum = sh.amount(plan["accumulated"], "accumulated", row["number"])
    text = (f"Disposed of asset {row['number']} on {inp.disposal_date}: proceeds {proceeds} {ctx.currency}, "
            f"accumulated depreciation {accum} {ctx.currency}, gain or loss {gain} {ctx.currency}.")
    data = {"asset": row["number"], "kind": inp.kind, "date": inp.disposal_date.isoformat(),
            "proceeds": canonical(plan["proceeds"], ctx.currency),
            "accumulated": canonical(plan["accumulated"], ctx.currency),
            "book_value": canonical(plan["book"], ctx.currency),
            "gain_loss": canonical(plan["gain"], ctx.currency), "status": "disposed"}
    if plan["proceeds_entry"] is not None:
        document, line_no = plan["proceeds_document"], plan["proceeds_entry"]["line_no"]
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
    sh.line("Amount", f"{sh.amount(plan['total'], 'amount', row['number'])} {ctx.currency}")
    for depr_line, depr_entries, _is_part in plan["depr_lines"]:
        sh.line("Depreciation", f"{label(row['number'], depr_line['date'])} will reverse too.")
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
