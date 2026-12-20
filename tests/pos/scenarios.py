"""Counter sales through the books door."""
from functools import partial

from erpclaw_core import door

TILL = dict(name="Front", warehouse="Shop Front", cash_account="1010", card_account="1015",
            walk_in_customer="Counter Customer", default_taxes=["Sales Tax"], cash_step="0.05",
            rounding_gain_account="4210", rounding_loss_account="6511", over_short_account="6512")


class Counter:
    def __init__(self, engine):
        self.engine = engine
        self.owner = door.person(engine)

    def act(self, tool, **fields):
        return door.act(self.engine, tool, fields, self.owner)

    def approve(self, card):
        assert card["kind"] == "card", card
        out = door.approve(self.engine, card["card_id"], card["digest"], self.owner)
        assert out["kind"] == "posted", out
        return out

    def play(self, tool, **fields):
        return self.approve(self.act(tool, **fields))["data"]

    def read(self, tool, **fields):
        out = self.act(tool, **fields)
        assert out["kind"] == "read", out
        return out["data"]

    def enable(self, app):
        if not any(row["name"] == app and row["status"] == "on" for row in self.read("list_plugins")["rows"]):
            self.play("switch_on_plugin", plugin=app)

    def start(self, *, setup=True, opened=True, with_goods=False):
        self.enable("pos")
        self.enable("stock")
        self.enable("tax")
        self.play("add_customer", name="Counter Customer")
        self.play("add_tax_rate", name="Sales Tax", kind="sale", rate="8")
        for number, name, parent, role in (
                ("1010", "Cash Drawer", "1000", "bank"), ("1015", "Card Clearing", "1000", "bank"),
                ("4210", "Rounding Gain", "4000", "pos_rounding_gain"),
                ("6511", "Rounding Loss", "6000", "pos_rounding_loss"),
                ("6512", "Till Difference", "6000", "pos_over_short")):
            self.play("add_account", name=name, number=number, parent=parent)
            self.play("change_account", account=number, role=role)
        self.play("add_warehouse", name="Shop Front")
        self.play("add_item", name="Gift Wrap", price="2.00")
        if with_goods:
            self.play("add_supplier", name="Pottery Works")
            self.play("add_warehouse", name="Main")
            self.play("add_item", name="Mug", price="10.00", kind="stock", unit="each", warehouse="Main",
                      valuation_method="fifo")
            for warehouse, qty in (("Shop Front", "20"), ("Main", "5")):
                self.play("record_goods_received", warehouse=warehouse, supplier="Pottery Works", settlement="still_owed",
                          lines=[{"item": "Mug", "quantity": qty, "rate": "4.00"}])
        if setup:
            self.play("set_up_till", **TILL)
        if opened:
            self.session = self.play("open_till_session", till="Front", float_counted="100.00")["number"]
        return self

    def sale(self, **extra):
        return self.act("record_counter_sale", **(dict(till="Front", cash_tendered="40.00",
                                                      lines=[dict(item="Mug", quantity="3")]) | extra))

    def sales(self):
        return self.read("list_counter_sales", session=self.session)["sales"]


def prepared(request, engine, action):
    """A separate till for each card, on the demo chart and a known service item."""
    from sqlalchemy import select
    from erpclaw_core import models
    from erpclaw_core.common import company_ctx
    from erpclaw_pos.tables import till

    c = Counter(engine)
    c.enable("pos")
    c.enable("stock")
    with engine.connect() as conn:
        ctx = company_ctx(conn)
        count = len(conn.execute(select(till.c.id).where(till.c.company_id == ctx.company_id)).all())
        over_short = conn.scalar(select(models.account.c.number).where(models.account.c.company_id == ctx.company_id,
                                                                       models.account.c.account_type == "pos_over_short"))
    name = f"Front counter {count + 1}"
    if not over_short:
        over_short = "6512"
        c.play("add_account", name="Till Difference", parent="6000", number=over_short)
        c.play("change_account", account=over_short, role="pos_over_short")
    c.play("add_warehouse", name=name)
    fields = dict(name=name, warehouse=name, cash_account="1100", walk_in_customer="Hooli",
                  over_short_account=over_short)
    if action == "set_up_till":
        return fields, f"Set up {name} for Hooli, with cash in 1100."
    c.play("set_up_till", **fields)
    if action == "change_till":
        return {**fields, "card_account": "1100"}, f"Take card payments into 1100 at {name} too."
    opening = dict(till=name, float_counted="100.00")
    if action == "open_till_session":
        return opening, f"Open {name} with 100.00 cash."
    number = c.play("open_till_session", **opening)["number"]
    if action == "close_till_session":
        return dict(session=number, counted_cash="99.50"), f"Close {number} with 99.50 cash."
    if action == "return_counter_sale":
        sale = c.play("record_counter_sale", till=name, lines=[dict(item="Copper Wire", quantity="1")],
                      cash_tendered="30.00")
        return dict(sale=sale["number"], everything=True, tender="cash"), f"Return {sale['number']} in full for cash."
    return dict(till=name, lines=[dict(item="Copper Wire", quantity="1")], cash_tendered="30.00"), (
        f"Sell one Copper Wire at {name} for 28.00 and take 30.00 in cash.")


MONEY_SCENARIOS = {action: partial(prepared, action=action) for action in ("record_counter_sale", "close_till_session", "return_counter_sale")}
NO_MONEY_SCENARIOS = {action: partial(prepared, action=action)
                      for action in ("set_up_till", "change_till", "open_till_session")}
