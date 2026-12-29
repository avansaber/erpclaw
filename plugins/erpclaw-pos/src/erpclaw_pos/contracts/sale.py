"""One counter receipt for the invoice, stock issue and tendered money."""
from dataclasses import dataclass, field
from datetime import date
import json
from decimal import Decimal, ROUND_HALF_UP

from typing import Annotated, Literal

from pydantic import Field, TypeAdapter, ValidationError, model_validator
from sqlalchemy import select

from erpclaw_core import ledger
from erpclaw_core.common import Refusal, audit, new_id, now
from erpclaw_core.contracts import ApprovalNeeds, Contract, Input, Preview, Result, Shown, WriteContract, state_token
from erpclaw_core.masters import find_customer, find_item
from erpclaw_core.money import fmt_rate, quantize
from erpclaw_core.numbering import next_number
from erpclaw_core.outcomes import committed_result
from erpclaw_core.plugins import call_service
from erpclaw_core.previews import answer_tax_words, plain_rows, require_bank_or_clearing, show_card_rows, show_tax_words
from erpclaw_core.units import books_units, line_in_stock_units, with_unit_words

from .. import tables as t
from .session import account, by_number, difference_legs, show_legs
from .till import check_account, find_till, money, nonnegative, open_session, query, refuse_blank_tax


def not_named(value: object) -> bool:
    """A field the line did not set: no text, or an empty one. A line leaves such a field out of its dump, so a call
    that names no unit stores the same input as before."""
    return not value


# The words of the unit field of a line, and of the count and the price beside it. They never ask the model to work a
# count or a price out: the engine does that from the unit.
UNIT_FIELD = ("The unit that the quantity and the price are in, as the owner said it, e.g. case. "
              "Leave it out only when the owner named no unit.")
QUANTITY_FIELD = "How many, exactly as the owner said, in the unit of the line."
RATE_FIELD = ("Only when the owner said a price: that price for one of the line's unit, as decimal text, e.g. 120.00. "
              "Else leave it out; the customer's price list or the item's own price is used.")


class Line(Input):
    item: str | None = None
    scanned_code: str | None = None
    quantity: str = Field(description=QUANTITY_FIELD)
    unit: str | None = Field(default=None, max_length=20, exclude_if=not_named, description=UNIT_FIELD)
    rate: str | None = Field(default=None, description=RATE_FIELD)
    taxes: list[str] | None = Field(default=None, max_length=5)

    @model_validator(mode="after")
    def item_or_scan(self):
        if bool(self.item) == bool(self.scanned_code):
            raise ValueError("Name one item or scan one code.")
        return self


#: A gift voucher is not a discount: a discount lowers what the sale earns, a voucher is a way to pay.
VOUCHER_WORDS = ("A gift voucher is not a discount: do not enter it here. The till takes no voucher as a way to pay "
                 "yet. Say so, and ask how the sale is paid.")


class Sale(Input):
    till: str
    customer: str | None = None
    lines: list[Line] = Field(min_length=1, max_length=20)
    discount_percent: str | None = Field(default=None, description="A discount in percent. " + VOUCHER_WORDS)
    discount_amount: str | None = Field(default=None, description="A discount as an amount. " + VOUCHER_WORDS)
    card_amount: str = "0"
    cash_tendered: str = "0"


# The bounds the invoice tool and the books hold a line's quantity and rate to.
PLACES = TypeAdapter(Annotated[Decimal, Field(gt=0, max_digits=18, decimal_places=4)])
PLAIN = TypeAdapter(Annotated[Decimal, Field(max_digits=18, decimal_places=4)])


def line_figure(number, name, said):
    try:
        return format(PLACES.validate_python(said), "f")
    except ValidationError:
        raise Refusal(f"Line {number}: the {name} must be a number above zero with at most 4 decimal places.",
                      f"bad_{name}", field=f"lines.{number - 1}.{name}") from None


