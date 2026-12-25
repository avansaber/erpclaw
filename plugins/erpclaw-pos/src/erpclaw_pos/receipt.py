"""The numbered receipt held by the documents hub."""
import json
from datetime import datetime, timezone
from decimal import Decimal
from zoneinfo import ZoneInfo

from erpclaw_core.common import Refusal
from erpclaw_core.contracts import Contract, Result, Service, ServiceModel
from erpclaw_core.declarations import DocumentDecl
from erpclaw_core.documents import DocumentModel, PricedLine, Table, TableColumn, pdf_url

from . import tables as t
from .contracts.till import query
from .contracts.sale import SaleNumber, sale_detail


class ReceiptNumber(ServiceModel):
    number: str


# The rows of a return saved without its lines that name no cost, warehouse or ledger account.
CUSTOMER_ROWS = ("Credit", "Untaxed", "Tax", "Total credit")


def discount_row(sale, lines):
    """The Discount row of a return, or none when the sale had no discount. Sales shares a discount over the lines
    of the sale, so the sale's stored figure is the credited one only when this return takes back all that was
    sold; the discount of a part is stored nowhere, so a part gets words and no figure. The amounts shown already
    have the discount off, and the row says so to keep a reader from taking it off again."""
    said = next((row["value"] for row in sale["invoice_rows"] if row["label"] == "Discount"), None)
    if said is None:
        return None
    sold = sum(Decimal(line["quantity"]) for line in sale["lines"])
    back = sum(Decimal(line.quantity) for line in lines)
    # The sale's row may end with its percent; the return shows the money alone.
    what = said.partition(" (")[0] if back == sold else "the sale's discount"
    # A return saved without its lines shows none, so the words point at the total.
    return {"label": "Discount", "value": f"{what}, already off the {'lines' if lines else 'total'}"}


def company_time(ctx, stamp):
    """A stored moment on the company's clock, to the minute."""
    zone = ctx.extra.get("time_zone")
    at = stamp.astimezone(ZoneInfo(zone) if zone else timezone.utc)
    return f"{at:%d %b %Y %H:%M}" + ("" if zone else " UTC")


def return_model(ctx, number, returned):
    """What the customer gets: what came back, its tax and total, and how it was paid out."""
    data = json.loads(returned["details"])
    sale = sale_detail(ctx, data["sale"])
    lines = [PricedLine(**line) for line in data.get("lines", [])]
    kept = ("Tax",) if lines else CUSTOMER_ROWS
    if not any(row["label"] == "Untaxed" for row in data["rows"]):
        # Nothing was taxed: the notice on the Tax row is the approver's, not the customer's.
        kept = tuple(label for label in kept if label != "Tax")
    rows = [row for row in data["rows"] if row["label"] in kept]
    discount = discount_row(sale, lines)
    if discount:
        rows.append(discount)
    # A return made the old way kept its undone and new payment numbers; they show as they were.
    rows.extend({"label": "Total" if field == "refund" else field.replace("_", " ").capitalize(), "value": data[field]}
                for field in ("refund", "tender", "rounding", "payout", "payment", "reversed", "new_payment",
                              "refund_number") if field in data)
    return DocumentModel(kind="counter_receipt", template="counter-receipt/1", title="Return", number=number,
                         date=data.get("date", sale["date"]), currency=ctx.currency, file_word="Return",
                         currency_line=True, lines=lines,
                         references=[data.get("till", sale["till"]), data["sale"], sale["invoice"], data["credit_note"],
                                     company_time(ctx, returned["returned_at"])],
                         table=Table(columns=[TableColumn(key="label", title="Return"),
                                              TableColumn(key="value", title="Details")], rows=rows),
                         closing=False).model_dump(mode="json")


def receipt_model(ctx, inp):
    number = inp.number.strip().upper()
    returned = ctx.conn.execute(query(ctx, t.sale_return).where(t.sale_return.c.number == number)).mappings().one_or_none()
    if returned:
        return return_model(ctx, number, returned)
    try:
        sale = sale_detail(ctx, inp.number.strip())
    except Refusal as exc:
        if exc.code != "pos_sale_unknown":
            raise
        raise Refusal(f"I can't find document '{inp.number.strip()}'.", "document_unknown") from None
    lines = [PricedLine(**{field: line[field] for field in ("item", "quantity", "unit", "rate", "amount")})
             for line in sale["lines"]]
    rows = [{"description": row["label"], "value": row["value"]} for row in sale["invoice_rows"]
            if row["label"] in ("Discount", "Tax", "Total")]
    rows.extend({"description": tender["kind"].capitalize(), "value": tender["amount"]} for tender in sale["tenders"])
    for field in ("cash_due", "rounding", "cash_tendered", "change"):
        rows.append({"description": field.replace("_", " ").capitalize(), "value": sale[field]})
    return DocumentModel(kind="counter_receipt", template="counter-receipt/1", title="Counter receipt",
                         number=sale["number"], date=sale["date"], currency=ctx.currency, file_word="Receipt",
                         references=[sale["till"], company_time(ctx, datetime.fromisoformat(sale["time"])),
                                     sale["invoice"]], currency_line=True, lines=lines,
                         table=Table(columns=[TableColumn(key="description", title="Amount"),
                                              TableColumn(key="value", title="Details")], rows=rows),
                         closing=False).model_dump(mode="json")


def get_receipt(ctx, inp):
    try:
        model = receipt_model(ctx, ReceiptNumber(number=inp.sale))
    except Refusal as exc:
        if exc.code != "document_unknown":
            raise
        raise Refusal(f"There is no counter sale {inp.sale}.", "pos_sale_unknown") from None
    link = pdf_url(model["number"])
    return Result(f"{model['title']} {model['number']} · {link}", {"number": model["number"], "pdf_url": link})


SERVICE = Service("receipt_model", "read", ReceiptNumber, DocumentModel, receipt_model)
DOCUMENT = DocumentDecl(kind="counter_receipt", series="PS", model=SERVICE.name)
RECEIPT = Contract("get_counter_receipt", "pos", "read", "Get the PDF link for a counter receipt.", SaleNumber,
                   run=get_receipt)
