"""No-money scenario for email_invoice: queue the message, post nothing."""
from sqlalchemy import select


def email_invoice(request, engine):
    from erpclaw_sales import tables as t

    with engine.connect() as conn:
        number = conn.execute(select(t.invoice.c.number).where(
            t.invoice.c.status.in_(("submitted", "partly_paid", "paid"))).order_by(
            t.invoice.c.number).limit(1)).scalar_one()
    return ({"invoice": number}, f"Email invoice {number}.")


NO_MONEY_SCENARIOS = {"email_invoice": email_invoice}

NO_MONEY_UPDATES = {
    "create_sales_order": {"sales_order": None, "sales_order_line": None},
    "create_estimate": {"sales_estimate": None, "sales_estimate_line": None},
    "change_estimate": {"sales_estimate": None, "sales_estimate_line": None},
}


def _run(engine, name: str, args: dict):
    """One approved card through the real path; the tests fail otherwise."""
    from erpclaw_core import approvals
    from erpclaw_core.plugins import REGISTRY

    card = approvals.propose(engine, REGISTRY.contracts[name], args)
    assert card.status == "card", (name, card.status, card.text)
    out = approvals.approve(engine, card.approval_id, card.digest)
    assert out.status == "committed", (name, out.status, out.text)
    return out


def _submitted_invoice(engine, customer: str = "Hooli", qty: str = "10"):
    """A submitted home-currency invoice for Copper Wire at 28.00 each; returns its number."""
    from decimal import Decimal

    from erpclaw_core import models as m
    from erpclaw_core.common import company_ctx
    from erpclaw_sales import service as s
    from erpclaw_sales import tables as t

    with engine.begin() as conn:
        ctx = company_ctx(conn)
        cust = dict(conn.execute(select(m.party).where(
            m.party.c.name == customer)).mappings().one())
        item = dict(conn.execute(select(m.item).where(
            m.item.c.name == "Copper Wire")).mappings().one())
        row = s.create_invoice(ctx, cust, [(item, Decimal(qty))], ctx.today)
        number = conn.execute(select(t.invoice.c.number).where(
            t.invoice.c.id == row["id"])).scalar_one()
    return number


def create_invoice(request, engine):
    return ({"customer": "Hooli", "items": [{"item": "Copper Wire", "quantity": "2"}]},
            "Invoice Hooli for 2 Copper Wire.")


def submit_invoice(request, engine):
    out = _run(engine, "create_invoice",
               {"customer": "Hooli", "items": [{"item": "Copper Wire", "quantity": "2"}],
                "submit": False})
    return ({"invoice": out.data["number"]}, f"Submit draft invoice {out.data['number']}.")


def record_payment(request, engine):
    number = _submitted_invoice(engine)
    return ({"invoice": number, "amount": "280.00"},
            f"Record 280.00 received against invoice {number}.")


def reverse_payment(request, engine):
    number = _submitted_invoice(engine)
    out = _run(engine, "record_payment", {"invoice": number, "amount": "280.00"})
    return ({"payment": out.data["number"]}, f"Reverse customer payment {out.data['number']}.")


def cancel_invoice(request, engine):
    number = _submitted_invoice(engine)
    return ({"invoice": number}, f"Cancel invoice {number}.")


def refund_customer(request, engine):
    number = _submitted_invoice(engine)
    _run(engine, "record_payment", {"invoice": number, "amount": "300.00"})
    return ({"customer": "Hooli", "amount": "20.00"},
            "Refund 20.00 to Hooli from their overpayment.")


def write_off_invoice(request, engine):
    number = _submitted_invoice(engine)
    return ({"invoice": number}, f"Write off invoice {number}.")


def apply_invoice_discount(request, engine):
    number = _submitted_invoice(engine)
    return ({"invoice": number, "percent": 10},
            f"Grant invoice {number} a 10 percent discount.")


def create_credit_note(request, engine):
    number = _submitted_invoice(engine)
    return ({"invoice": number, "everything": True},
            f"Credit everything on invoice {number}.")