def discount_figure(name, said):
    """A discount as plain decimal text; Sales decides whether it fits the sale."""
    if said is None:
        return None
    try:
        return format(PLAIN.validate_python(said), "f")
    except ValidationError:
        raise Refusal(f"The {name.replace('_', ' ')} must be a plain number, such as 10.",
                      "bad_discount", field=name) from None


def shown_price(ctx, customer_id, item):
    """The price the invoice will take for a line with no rate said: the customer's price list rate, else the
    item's own. The sales app answers it, the one place that knows the lists, as it does for the invoice."""
    rows = call_service(ctx, "pos", "sales.list_prices", {"customer_id": customer_id, "item_ids": [item["id"]]})
    return rows["rows"][0]["rate"]


def resolve_line(ctx, number, line, till, customer_id):
    quantity = line_figure(number, "quantity", line.quantity)
    rate = None if line.rate is None else line_figure(number, "rate", line.rate)
    if line.scanned_code:
        code = line.scanned_code
        try:
            resolved = call_service(ctx, "pos", "stock.resolve_barcode", {"text": code})
        except Refusal as exc:
            if exc.code != "scan_unknown":
                raise
            raise Refusal(f"There is no item or bin {code}.", "pos_unknown_barcode") from None
        if resolved["bin"]:
            raise Refusal(f"{code} is a bin, not an item.", "pos_barcode_is_bin")
        item = resolved["item"]
        if resolved["unit"] and resolved["unit"] != item["unit"]:
            raise Refusal(f"Enter the quantity of {item['name']} in {item['unit']}.", "pos_scan_unit")
    else:
        item = find_item(ctx, line.item)
    # Nothing said: the tax of the item, else the till's own. An empty list is the person's "no tax". The tax app
    # chooses, so the till names none of its own on the line.
    fields = {"item_id": item["id"], "quantity": quantity, "rate": rate, "taxes": line.taxes or None,
              "no_tax": line.taxes == []}
    if item["kind"] == "stock":
        fields["warehouse_id"] = till["warehouse_id"]
    # A line said in a unit is put into the item's stock unit once, here: its count and its price for one stock unit.
    # Everything after reads these (stock, tax, posting, the stored sale); what was said is kept for the card only.
    said = line_in_stock_units(ctx, item, Decimal(quantity), line.unit, None if rate is None else Decimal(rate),
                               ctx.currency, path=f"lines.{number - 1}")
    if said is not None:
        quantity = format(said.quantity, "f")
        fields["quantity"] = quantity
        if rate is not None:
            rate = fmt_rate(said.rate, ctx.currency).replace(",", "")  # as a card writes a price: 2 to 4 places
            fields["rate"] = rate
    price = rate if rate is not None else shown_price(ctx, customer_id, item)
    amount = quantize(Decimal(quantity) * Decimal(price), ctx.currency)
    if not amount:
        raise Refusal(f"Line {number}: {quantity} at {price} comes to nothing; raise the quantity or the rate.",
                      "bad_rate", field=f"lines.{number - 1}.rate")
    asked = {"item_id": item["id"], "quantity": quantity, "rate": rate}
    if said is not None:
        asked.update(unit=said.unit, said_quantity=format(said.said_quantity, "f"),
                     said_rate=None if said.said_rate is None else format(said.said_rate, "f"))
    return fields, {"item_id": item["id"], "item": item["name"], "unit": item["unit"], "quantity": quantity,
                    "rate": price, "taxes": line.taxes or [], "amount": money(ctx, amount)}, {
        "said": said, "item": item, "amount": amount, "asked": asked}


@dataclass
class SalePlan:
    till: dict
    session: dict
    invoice_input: dict
    invoice: dict
    lines: list
    figures: dict
    payments: list
    rounding_legs: list
    reads: list
    extras: list = field(default_factory=list)  # for each line: what it said, its item, its amount, its doubt input


