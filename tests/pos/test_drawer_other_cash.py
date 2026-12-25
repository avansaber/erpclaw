"""The close counts the money that came into or left the drawer outside the till."""
import json
from decimal import Decimal

import pytest
from sqlalchemy import select

from erpclaw_core import door, models
from erpclaw_core.common import company_ctx
from tests.pos.scenarios import TILL, Counter

D = Decimal


class Drawer:
    """One till on its own cash account 1010. `cash` is what the drawer really holds; the books are read from the ledger."""

    def __init__(self, engine):
        self.c = Counter(engine).start(opened=False)
        self.c.enable("transfer")
        self.c.enable("expenses")
        self.engine = engine
        self.cash = D("0")
        self.session = None
        self.answers, self.asked = True, 0
        self.nights = set()      # the entries that are money of a night between two sessions
        self.sold = []

    # the person at the till
    def open(self, counted=None):
        counted = self.cash if counted is None else counted
        self.session = self.c.play("open_till_session", till="Front", float_counted=format(counted, ".2f"))["number"]

    def sale(self, amount):
        out = self.c.approve(self.c.sale(lines=[dict(item="Gift Wrap", quantity="1", rate=format(amount, ".2f"), taxes=[])],
                                         cash_tendered=format(amount, ".2f")))
        self.cash += amount
        self.sold.append(out["data"]["number"])
        return out["data"]["number"]

    def give_back(self, number, amount):
        self.c.play("return_counter_sale", sale=number, everything=True, tender="cash")
        self.cash -= amount

    # money that moves in or out of the drawer, and the entry that says so
    def move(self, amount, typed=True, night=False):
        self.cash += amount
        return self.type_it(amount, night) if typed else None

    def type_it(self, amount, night=False):
        source, destination = ("1010", "1100") if amount < 0 else ("1100", "1010")
        number = self.c.play("record_transfer", source=source, destination=destination,
                             amount=format(abs(amount), ".2f"))["number"]
        if night:
            self.nights.add(number)
        return number

    def undo(self, number):
        self.c.play("reverse_transfer", transfer=number)

    def close(self, loss=D("0"), **said):
        self.cash += loss
        fields = dict(session=self.session, counted_cash=format(self.cash, ".2f"), **said)
        card = self.c.act("close_till_session", **fields)
        if card["kind"] == "refusal" and card["code"] == "pos_open_amount" and self.answers:
            self.asked += 1
            card = self.c.act("close_till_session", between_sessions=[c["label"] for c in card["choices"] if c["label"] in self.nights],
                              **fields)
        if card["kind"] != "card":
            return card
        return door.approve(self.engine, card["card_id"], card["digest"], self.c.owner)

    # the books
    def balance(self, number):
        with self.engine.connect() as conn:
            ctx = company_ctx(conn)
            account = conn.execute(select(models.account.c.id).where(models.account.c.company_id == ctx.company_id,
                                                                    models.account.c.number == number)).scalar_one()
            rows = conn.execute(select(models.ledger_entry.c.functional_debit, models.ledger_entry.c.functional_credit)
                                .where(models.ledger_entry.c.account_id == account)).all()
        return sum((r.functional_debit - r.functional_credit for r in rows), D("0"))

    @property
    def books(self):
        return self.balance("1010")

    @property
    def over(self):
        return -self.balance("6512")        # a shortage is a cost: it is a debit on the account

    def row(self, number=None):
        sessions = self.c.read("list_till_sessions")["sessions"]
        return next(r for r in sessions if r["number"] == (number or self.session))


def started(engine, float_in_books="100.00"):
    """A till with 100.00 in its drawer and in the books, and one session open that took 500.00 at the counter."""
    d = Drawer(engine)
    d.c.play("record_transfer", source="1100", destination="1010", amount=float_in_books)
    d.cash = D(float_in_books)
    d.open()
    d.sale(D("500.00"))
    return d


def first_close(d):
    out = d.close()
    assert out["kind"] == "posted", out
    return out


# --- money out of and into the drawer, case by case -------------------------------------------------------------