def reverse_credit_note(request, engine):
    number = _submitted_invoice(engine)
    out = _run(engine, "create_credit_note", {"invoice": number, "everything": True})
    return ({"credit_note": out.data["number"]}, f"Undo credit note {out.data['number']}.")


def reverse_discount(request, engine):
    number = _submitted_invoice(engine)
    _run(engine, "apply_invoice_discount", {"invoice": number, "amount": "28.00"})
    return ({"invoice": number}, f"Undo the discount on invoice {number}.")


def reverse_write_off(request, engine):
    number = _submitted_invoice(engine)
    _run(engine, "write_off_invoice", {"invoice": number})
    return ({"invoice": number}, f"Undo the write-off of invoice {number}.")


def reverse_refund(request, engine):
    number = _submitted_invoice(engine)
    _run(engine, "record_payment", {"invoice": number, "amount": "300.00"})
    out = _run(engine, "refund_customer", {"customer": "Hooli", "amount": "20.00"})
    return ({"refund": out.data["number"]}, f"Undo refund {out.data['number']}.")


def create_sales_order(request, engine):
    return ({"customer": "Hooli", "items": [{"item": "Copper Wire", "quantity": "5"}],
             "delivery_date": "2026-11-30"},
            "Take a sales order from Hooli for 5 Copper Wire, for delivery by 30 November 2026.")


def deliver_order(request, engine):
    from datetime import date

    from erpclaw_core import models as m
    from erpclaw_core.common import company_ctx, new_id
    from erpclaw_stock import service as stock
    from erpclaw_stock.service import Trusted

    with engine.begin() as conn:
        ctx = company_ctx(conn)
        warehouse = stock.create_warehouse(ctx, "Main Store", default=True)
        item = conn.execute(select(m.item.c.id).where(
            m.item.c.company_id == ctx.company_id, m.item.c.name == "Copper Wire")).scalar_one()
        stock.make_stock_item(ctx, item, "moving_average")
        trusted = Trusted("the deliver_order scenario's starting stock")
        stock.receive(ctx, f"pr-{new_id()[:8]}", item, warehouse, "10", "20.00",
                      date(2026, 10, 1), trusted=trusted)
        trusted.verify(ctx)
    out = _run(engine, "create_sales_order",
               {"customer": "Hooli", "items": [{"item": "Copper Wire", "quantity": "5"}],
                "delivery_date": "2026-11-30"})
    return ({"order": out.data["number"]}, f"Deliver sales order {out.data['number']}.")


def create_estimate(request, engine):
    return ({"customer": "Hooli", "items": [{"item": "Copper Wire", "quantity": "3"}]},
            "Quote Hooli for 3 Copper Wire.")


def change_estimate(request, engine):
    out = _run(engine, "create_estimate",
               {"customer": "Hooli", "items": [{"item": "Copper Wire", "quantity": "3"}]})
    return ({"estimate": out.data["number"], "notes": "Valid while stock lasts."},
            f"Add a note to quote {out.data['number']}.")


def convert_estimate(request, engine):
    out = _run(engine, "create_estimate",
               {"customer": "Hooli", "items": [{"item": "Copper Wire", "quantity": "3"}]})
    return ({"estimate": out.data["number"]},
            f"Convert quote {out.data['number']} to an invoice.")


MONEY_SCENARIOS = {"create_invoice": create_invoice, "submit_invoice": submit_invoice,
                   "record_payment": record_payment, "reverse_payment": reverse_payment,
                   "cancel_invoice": cancel_invoice, "refund_customer": refund_customer,
                   "write_off_invoice": write_off_invoice,
                   "apply_invoice_discount": apply_invoice_discount,
                   "create_credit_note": create_credit_note,
                   "reverse_credit_note": reverse_credit_note, "reverse_discount": reverse_discount,
                   "reverse_write_off": reverse_write_off, "reverse_refund": reverse_refund,
                   "deliver_order": deliver_order,
                   "convert_estimate": convert_estimate}

NO_MONEY_SCENARIOS.update({"create_sales_order": create_sales_order,
                           "create_estimate": create_estimate, "change_estimate": change_estimate})