def plan(ctx, inp, lock=False):
    till = find_till(ctx, inp.till, lock=lock)
    session = open_session(ctx, till, lock=lock)
    if not session:
        raise Refusal(f"Till {till['name']} has no open session; open one first.", "pos_no_session")
    customer_id = find_customer(ctx, inp.customer)["id"] if inp.customer else till["customer_id"]
    fields, lines, extras = zip(*(resolve_line(ctx, number, line, till, customer_id)
                                  for number, line in enumerate(inp.lines, 1)))
    invoice_input = {"customer_id": customer_id, "lines": list(fields), "posting_date": ctx.today.isoformat(),
                     "place": "till", "place_taxes": json.loads(till["default_taxes"]),
                     "discount_amount": discount_figure("discount_amount", inp.discount_amount),
                     "discount_percent": discount_figure("discount_percent", inp.discount_percent)}
    invoice = call_service(ctx, "pos", "sales.preview_make_invoice", invoice_input)
    for line, names in zip(lines, invoice["line_taxes"], strict=True):
        line["taxes"] = names  # the taxes the line took: the person's, the item's or the till's
    total = Decimal(invoice["total"])
    card = nonnegative(ctx, inp.card_amount, "card_amount")
    if card > total:
        raise Refusal("The card amount exceeds the sale total.", "pos_card_over_total")
    if card and not till["card_account"]:
        raise Refusal("This till needs a card account to take a card payment.", "pos_no_card_account")
    cash = total - card
    due = cash
    if till["cash_step"]:
        step = Decimal(till["cash_step"])
        due = (cash / step).quantize(Decimal(1), rounding=ROUND_HALF_UP) * step
    tendered = nonnegative(ctx, inp.cash_tendered, "cash_tendered")
    if tendered < due:
        raise Refusal(f"The cash given, {money(ctx, tendered)}, is less than the {money(ctx, due)} due.",
                      "pos_short_tender")
    rounding = due - cash
    figures = {name: money(ctx, value) for name, value in (
        ("total", total), ("card_amount", card), ("cash_part", cash), ("cash_due", due),
        ("rounding", rounding), ("cash_tendered", tendered), ("change", tendered - due))}
    reads = [("pos_till", till["id"]), ("pos_session", session["id"]), *map(tuple, invoice["read_set"])]
    payments = []
    for kind, value in (("card", card), ("cash", cash)):
        if not value:
            continue
        acc = account(ctx, till[kind + "_account"])
        require_bank_or_clearing(acc)
        args = {"customer_id": customer_id, "account_id": acc["id"], "date": ctx.today.isoformat(),
                "method": kind, "amount": {"value": money(ctx, value), "currency": ctx.currency}}
        preview = call_service(ctx, "pos", "sales.preview_customer_payment", {**args, "mode": "on_account"})
        payments.append((kind, acc["number"], args, preview["lines"]))
        reads.extend(map(tuple, preview["read_set"]))
    rounding_account = "rounding_gain_account" if rounding > 0 else "rounding_loss_account"
    other = till[rounding_account]
    legs = difference_legs(ctx, till["cash_account"], other, rounding)
    if legs:
        check_account(rounding_account, account(ctx, other))
        ledger.check_post(ctx, ctx.today, "pos_rounding", None, legs)
        reads.extend(("account", line.account_id) for line in legs)
    return SalePlan(till, session, invoice_input, invoice, list(lines), figures, payments, legs, reads, list(extras))