def play_a(d):                       # 15.00 out of the drawer, typed
    first_close(d); d.move(D("-500.00"), night=True); d.open(); d.sale(D("200.00")); d.move(D("-15.00")); return d.close()


def play_b(d):                       # last night's deposit, typed today
    first_close(d); d.move(D("-500.00"), typed=False); d.open(); d.type_it(D("-500.00"), True); d.sale(D("200.00")); return d.close()


def play_c(d):                       # both
    first_close(d); d.move(D("-500.00"), typed=False); d.open(); d.type_it(D("-500.00"), True); d.sale(D("200.00"))
    d.move(D("-15.00")); return d.close()


def play_d(d):                       # 15.00 typed as 150.00, undone, typed again
    first_close(d); d.open(); d.sale(D("200.00")); d.cash -= 15
    d.undo(d.type_it(D("-150.00"))); d.type_it(D("-15.00")); return d.close()


def play_e(d):                       # 15.00 of yesterday, typed today
    d.cash -= 15; first_close(d); d.open(); d.type_it(D("-15.00")); d.sale(D("200.00")); return d.close()


def play_f(d):                       # the float is typed 20.00 too low
    first_close(d); d.open(d.cash - 20); d.sale(D("100.00")); first_close(d)
    d.open(); d.sale(D("10.00")); d.move(D("-5.00")); return d.close()


def play_g(d):                       # two deposits in one night
    first_close(d); d.move(D("-300.00"), typed=False); d.move(D("-200.00"), typed=False); d.open()
    d.type_it(D("-300.00"), True); d.type_it(D("-200.00"), True); d.sale(D("200.00")); d.move(D("-15.00")); return d.close()


def play_n(d):                       # two deposits and rent typed, 20.00 gone: the two deposits are the only set that fits
    first_close(d); d.move(D("-300.00"), typed=False); d.move(D("-200.00"), typed=False); d.open()
    d.type_it(D("-300.00"), True); d.type_it(D("-200.00"), True); d.sale(D("200.00")); d.move(D("-15.00"))
    return d.close(D("-20.00"))


def play_h(d):                       # a deposit typed two days later
    first_close(d); d.move(D("-500.00"), typed=False); d.open(); d.sale(D("200.00")); first_close(d)
    d.move(D("-200.00"), typed=False); d.open(); d.type_it(D("-500.00"), True); d.sale(D("50.00")); first_close(d)
    d.open(); d.type_it(D("-200.00"), True); return d.close()


def play_i(d):                       # a wrong entry is seen after the close
    first_close(d); d.open(); d.sale(D("200.00")); d.cash -= 15; wrong = d.type_it(D("-150.00")); first_close(d)
    d.open(); d.undo(wrong); d.type_it(D("-15.00")); d.sale(D("20.00")); return d.close()


def play_j(d):                       # 40.00 stolen at night, then it is lost
    first_close(d); d.cash -= 40; d.open(); d.sale(D("30.00")); first_close(d)
    d.open(); d.sale(D("30.00")); d.move(D("-5.00")); return d.close(rest_is_lost=True)


def play_k(d):                       # takings in a safe on the same account, two nights
    first_close(d); d.move(D("-500.00"), typed=False); d.open(); d.sale(D("200.00")); first_close(d)
    d.move(D("-200.00"), typed=False); d.open(); d.sale(D("200.00")); first_close(d)
    d.move(D("-200.00"), typed=False); d.open(); d.type_it(D("-900.00"), True); d.move(D("-15.00")); d.sale(D("40.00"))
    return d.close()


def play_m(d):                       # six days of a shop: a deposit before the opening, a sale and a refund, an undone expense, a late deposit
    gift = d.sale(D("25.00"))
    first_close(d); d.move(D("-400.00"), night=True); d.open(); d.sale(D("300.00")); d.move(D("-20.00")); first_close(d)
    d.open(); d.sale(D("400.00")); d.move(D("-480.00")); d.give_back(gift, D("25.00")); first_close(d)
    d.open(); d.sale(D("250.00")); d.undo(d.type_it(D("-15.00"))); d.close(D("-5.00"))
    d.open(); d.sale(D("100.00")); d.move(D("-400.00"), typed=False); first_close(d)
    d.open(); d.type_it(D("-400.00")); d.sale(D("200.00")); d.move(D("-10.00")); return d.close()