def preview_sale(ctx, inp):
    for index, line in enumerate(inp.lines):
        refuse_blank_tax(line.taxes, f"lines.{index}.taxes")
    p = plan(ctx, inp)
    shown = Shown(ctx.currency)
    shown.title("Record a counter sale")
    shown.line("Till", p.till["name"])
    shown.line("Session", p.session["number"])
    units = books_units(ctx, [e["item"] for e in p.extras], [e["said"] for e in p.extras])
    for line, extra in zip(p.lines, p.extras, strict=True):
        value = (f"{line['item']} · {shown.quantity(line['quantity'])} {line['unit']} "
                 f"at {shown.unit_price(line['rate'])} = {shown.amount(line['amount'])} {ctx.currency}")
        if extra["said"] is not None and extra["said"].unit != line["unit"]:
            # a line said in a unit ends with the count and the price as said; the stock unit says nothing more
            value = with_unit_words(ctx, shown, value, extra["item"], line["quantity"], units, extra["said"],
                                    Decimal(line["rate"]), None, extra["amount"])
        shown.line("Item", value)
    doubts = unit_doubts(ctx, p)
    show_doubts(shown, doubts)
    show_card_rows(shown, p.invoice["card_rows"])
    show_tax_words(shown, p.invoice["ask"], p.invoice["tell"])
    for key in ("card_amount", "cash_due", "rounding", "cash_tendered", "change"):
        shown.line(key.replace("_", " ").capitalize(), f"{shown.amount(p.figures[key])} {ctx.currency}")
    for legs in [p.invoice["lines"], *(legs for _, _, _, legs in p.payments)]:
        for leg in legs:
            side = "debit" if Decimal(leg["debit"]) else "credit"
            shown.book(f"{side.capitalize()} {leg['account_number']} {leg['account_name']} "
                       f"{shown.amount(leg[side])} {ctx.currency}")
    show_legs(ctx, shown, p.rounding_legs)
    return Preview(shown.card(), state_token(p.session["id"], p.lines, p.invoice_input, p.figures,
                                             p.invoice["ask"], p.invoice["tell"]),
                   needs=ApprovalNeeds(amount=Decimal(p.figures["total"])),
                   policy_class="ask" if p.invoice["ask"] or doubts else None)


def unit_doubts(ctx, p):
    """The warnings of the lines that name no unit and look like cases, asked of the sales app, which holds the sales
    they are read from; None when there are none. What it reads is no part of the card's read set: another sale after
    the card never makes it stale."""
    got = call_service(ctx, "pos", "sales.unit_doubts", {"customer_id": p.invoice_input["customer_id"],
                                                         "lines": [e["asked"] for e in p.extras],
                                                         "currency": ctx.currency})
    return got if got["ask"] else None


def show_doubts(shown, got):
    """The row that names the lines in doubt, then one warning for each sentence, each with its figures."""
    if got is None:
        return
    shown.line("Units", got["row"])
    for sentence in got["sentences"]:
        for figure in sentence["figures"]:
            (shown.unit_price if figure["kind"] == "unit_price" else shown.quantity)(figure["value"])
        shown.warning(sentence["text"])


def save_sale(ctx, inp, key):
    p = plan(ctx, inp, lock=True)
    sale_id = new_id()
    number = next_number(ctx, "PS", ctx.today)
    invoice = call_service(ctx, "pos", "sales.make_invoice", p.invoice_input)
    if Decimal(invoice["total"]) != Decimal(p.invoice["total"]) or not same_legs(invoice["lines"], p.invoice["lines"]):
        raise Refusal("The invoice changed. Review a fresh sale card.", "pos_sale_changed")
    ctx.conn.execute(t.sale.insert().values(company_id=ctx.company_id, id=sale_id, session_id=p.session["id"],
                                            customer_id=p.invoice_input["customer_id"], operation_key=key, number=number,
                                            invoice=invoice["number"], invoice_id=invoice["invoice_id"],
                                            date=ctx.today, sold_at=now(), lines=json.dumps(p.lines), figures=json.dumps(p.figures),
                                            invoice_rows=json.dumps(plain_rows(invoice["card_rows"]))))
    for position, (kind, account_number, args, legs) in enumerate(p.payments, 1):
        payment = call_service(ctx, "pos", "sales.make_customer_payment",
                               {**args, "mode": "invoice", "invoice": invoice["number"]})
        if not same_legs(payment["lines"], legs):
            raise Refusal("The payment changed. Review a fresh sale card.", "pos_sale_changed")
        ctx.conn.execute(t.tender.insert().values(company_id=ctx.company_id, id=new_id(), sale_id=sale_id,
                                                  position=position, account_id=args["account_id"], account=account_number,
                                                  kind=kind, amount=args["amount"]["value"], payment_id=payment["payment_id"],
                                                  payment=payment["number"], standing_payment=payment["number"]))
    if p.rounding_legs:
        ledger.post(ctx, ctx.today, "pos_rounding", sale_id, p.rounding_legs, operation_key=key)
    audit(ctx, "record_counter_sale", "pos_sale", sale_id, detail={"number": number, "invoice": invoice["number"]})
    shown = Shown(ctx.currency)
    total = shown.amount(p.figures["total"], "total", number)
    change = shown.amount(p.figures["change"], "change", number)
    text = f"Recorded {number} for {total} {ctx.currency}. Change {change} {ctx.currency}."
    data = sale_detail(ctx, number)
    words, figures = answer_tax_words(shown, invoice["tell"], number)
    if words:  # what the books chose for a line, in the answer
        text += f" {words}"
        data["tax_notes"] = [word["text"] for word in invoice["tell"]]
    return Result(text, data, figures, amounts=shown.amounts)


class SaleNumber(Input):
    sale: str


def same_legs(written, previewed):
    """Compare the accounts, parties and exact books-currency amounts in posting order."""
    def entries(lines):
        return [(leg["account_number"], leg["party"], Decimal(leg["debit"]), Decimal(leg["credit"])) for leg in lines]

    return entries(written) == entries(previewed)


class Sales(Input):
    session: str | None = None
    day: date | None = None


def sale_data(ctx, row):
    tenders = ctx.conn.execute(query(ctx, t.tender).where(t.tender.c.sale_id == row["id"])
                               .order_by(t.tender.c.position)).mappings()
    returns = [json.loads(details) for details in ctx.conn.scalars(
        select(t.sale_return.c.details).where(t.sale_return.c.company_id == ctx.company_id,
                                              t.sale_return.c.sale_id == row["id"])
        .order_by(t.sale_return.c.returned_at, t.sale_return.c.number))]
    return {"returns": [{key: r[key] for key in ("receipt", "tender", "refund", "payout")} for r in returns],
            "number": row["number"], "time": row["sold_at"].isoformat(), "date": row["date"].isoformat(),
            "invoice": row["invoice"], "invoice_id": row["invoice_id"], "lines": json.loads(row["lines"]),
            "invoice_rows": json.loads(row["invoice_rows"]), **json.loads(row["figures"]),
            "tenders": [{key: r[key] for key in ("kind", "account", "amount", "payment", "payment_id",
                                                 "standing_payment")} for r in tenders]}


def sale_detail(ctx, number):
    row = ctx.conn.execute(query(ctx, t.sale).where(t.sale.c.number == number.upper())).mappings().one_or_none()
    if not row:
        raise Refusal(f"There is no counter sale {number}.", "pos_sale_unknown")
    session = ctx.conn.execute(query(ctx, t.session).where(t.session.c.id == row["session_id"])).mappings().one()
    till = ctx.conn.scalar(select(t.till.c.name).where(t.till.c.company_id == ctx.company_id,
                                                       t.till.c.id == session["till_id"]))
    return {**sale_data(ctx, row), "till": till, "session": session["number"]}


def returned_words(ctx, shown, data):
    return ", ".join(f"returned {shown.amount(r['refund'], 'refund', data['number'])} {ctx.currency} "
                     f"by {r['tender']} on {r['receipt']}" for r in data["returns"])


def get_sale(ctx, inp):
    data = sale_detail(ctx, inp.sale)
    shown = Shown(ctx.currency)
    words = f"Counter sale {inp.sale}."
    if data["returns"]:
        total = shown.amount(data["total"], "total", data["number"])
        words = f"Counter sale {data['number']}: {total} {ctx.currency}; {returned_words(ctx, shown, data)}."
    return Result(words, data, amounts=shown.amounts)