# the case, how it is played, what was really lost, and how many questions the closes ask (only the late deposit asks)
CASES = [("a", play_a, "0.00", 0), ("b", play_b, "0.00", 0), ("c", play_c, "0.00", 0), ("d", play_d, "0.00", 0),
         ("e", play_e, "0.00", 0), ("f", play_f, "0.00", 0), ("g", play_g, "0.00", 0), ("h", play_h, "0.00", 1),
         ("i", play_i, "0.00", 0), ("j", play_j, "-40.00", 0), ("k", play_k, "0.00", 0), ("m", play_m, "-5.00", 0),
         ("n", play_n, "-20.00", 0)]


@pytest.mark.parametrize(("tag", "play", "over", "asked"), CASES, ids=[c[0] for c in CASES])
def test_each_case_ends_with_the_right_over_and_short_and_asks_only_when_it_must(engine, tag, play, over, asked):
    """Every entry typed at the end: over and short is only what was really lost, and the books hold what the drawer
    holds. A close asks only when the figures cannot tell which entry is which."""
    d = started(engine)
    out = play(d)
    assert out["kind"] == "posted", out
    assert d.asked == asked
    assert d.over == D(over)
    assert d.books == d.cash
    assert D(d.row()["open_amount"]) == 0


# --- what is the till's own and what is other money -------------------------------------------------------------

def test_a_sale_and_a_return_are_the_tills_own_and_a_paid_invoice_is_other(engine):
    d = Drawer(engine)
    d.open()
    sale = d.sale(D("40.00"))
    d.give_back(sale, D("40.00"))
    d.sale(D("30.00"))
    invoice = d.c.play("create_invoice", customer="Counter Customer",
                       items=[dict(item="Gift Wrap", quantity="5", rate="10.00", taxes=[])])["number"]
    d.c.play("record_payment", invoice=invoice, amount="50.00", account="1010")
    d.cash += D("50.00")
    out = d.close()
    assert out["kind"] == "posted", out
    row = d.row()
    assert (row["cash_sales"], row["cash_refunds"], row["other_cash"]) == ("70.00", "40.00", "50.00")
    assert (row["expected"], row["counted"], row["difference"]) == ("80.00", "80.00", "0.00")
    assert d.over == D("0.00") and d.books == d.cash


# --- a session closed before the update shows the same as before ------------------------------------------------

def block(text, number):
    """The lines of one session in the list."""
    lines = text.split("\n")
    start = next(i for i, line in enumerate(lines) if line.startswith(number))
    end = next((i for i in range(start + 1, len(lines)) if " · " in lines[i]), len(lines))
    return "\n".join(lines[start:end])


KEPT_ONLY = ("seq", "cash_account")
NEW_FIGURES = ("other_cash", "open_amount", "open_since", "lost", *KEPT_ONLY)


def test_a_session_closed_before_the_update_shows_what_it_showed(engine):
    from erpclaw_pos import tables as pt

    d = Drawer(engine)
    d.open()
    d.sale(D("58.35"))
    d.close()
    old_number = d.session
    with engine.begin() as conn:      # the stored count of a session closed before the update
        stored = json.loads(conn.execute(select(pt.session.c.close_figures)).scalar_one())
        for key in NEW_FIGURES:
            stored.pop(key)
        conn.execute(pt.session.update().values(close_figures=json.dumps(stored)))
    before = d.row(old_number)
    assert not set(NEW_FIGURES) & set(before)
    d.open()
    d.sale(D("10.00"))
    assert d.close()["kind"] == "posted"
    assert d.row(old_number) == before
    sessions = d.c.act("list_till_sessions")["text"]
    assert "Other money in and out" not in block(sessions, old_number)
    assert "Other money in and out" in block(sessions, d.session)
    report = d.c.act("get_report", report="pos_session_report")["text"]
    assert report.count("Other money in and out") == 1


def test_rent_paid_from_the_drawer_is_on_the_card_and_is_not_a_difference(engine):
    d = Drawer(engine)
    d.c.play("record_transfer", source="1100", destination="1010", amount="100.00")
    d.cash = D("100.00")
    d.open()
    expense = d.c.play("record_expense", account="6100", amount="15.00", paid_from="1010")["number"]
    d.cash -= D("15.00")
    card = d.c.act("close_till_session", session=d.session, counted_cash="85.00")
    assert card["kind"] == "card", card
    rows = {row["label"]: row["value"] for row in card["rows"]}
    assert rows["Other money in and out"] == f"-15.00 ({expense})"
    assert rows["Expected"] == "85.00 USD" and rows["Difference"] == "0.00 USD"
    out = door.approve(engine, card["card_id"], card["digest"], d.c.owner)
    assert out["kind"] == "posted" and out["ledger"] == []
    assert d.over == D("0.00") and d.books == d.cash


# --- the first close after the update, a new cash account, two tills on one account -----------------------------

def test_the_first_close_after_the_update_starts_from_the_books_at_the_opening(engine):
    """The last close kept no posting number: no question, and what is left over is dropped."""
    from erpclaw_pos import tables as pt

    d = Drawer(engine)
    d.c.play("record_transfer", source="1100", destination="1010", amount="100.00")
    d.cash = D("100.00")
    d.open()
    d.sale(D("200.00"))
    first_close(d)
    with engine.begin() as conn:
        stored = json.loads(conn.execute(select(pt.session.c.close_figures)).scalar_one())
        for key in ("other_cash", "open_amount", "open_since", "lost", "seq", "cash_account"):
            stored.pop(key)
        conn.execute(pt.session.update().values(close_figures=json.dumps(stored)))
    d.move(D("-300.00"), typed=False)      # the deposit of the night is not typed, and the old close did not know it
    d.open()
    d.sale(D("50.00"))
    d.move(D("-15.00"))
    out = d.close()
    assert out["kind"] == "posted", out
    row = d.row()
    assert (row["other_cash"], row["open_amount"], row["difference"]) == ("-15.00", "0.00", "0.00")
    assert row["open_since"] is None
    with engine.connect() as conn:
        text = conn.execute(select(pt.session.c.close_figures).where(pt.session.c.number == d.session)).scalar_one()
    assert "seq" in json.loads(text)                       # the next close starts from it
    assert not set(KEPT_ONLY) & set(row)                   # and it is not shown


# --- the opening card -------------------------------------------------------------------------------------------

def test_the_opening_card_names_the_last_count_when_another_is_typed(engine):
    d = Drawer(engine)
    d.c.play("record_transfer", source="1100", destination="1010", amount="100.00")
    d.cash = D("100.00")
    d.open()
    d.sale(D("20.00"))
    first_close(d)
    counted = d.row()["counted"]
    card = d.c.act("open_till_session", till="Front", float_counted="80.00")
    said = f"The last close counted {counted}. You typed 80.00."
    assert ("Last close", said) in [(r["label"], r["value"]) for r in card["rows"]]
    assert all(b["amount"] is None for b in card["books"])
    same = d.c.act("open_till_session", till="Front", float_counted=counted)
    assert "The last close counted" not in json.dumps(same)


def test_the_books_part_of_the_opening_card_holds_no_amount(engine):
    d = Drawer(engine)
    d.c.play("record_transfer", source="1100", destination="1010", amount="100.00")
    d.cash = D("100.00")
    d.open()
    d.sale(D("20.00"))
    first_close(d)
    card = d.c.act("open_till_session", till="Front", float_counted="80.00")
    assert [(b["text"], b["amount"]) for b in card["books"]] == [
        ("The float is cash already in the till account. Nothing is posted.", None)]


def test_the_books_part_of_a_close_card_holds_only_what_posts(engine):
    d = started(engine)
    first_close(d)
    d.cash -= 200                          # money left the drawer and nothing in the books says where
    d.open()
    d.sale(D("100.00"))
    card = d.c.act("close_till_session", session=d.session, counted_cash=format(d.cash, ".2f"))
    assert card["kind"] == "card", card
    assert any("nothing in the books says where" in r["value"] and r["amounts"] for r in card["rows"])
    assert all(b["amount"] is None for b in card["books"])