def list_sales(ctx, inp):
    statement = query(ctx, t.sale)
    if inp.session:
        statement = statement.where(t.sale.c.session_id == by_number(ctx, inp.session)["id"])
    if inp.day or not inp.session:
        statement = statement.where(t.sale.c.date == (inp.day or ctx.today))
    rows, words = [], []
    shown = Shown(ctx.currency)
    for row in ctx.conn.execute(statement.order_by(t.sale.c.sold_at.desc(), t.sale.c.number.desc()).limit(50)).mappings():
        data = sale_data(ctx, row)
        rows.append({key: data[key] for key in ("number", "time", "total", "tenders", "invoice", "returns")})
        number = data["number"]
        total = shown.amount(data["total"], "total", number)
        tenders = ", ".join(f"{r['kind']} {shown.amount(r['amount'], 'tender', number)}" for r in data["tenders"])
        back = f" · {returned_words(ctx, shown, data)}" if data["returns"] else ""
        words.append(f"{number} · {data['time']} · {total} {ctx.currency} · {tenders} · {data['invoice']}{back}")
    return Result("\n".join(words) or "No counter sales.", {"sales": rows}, amounts=shown.amounts)


CONTRACTS = [
    WriteContract("record_counter_sale", "pos", "write", "Sell items at an open till and take payment. " + VOUCHER_WORDS, Sale,
                  preview=preview_sale, commit=save_sale, read_set=lambda ctx, inp: plan(ctx, inp).reads,
                  find_by_operation_key=lambda ctx, key: committed_result(ctx, key, contract="record_counter_sale"),
                  moves_money=True, policy_class="routine", amounts=("total", "change", "tax_note")),
    Contract("list_counter_sales", "pos", "read", "List the newest sales for a session or day.", Sales, run=list_sales,
             amounts=("total", "tender", "refund")),
    Contract("get_counter_sale", "pos", "read", "Read a counter sale and its tenders.", SaleNumber,
             run=get_sale, amounts=("total", "refund")),
]


class ReturnItem(Input):
    item: str
    quantity: Decimal = Field(gt=0, max_digits=18, decimal_places=4)
    line: int | None = Field(default=None, ge=1, le=99)
    lot: str | None = Field(default=None, max_length=140)
    serial: str | None = Field(default=None, max_length=140)


class ReturnSale(SaleNumber):
    tender: Literal["cash", "card"]
    session: str | None = None
    items: list[ReturnItem] | None = Field(default=None, max_length=20)
    everything: bool = False

    @model_validator(mode="after")
    def items_or_everything(self):
        if bool(self.items) == self.everything:
            raise ValueError("Name the items coming back or return everything.")
        return self


@dataclass
class ReturnPlan:
    sale: dict
    sale_session: dict
    session: dict
    till: dict
    tender: dict
    credit_input: dict
    preview: dict
    payout: Decimal
    prior: list
    legs: list
    reads: list


def day_words(day):
    return f"{day.day} {day:%b}"


def paying_session(ctx, inp, sale_session, *, lock=False):
    """The session whose drawer and card count carry a return: the one named, else the open session of the sale's
    till, else the one session that is open. Money never goes back into a closed session."""
    if inp.session:
        named = by_number(ctx, inp.session, lock=lock)
        if named["closed_at"]:
            raise Refusal(f"Session {named['number']} is closed. Name a session that is open, or leave it out.",
                          "pos_session_closed", field="session")
        return named
    statement = select(t.session).where(t.session.c.company_id == ctx.company_id,
                                        t.session.c.till_id == sale_session["till_id"],
                                        t.session.c.closed_at.is_(None))
    own = ctx.conn.execute(ledger.for_update(ctx, statement) if lock else statement).mappings().one_or_none()
    if own:
        return own
    statement = select(t.session).where(t.session.c.company_id == ctx.company_id,
                                        t.session.c.closed_at.is_(None)).order_by(t.session.c.number)
    opened = ctx.conn.execute(ledger.for_update(ctx, statement) if lock else statement).mappings().all()
    if not opened:
        raise Refusal("Open a till session first.", "pos_no_session")
    if len(opened) > 1:
        numbers = [row["number"] for row in opened]
        raise Refusal(f"More than one till session is open: {', '.join(numbers)}. Which one pays out the return?",
                      "pos_return_session_ambiguous", options=numbers, field="session",
                      choices=[{"label": number, "ref": {"session": number}} for number in numbers])
    return opened[0]


def return_plan(ctx, inp, *, key=None, lock=False):
    sale = ctx.conn.execute(query(ctx, t.sale).where(t.sale.c.number == inp.sale.upper())).mappings().one_or_none()
    if sale is None:
        raise Refusal(f"There is no counter sale {inp.sale}.", "pos_sale_unknown")
    sale_session = ctx.conn.execute(query(ctx, t.session).where(t.session.c.id == sale["session_id"])).mappings().one()
    tender = ctx.conn.execute(query(ctx, t.tender).where(t.tender.c.sale_id == sale["id"],
                                                        t.tender.c.kind == inp.tender)).mappings().one_or_none()
    prior = ctx.conn.execute(query(ctx, t.sale_return).where(t.sale_return.c.sale_id == sale["id"])).mappings().all()
    if not tender or not tender["standing_payment"]:
        raise Refusal(f"There is no {inp.tender} payment left to refund on this sale.", "pos_refund_over_tender")
    # The session is found now, and refused after the credit is checked: its words come last, so that a return that
    # the tender cannot bear never names a step that refuses.
    paying, unfit = None, None
    try:
        paying = paying_session(ctx, inp, sale_session, lock=lock)
    except Refusal as exc:
        unfit = exc
    till_id = (paying or sale_session)["till_id"]
    till = ctx.conn.execute(query(ctx, t.till).where(t.till.c.id == till_id)).mappings().one()
    # Cash leaves the drawer that is open now; card money goes back on the card account of the sale.
    refund_account = till["cash_account"] if inp.tender == "cash" else tender["account_id"]
    items = [{**li.model_dump(exclude={"item"}, exclude_none=True), "item_id": find_item(ctx, li.item)["id"]}
             for li in inp.items or []]
    if key is None:
        key = "preview-" + state_token(sale["id"], tender["standing_payment"], items, len(prior))[:48]
    args = dict(invoice=sale["invoice"], items=items or None, everything=inp.everything, date=ctx.today.isoformat(),
                operation_key=key, refund=dict(payment=tender["standing_payment"], account_id=refund_account,
                                               method=inp.tender, reference=sale["number"]))
    try:
        credit = call_service(ctx, "pos", "sales.preview_make_credit_note", args)
    except Refusal as exc:
        if exc.code != "refund_exceeds_payment":
            raise
        paid, left = money(ctx, Decimal(tender["amount"])), money(ctx, Decimal(exc.data["available"]))
        spent = "" if paid == left else f", with {left} left to refund"
        raise Refusal(f"The {inp.tender} paid {paid} on this sale{spent}; the return comes to {exc.data['amount']}.",
                      "pos_refund_over_tender") from None
    if unfit:
        raise unfit
    exact = Decimal(credit["total"])
    payout = exact
    if inp.tender == "cash" and till["cash_step"]:
        step = Decimal(till["cash_step"])
        payout = (exact / step).quantize(Decimal(1), rounding=ROUND_HALF_UP) * step
    difference = exact - payout
    role = "rounding_gain_account" if difference > 0 else "rounding_loss_account"
    legs = difference_legs(ctx, till["cash_account"], till[role], difference)
    if legs:
        check_account(role, account(ctx, till[role]))
        ledger.check_post(ctx, ctx.today, "pos_rounding", None, legs)
    reads = [("pos_sale", sale["id"]), ("pos_session", paying["id"]),
             ("pos_till", till["id"]), ("pos_sale_tender", tender["id"]),
             *(("pos_sale_return", row["id"]) for row in prior),
             *(("account", leg.account_id) for leg in legs), *map(tuple, credit["read_set"])]
    return ReturnPlan(sale, sale_session, paying, till, tender, args, credit, payout, prior, legs, reads)