# --- what stays open, and rest_is_lost --------------------------------------------------------------------------

def test_the_open_amount_is_named_and_rest_is_lost_sends_it_to_over_and_short(engine):
    d = started(engine)
    first_close(d)
    d.cash -= 200                          # money left the drawer and nothing in the books says where
    d.open()
    d.sale(D("100.00"))
    out = d.close()
    assert out["kind"] == "posted", out
    first = d.row()
    assert first["open_amount"] == "-200.00" and first["open_since"] is not None
    assert "left the drawer since" in out["text"] and "nothing in the books says where" in out["text"]
    assert "send rest_is_lost, and it goes to over and short" in out["text"]
    assert d.over == D("0.00")
    d.open()
    d.sale(D("10.00"))
    lost = d.close(rest_is_lost=True)
    assert lost["kind"] == "posted", lost
    second = d.row()
    assert second["lost"] == "-200.00" and second["open_amount"] == "0.00"
    assert d.over == D("-200.00") and d.books == d.cash


def test_an_entry_that_comes_later_takes_the_open_amount_back(engine):
    d = started(engine)
    first_close(d)
    d.move(D("-500.00"), typed=False)
    d.open()
    d.sale(D("100.00"))
    assert d.close()["kind"] == "posted"
    assert d.row()["open_amount"] == "-500.00"
    d.open()
    d.type_it(D("-500.00"))
    assert d.close()["kind"] == "posted"
    assert d.row()["open_amount"] == "0.00" and d.over == D("0.00") and d.books == d.cash


def test_the_question_names_the_whole_open_amount_and_all_entries(engine):
    d = started(engine)
    first_close(d)
    d.move(D("-500.00"), typed=False)
    d.move(D("-100.00"), typed=False)
    d.open()
    d.sale(D("100.00"))
    assert d.close()["kind"] == "posted"
    d.open()
    one = d.type_it(D("-500.00"), True)
    two = d.move(D("-15.00"))
    d.sale(D("10.00"))
    card = d.c.act("close_till_session", session=d.session, counted_cash=format(d.cash, ".2f"))
    assert card["kind"] == "refusal" and card["code"] == "pos_open_amount", card
    assert "600.00 left the drawer since " in card["text"]
    assert f"Which of these entries are a part of it: {one} (500.00), {two} (15.00), or none?" in card["text"]
    answered = d.close(between_sessions=[one])
    assert answered["kind"] == "posted", answered
    assert d.row()["open_amount"] == "-100.00"


def close_lines(d):
    """The lines of every close posting, one list for each posting, oldest first."""
    with d.engine.connect() as conn:
        rows = conn.execute(select(models.posting.c.id, models.account.c.number, models.ledger_entry.c.functional_debit,
                                   models.ledger_entry.c.functional_credit)
                            .join(models.ledger_entry, models.ledger_entry.c.posting_id == models.posting.c.id)
                            .join(models.account, models.account.c.id == models.ledger_entry.c.account_id)
                            .where(models.posting.c.voucher_type == "pos_session_close")
                            .order_by(models.posting.c.seq, models.ledger_entry.c.line_no)).all()
    postings = {}
    for row in rows:
        postings.setdefault(row.id, []).append((row.number, row.functional_debit - row.functional_credit))
    return list(postings.values())


def test_a_difference_and_the_lost_rest_are_two_lines_of_one_posting(engine):
    d = started(engine)
    first_close(d)
    d.cash -= 200
    d.open()
    d.sale(D("100.00"))
    assert d.close()["kind"] == "posted"
    d.open()
    d.sale(D("10.00"))
    out = d.close(loss=D("-2.00"), rest_is_lost=True)
    assert out["kind"] == "posted", out
    row = d.row()
    assert (row["difference"], row["lost"]) == ("-2.00", "-200.00")
    last = close_lines(d)[-1]
    assert len(last) == 4
    assert sorted(amount for number, amount in last if number == "6512") == [D("2.00"), D("200.00")]
    assert sum(amount for number, amount in last if number == "1010") == D("-202.00")
    assert d.over == D("-202.00") and d.books == d.cash