def preview_return(ctx, inp):
    plan = return_plan(ctx, inp)
    sh = Shown(ctx.currency)
    sh.title("Return a counter sale")
    sh.line("Sale", plan.sale["number"])
    sh.line("Session", f"Sale of {day_words(plan.sale['date'])}, session {plan.sale_session['number']}. "
                       f"Money leaves session {plan.session['number']}.")
    show_card_rows(sh, [row for row in plan.preview["card_rows"] if "no payment or refund is recorded" not in row["value"]])
    exact = Decimal(plan.preview["total"])
    sh.line("Tender", inp.tender)
    sh.line("Rounding", f"{sh.amount(plan.payout - exact)} {ctx.currency}")
    sh.line("Pay out", f"{sh.amount(plan.payout)} {ctx.currency}")
    for leg in plan.preview["lines"]:
        side = "debit" if Decimal(leg["debit"]) else "credit"
        sh.book(f"{side.capitalize()} {leg['account_number']} {leg['account_name']} {sh.amount(leg[side])} {ctx.currency}")
    show_legs(ctx, sh, plan.legs)
    return Preview(sh.card(), state_token(plan.credit_input, plan.preview, plan.payout, plan.session["id"]),
                   needs=ApprovalNeeds(amount=exact))


def save_return(ctx, inp, key):
    p = return_plan(ctx, inp, key=key, lock=True)
    credit = call_service(ctx, "pos", "sales.make_credit_note", p.credit_input)
    if credit["total"] != p.preview["total"] or not same_legs(credit["lines"], p.preview["lines"]):
        raise Refusal("The refund changed. Review a fresh return card.", "conflict")
    identifier = new_id()
    receipt = f"{p.sale['number']}-R{len(p.prior) + 1}"
    account_number = p.tender["account"] if inp.tender == "card" else account(ctx, p.till["cash_account"])["number"]
    data = dict(sale=p.sale["number"], receipt=receipt, credit_note=credit["number"], refund=credit["total"],
                payout=money(ctx, p.payout), rounding=money(ctx, p.payout - Decimal(credit["total"])),
                tender=inp.tender, payment=p.tender["standing_payment"], account=account_number,
                session=p.session["number"], till=p.till["name"], date=ctx.today.isoformat(),
                rows=plain_rows([row for row in credit["card_rows"] if "no payment or refund is recorded" not in row["value"]]),
                lines=credit["returned"])
    data.update({k: credit[k] for k in ("refund_number",) if k in credit})
    ctx.conn.execute(t.sale_return.insert().values(company_id=ctx.company_id, id=identifier, sale_id=p.sale["id"],
                                                   tender_id=p.tender["id"], number=receipt, operation_key=key,
                                                   returned_at=now(), details=json.dumps(data),
                                                   session_id=p.session["id"]))
    if p.legs:
        ledger.post(ctx, ctx.today, "pos_rounding", identifier, p.legs, operation_key=key)
    audit(ctx, "return_counter_sale", "pos_sale_return", identifier, detail={"credit_note": credit["number"]})
    sh = Shown(ctx.currency)
    exact = sh.amount(credit["total"], "refund", receipt)
    amount = sh.amount(p.payout, "payout", receipt)
    return Result(f"Credited {exact} {ctx.currency} on {p.sale['number']}. Paid out {amount} {ctx.currency} by {inp.tender}.",
                  data, amounts=sh.amounts)


RETURN = WriteContract("return_counter_sale", "pos", "write", "Return goods and refund the named tender.", ReturnSale,
                       preview=preview_return, commit=save_return, read_set=lambda ctx, inp: return_plan(ctx, inp).reads,
                       find_by_operation_key=lambda ctx, key: committed_result(ctx, key, contract="return_counter_sale"),
                       moves_money=True, policy_class="money_out", amounts=("refund", "payout"))