def test_the_list_and_the_answer_say_what_was_lost_in_plain_words_and_keep_the_inner_figures_back(engine):
    d = started(engine)
    first_close(d)
    d.cash -= 200
    d.open()
    d.sale(D("100.00"))
    assert d.close()["kind"] == "posted"
    d.open()
    d.sale(D("10.00"))
    out = d.close(rest_is_lost=True)
    assert "200.00 USD that left the drawer was sent to over and short as lost." in out["text"]
    assert not set(KEPT_ONLY) & set(out["data"])
    sessions = d.c.act("list_till_sessions")
    assert "Lost -200.00 USD" in block(sessions["text"], d.session)
    assert all(not set(KEPT_ONLY) & set(r) for r in sessions["data"]["sessions"])


def test_money_that_came_into_the_drawer_is_said_as_came_into(engine):
    d = started(engine)
    first_close(d)
    d.cash += 200
    d.open()
    d.sale(D("100.00"))
    assert d.close()["kind"] == "posted"
    d.open()
    d.sale(D("10.00"))
    out = d.close(rest_is_lost=True)
    assert "200.00 USD that came into the drawer was sent to over and short as lost." in out["text"]
    assert d.over == D("200.00")


def test_the_card_marks_the_entry_taken_as_the_open_amount(engine):
    d = started(engine)
    first_close(d)
    d.move(D("-500.00"), typed=False)
    d.open()
    d.sale(D("100.00"))
    assert d.close()["kind"] == "posted"
    d.open()
    deposit = d.type_it(D("-500.00"))
    rent = d.move(D("-15.00"))
    d.sale(D("10.00"))
    d.cash -= 20                                  # and 20.00 are really gone: the figures cannot take the day by itself
    card = d.c.act("close_till_session", session=d.session, counted_cash=format(d.cash, ".2f"))
    rows = {row["label"]: row["value"] for row in card["rows"]}
    assert rows["Other money in and out"] == f"-15.00 ({deposit} taken as the open amount, {rent})"
    assert rows["Difference"] == "-20.00 USD"


def test_two_tills_on_one_cash_account_count_as_before_and_the_card_says_so(engine):
    d = Drawer(engine)
    d.c.play("add_warehouse", name="Shop Back")
    d.c.play("set_up_till", **{**TILL, "name": "Back", "warehouse": "Shop Back"})
    d.c.play("record_transfer", source="1100", destination="1010", amount="100.00")
    d.cash = D("100.00")
    d.open()
    d.c.play("record_expense", account="6100", amount="15.00", paid_from="1010")
    d.cash -= D("15.00")
    card = d.c.act("close_till_session", session=d.session, counted_cash=format(d.cash, ".2f"))
    assert card["kind"] == "card", card
    rows = {row["label"]: row["value"] for row in card["rows"]}
    assert rows["Other money in and out"].startswith("0.00")
    assert rows["Difference"] == "-15.00 USD"
    assert "Give each till its own cash account." in json.dumps(card)


def test_a_till_with_a_changed_cash_account_starts_from_the_books_at_the_opening(engine):
    d = Drawer(engine)
    d.c.play("record_transfer", source="1100", destination="1010", amount="100.00")
    d.cash = D("100.00")
    d.open()
    d.sale(D("20.00"))
    first_close(d)
    d.c.play("add_account", name="Cash Box", number="1011", parent="1000")
    d.c.play("change_account", account="1011", role="bank")
    d.c.play("change_till", **{**TILL, "cash_account": "1011"})
    d.c.play("record_transfer", source="1100", destination="1011", amount="60.00")
    d.c.play("open_till_session", till="Front", float_counted="50.00")
    d.c.play("record_transfer", source="1011", destination="1100", amount="5.00")
    session = d.c.read("list_till_sessions")["sessions"][0]["number"]
    card = d.c.act("close_till_session", session=session, counted_cash="45.00")
    assert card["kind"] == "card", card
    out = door.approve(engine, card["card_id"], card["digest"], d.c.owner)
    assert out["kind"] == "posted" and out["ledger"] == []
    row = d.row(session)
    assert (row["other_cash"], row["open_amount"], row["difference"]) == ("-5.00", "0.00", "0.00")
