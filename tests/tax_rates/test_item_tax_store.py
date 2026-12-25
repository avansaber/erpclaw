"""The tax an item holds for sales: the pairs, the normal tax of the books, the new rate for both forms and the
repeating invoices that keep another tax.

The shop: a candle at 14.40 with 20% in the price, two families of the same percent ("VAT" and "Low"), each with a
form in the price and a form on top.
"""
from __future__ import annotations

from datetime import date, timedelta

import pytest
from sqlalchemy import func, select, text
from sqlalchemy.exc import IntegrityError

from conftest import IS_SQLITE_RUN
from erpclaw_core import models
from erpclaw_core.common import company_ctx
from erpclaw_tax import item_tax
from erpclaw_tax import tables_rates as rt
from tests.pos.scenarios import TILL, Counter

TAXES = (("VAT in", "20", True), ("VAT on", "20", False), ("Low in", "20", True), ("Low on", "20", False))


def shop(engine, *, till=None) -> Counter:
    """Counter books with the four taxes, a candle, a wick and a soap; a till when `till` names its default tax."""
    c = Counter(engine).start(setup=False, opened=False)
    for name, rate, included in TAXES:
        c.play("add_tax_rate", name=name, kind="sale", rate=rate, price_included=included)
    for name, price in (("Candle", "14.40"), ("Wick", "3.60"), ("Soap", "6.00")):
        c.play("add_item", name=name, price=price)
    if till is not None:
        c.play("set_up_till", **{**TILL, "default_taxes": [till]})
    return c


def held(engine, item=None) -> list | None:
    """The stored pairs of an item (None: the normal tax of the books) by tax name; None when no row."""
    with engine.connect() as conn:
        ctx = company_ctx(conn)
        pairs = item_tax.held_pairs(ctx, None if item is None else conn.scalar(
            select(models.item.c.id).where(models.item.c.name == item)))
        names = {r.id: r.name for r in conn.execute(select(rt.tax_rate.c.id, rt.tax_rate.c.name))}
    return None if pairs is None else [(names[a], names[b] if b else None) for a, b in pairs]


def without(engine) -> int:
    """How many items hold no tax yet."""
    with engine.connect() as conn:
        return len(item_tax.items_without_tax(company_ctx(conn)))


def card(c: Counter, tool, **fields) -> dict:
    out = c.act(tool, **fields)
    assert out["kind"] == "card", out
    return out


def rows(out) -> dict:
    return {row["label"]: row["value"] for row in out["rows"]}


def versions(engine, name) -> list[tuple[str, date | None]]:
    with engine.connect() as conn:
        found = conn.execute(select(rt.tax_rate.c.rate, rt.tax_rate.c.start_date).where(
            rt.tax_rate.c.name == name).order_by(rt.tax_rate.c.start_date.nulls_first())).all()
    return [(r.rate, r.start_date) for r in found]


# (1) the pair, with the till and without it

def test_a_pair_takes_its_held_form_from_the_till_or_asks(engine):
    c = shop(engine)
    pair = [{"tax": "VAT in", "other_form": "VAT on"}]
    asking = card(c, "set_item_tax", items=["Candle"], taxes=pair)
    assert rows(asking)["Candle"] == "from nothing to VAT in (2.40 in 14.40). On top: VAT on."
    assert "Is the VAT in in the price 14.40?" in asking["warnings"]
    assert "These books have no normal tax. Which tax do sales have as a rule?" in asking["warnings"]
    left = without(engine) - 1
    assert f"{left} items have no tax yet." in asking["warnings"]
    done = c.approve(asking)
    assert done["data"]["changed"] == 1 and held(engine, "Candle") == [("VAT in", "VAT on")]
    assert "Candle: from nothing to VAT in (2.40 in 14.40). On top: VAT on." in done["text"]
    assert rows(asking)["New pair"] == "VAT in and VAT on" and "New pair: VAT in and VAT on." in done["text"]
    assert "Is the VAT in in the price 14.40?" in done["text"]
    # the owner says the prices have no tax in them: the form on top is held
    said = card(c, "set_item_tax", items=["Wick"], taxes=pair, price_includes_tax=False)
    assert rows(said)["Wick"] == "from nothing to VAT on. In the price: VAT in."
    assert not any(w.startswith("Is the") for w in said["warnings"])
    c.approve(said)
    assert held(engine, "Wick") == [("VAT on", "VAT in")]

    # a till that holds the form on top decides it: no question
    shop_with_till = shop_till_books(engine)
    decided = card(shop_with_till, "set_item_tax", items=["Soap"], taxes=pair)
    assert rows(decided)["Soap"] == "from nothing to VAT on. In the price: VAT in."
    assert not any(w.startswith("Is the") for w in decided["warnings"])


def shop_till_books(engine) -> Counter:
    """The same shop books with a till that holds VAT on as its default."""
    c = Counter(engine)
    c.play("set_up_till", **{**TILL, "default_taxes": ["VAT on"]})
    return c


def test_a_known_pair_wins_and_a_new_pair_is_a_row_of_its_own(engine):
    c = shop(engine)
    c.approve(card(c, "set_item_tax", items=["Candle"], taxes=[{"tax": "VAT in", "other_form": "VAT on"}],
                   price_includes_tax=True))
    # the owner names another other form for VAT in: the pair the books know wins
    again = card(c, "set_item_tax", items=["Wick"], taxes=[{"tax": "VAT in", "other_form": "Low on"}],
                 price_includes_tax=True)
    assert rows(again)["Wick"].startswith("from nothing to VAT in (0.60 in 3.60). On top: VAT on")
    assert any("VAT in is paired with VAT on in these books" in w for w in again["warnings"])
    c.approve(again)
    assert held(engine, "Wick") == [("VAT in", "VAT on")]
    # a pair that is new is a row of its own on the card, and its form is the one named
    fresh = card(c, "set_item_tax", items=["Soap"], taxes=[{"tax": "Low in", "other_form": "Low on"}],
                 price_includes_tax=True)
    assert rows(fresh)["Soap"] == "from nothing to Low in (1.00 in 6.00). On top: Low on."
    assert rows(fresh)["New pair"] == "Low in and Low on"
    c.approve(fresh)
    assert held(engine, "Soap") == [("Low in", "Low on")]
    # a pair the books know has no such row, on the card or in the answer
    assert "New pair" not in rows(again)
    known = card(c, "set_item_tax", items=["Candle"], taxes=[{"tax": "Low in"}], price_includes_tax=True)
    assert "New pair" not in rows(known)
    # two forms that are both in the price are no pair, and a fixed tax or 0% makes none
    c.play("add_tax_rate", name="Third", kind="sale", rate="5", price_included=True)
    c.play("add_tax_rate", name="Fourth", kind="sale", rate="5", price_included=True)
    refused = c.act("set_item_tax", items=["Candle"], taxes=[{"tax": "Third", "other_form": "Fourth"}])
    assert (refused["kind"], refused["code"]) == ("refusal", "item_tax_pair")
    c.play("add_tax_rate", name="Levy", kind="sale", fixed="0.10")
    levy = card(c, "set_item_tax", items=["Candle"], taxes=[{"tax": "Levy", "other_form": "Third"}])
    assert "Levy has no other form, so Third is left out." in levy["warnings"]
    assert rows(levy)["Candle"] == "from VAT in to Levy."


# (2) a new rate changes both forms

def test_a_new_rate_changes_both_forms_and_only_this_one_names_the_other(engine):
    c = shop(engine)
    c.approve(card(c, "set_item_tax", items=["Candle"], taxes=[{"tax": "VAT in", "other_form": "VAT on"}],
                   price_includes_tax=True))
    c.approve(card(c, "set_item_tax", items=["Soap"], taxes=[{"tax": "Low in", "other_form": "Low on"}],
                   price_includes_tax=True))
    with engine.connect() as conn:
        tomorrow = company_ctx(conn).today + timedelta(days=1)
    start = f"{tomorrow:%d %b %Y}"
    both = card(c, "change_tax_rate", tax="VAT on", rate="25", start=tomorrow.isoformat())
    assert rows(both)["Both forms"] == f"Both forms change on {start}: VAT on and VAT in, from 20% to 25%."
    done = c.approve(both)
    assert f"Both forms change on {start}: VAT on and VAT in, from 20% to 25%." in done["text"]
    assert [r for r, _ in versions(engine, "VAT in")] == ["20", "25"]
    assert [r for r, _ in versions(engine, "VAT on")] == ["20", "25"]
    # one form only: the card names the form that keeps the old rate
    one = card(c, "change_tax_rate", tax="Low in", rate="25", start=tomorrow.isoformat(), only_this_one=True)
    assert "Low on keeps 20%." in one["warnings"]
    assert "Both forms" not in rows(one)
    c.approve(one)
    assert [r for r, _ in versions(engine, "Low in")] == ["20", "25"]
    assert [r for r, _ in versions(engine, "Low on")] == ["20"]
    # a tax that is no pair changes alone, and switching a held tax off says how many items hold it
    off = card(c, "change_tax_rate", tax="VAT in", active=False)
    assert "1 item holds this tax. Its sales stop until it gets another one." in off["warnings"]


# (3) the repeating invoices that keep another tax or none

def test_the_card_names_the_repeating_invoices_that_keep_another_tax_or_none(engine):
    c = shop(engine)
    c.approve(card(c, "create_recurring_invoice", customer="Hooli", items=[{"item": "Candle", "quantity": "2"}],
                   unit="month", start_date="2027-01-01"))
    out = card(c, "set_item_tax", items=["Candle"], taxes=[{"tax": "VAT on"}])
    keeps = [w for w in out["warnings"] if "keeps" in w]
    assert len(keeps) == 1 and keeps[0].endswith("(Hooli) keeps no tax. Change it with change_recurring_invoice.")
    assert keeps[0].startswith("REC-")
    # an item that no repeating invoice bills says nothing
    assert not [w for w in card(c, "set_item_tax", items=["Soap"], taxes=[{"tax": "VAT on"}])["warnings"]
                if "keeps" in w]
    # an invoice that keeps no tax is named again for another tax, and for no tax it is not named
    c.approve(out)
    again = card(c, "set_item_tax", items=["Candle"], taxes=[{"tax": "VAT in"}])
    assert len([w for w in again["warnings"] if "keeps no tax" in w]) == 1
    assert not [w for w in card(c, "set_item_tax", items=["Candle"], no_tax=True)["warnings"] if "keeps" in w]
    # an invoice that keeps another tax names it
    c.approve(card(c, "create_recurring_invoice", customer="Initech", items=[
        {"item": "Wick", "quantity": "1", "taxes": ["Low on"]}], unit="month", start_date="2027-01-01"))
    other = card(c, "set_item_tax", items=["Wick"], taxes=[{"tax": "VAT on"}])
    assert [w for w in other["warnings"] if "(Initech) keeps Low on. Change it with" in w]
    # once the item holds the tax that the invoice keeps, the invoice is not named
    c.approve(card(c, "set_item_tax", items=["Wick"], taxes=[{"tax": "Low on"}]))
    same = card(c, "set_item_tax", items=["Wick"], taxes=[{"tax": "Low on"}, {"tax": "VAT on"}])
    assert not [w for w in same["warnings"] if "keeps" in w]


# the tax in the own price is the engine's figure

def test_the_tax_in_the_own_price_follows_the_rule_of_the_engine(engine):
    c = shop(engine)
    c.play("add_item", name="Odd", price="9.99")
    c.play("add_item", name="Fine", price="3.3333")
    c.play("add_tax_rate", name="Eco in", kind="sale", rate="5", price_included=True)
    # one tax in the price: 9.99 at 20% is a base of 8.33 and a tax of 1.66 (not 1.67)
    odd = card(c, "set_item_tax", items=["Odd"], taxes=[{"tax": "VAT in", "other_form": "VAT on"}],
               price_includes_tax=True)
    assert rows(odd)["Odd"] == "from nothing to VAT in (1.66 in 9.99). On top: VAT on."
    # a unit price keeps its four places
    fine = card(c, "set_item_tax", items=["Fine"], taxes=[{"tax": "VAT in", "other_form": "VAT on"}],
                price_includes_tax=True)
    assert " in 3.3333)" in rows(fine)["Fine"]
    # two taxes in the price share one base: 14.40 is a base of 11.52, 2.30 and 0.58
    both = card(c, "set_item_tax", items=["Candle"], taxes=[{"tax": "VAT in", "other_form": "VAT on"},
                                                           {"tax": "Eco in"}], price_includes_tax=True)
    assert rows(both)["Candle"] == ("from nothing to VAT in (2.30 in 14.40). On top: VAT on; "
                                    "Eco in (0.58 in 14.40).")
    done = c.approve(both)
    assert "VAT in (2.30 in 14.40)" in done["text"] and "Eco in (0.58 in 14.40)" in done["text"]


def test_two_taxes_in_the_price_give_the_rest_to_the_tax_that_the_engine_gives_it(engine):
    c = shop(engine)
    c.play("add_item", name="Rest", price="5.03")
    c.play("add_tax_rate", name="Eco in", kind="sale", rate="5", price_included=True)
    # the engine takes the taxes by name (Eco in, VAT in): the rounding cent goes to VAT in,
    # whatever the order in which the owner named them
    both = card(c, "set_item_tax", items=["Rest"], taxes=[{"tax": "VAT in", "other_form": "VAT on"},
                                                          {"tax": "Eco in"}], price_includes_tax=True)
    assert rows(both)["Rest"] == ("from nothing to VAT in (0.81 in 5.03). On top: VAT on; "
                                  "Eco in (0.20 in 5.03).")
    assert "VAT in (0.81 in 5.03)" in c.approve(both)["text"]


# a fixed rate on one form of a pair, the normal tax switched off

def test_a_fixed_rate_on_one_form_and_a_normal_tax_switched_off_are_said(engine):
    c = shop(engine)
    c.approve(card(c, "set_item_tax", items=["Candle"], taxes=[{"tax": "VAT in", "other_form": "VAT on"}],
                   price_includes_tax=True))
    with engine.connect() as conn:
        tomorrow = company_ctx(conn).today + timedelta(days=1)
    fixed = card(c, "change_tax_rate", tax="VAT on", fixed="1.00", start=tomorrow.isoformat())
    assert "VAT in keeps 20%." in fixed["warnings"]
    assert "Both forms" not in rows(fixed)
    c.approve(card(c, "set_item_tax", normal_tax=True, taxes=[{"tax": "Low on"}]))
    off = card(c, "change_tax_rate", tax="Low on", active=False)
    assert "It is the normal tax of these books." in off["warnings"]
    assert "It is the normal tax of these books." not in card(c, "change_tax_rate", tax="Low in",
                                                              active=False)["warnings"]


# (4) one normal tax for the books

def test_the_books_hold_one_normal_tax(engine):
    c = shop(engine)
    out = card(c, "set_item_tax", normal_tax=True, taxes=[{"tax": "VAT on"}])
    assert rows(out)["The normal tax of these books"] == "from nothing to VAT on."
    c.approve(out)
    assert held(engine) == [("VAT on", None)]
    # a second call changes the row, it does not add one
    c.approve(card(c, "set_item_tax", normal_tax=True, no_tax=True))
    assert held(engine) == []
    with engine.connect() as conn:
        assert conn.scalar(select(func.count()).select_from(rt.tax_item).where(rt.tax_item.c.item_id.is_(None))) == 1
    c.approve(card(c, "set_item_tax", normal_tax=True, clear=True))
    assert held(engine) is None


def test_two_normal_rows_of_one_company_are_refused_and_two_companies_may_each_have_one(engine):
    with engine.begin() as conn:
        company = company_ctx(conn).company_id
        other = conn.execute(text("SELECT * FROM company WHERE id = :c"), {"c": company}).mappings().one()
        day = date(2026, 12, 24)
        rt_insert = rt.tax_item.insert()
        conn.execute(rt_insert.values(id="n1", company_id=company, item_id=None, side="sale", taxes="[]", set_on=day))
        # an item row keeps its own key: the same item and side twice is refused
        item = conn.scalar(select(models.item.c.id).limit(1))
        conn.execute(rt_insert.values(id="i1", company_id=company, item_id=item, side="sale", taxes="[]", set_on=day))
    for bad in ({"id": "n2", "item_id": None, "side": "sale"}, {"id": "i2", "item_id": item, "side": "sale"}):
        with pytest.raises(IntegrityError):
            with engine.begin() as conn:
                conn.execute(rt.tax_item.insert().values(company_id=company, taxes="[]", set_on=day, **bad))
    # the other side has its own normal row
    with engine.begin() as conn:
        conn.execute(rt.tax_item.insert().values(id="n3", company_id=company, item_id=None, side="purchase",
                                                 taxes="[]", set_on=day))
    # a second company: a row of its own, as the key is for each company
    values = {k: v for k, v in other.items() if k not in ("id", "name")}
    with engine.begin() as conn:
        try:
            conn.execute(text("INSERT INTO company (id, name, " + ", ".join(values) + ") VALUES ('c2', 'Second Co', "
                              + ", ".join(f":{k}" for k in values) + ")"), values)
        except Exception as exc:  # noqa: BLE001  (a books file holds one company: its own door refuses the second)
            pytest.skip(f"this edition holds one company: {type(exc).__name__}")
        conn.execute(rt.tax_item.insert().values(id="n4", company_id="c2", item_id=None, side="sale", taxes="[]",
                                                 set_on=day))
    with pytest.raises(IntegrityError):
        with engine.begin() as conn:
            conn.execute(rt.tax_item.insert().values(id="n5", company_id="c2", item_id=None, side="sale",
                                                     taxes="[]", set_on=day))


# the migration: old books get the table and no row of any other table changes

SNAPSHOT = ("tax_rate", "tax_exempt_party", "tax_line", "tax_line_tax", "item", "party", "company", "account")


def _snapshot(engine) -> dict:
    out = {}
    with engine.connect() as conn:
        for name in SNAPSHOT:
            table = models.metadata.tables[name]
            out[name] = sorted(repr(sorted(r.items())) for r in conn.execute(select(table)).mappings())
    return out


@pytest.mark.skipif(IS_SQLITE_RUN, reason="the revision runs on PostgreSQL; the file edition has its own test")
def test_tax_0007_gives_old_books_the_table_and_changes_no_row(engine):
    from erpclaw_core import migrate
    from erpclaw_core.plugins import REGISTRY

    c = shop(engine)
    c.play("set_customer_tax_exempt", customer="Counter Customer", exempt=True)
    c.approve(card(c, "set_item_tax", items=["Candle"], taxes=[{"tax": "VAT in", "other_form": "VAT on"}],
                   price_includes_tax=True))
    before = _snapshot(engine)
    # the books as an older build left them: no table of items' taxes, the tax branch at tax_0006
    with engine.begin() as conn:
        conn.execute(text("DROP TABLE tax_item"))
        assert conn.execute(text("UPDATE alembic_version SET version_num = 'tax_0006' "
                                 "WHERE version_num LIKE 'tax\\_%'")).rowcount == 1
    with engine.begin() as conn:
        migrate.upgrade_plugin(conn, "tax")
    with engine.connect() as conn:
        head = migrate.branch_scripts(REGISTRY.plugins["tax"].migrations)[0].revision
        assert head == "tax_0007"
        assert sorted(v for v in migrate.applied_revisions(conn) if v.startswith("tax_")) == [head]
        assert conn.scalar(select(func.count()).select_from(rt.tax_item)) == 0
    assert _snapshot(engine) == before
    # the table works as the new books' one does: one normal row for each company and side
    day = date(2026, 12, 24)
    with engine.begin() as conn:
        company = company_ctx(conn).company_id
        conn.execute(rt.tax_item.insert().values(id="n1", company_id=company, item_id=None, side="sale",
                                                 taxes="[]", set_on=day))
    with pytest.raises(IntegrityError):
        with engine.begin() as conn:
            conn.execute(rt.tax_item.insert().values(id="n2", company_id=company, item_id=None, side="sale",
                                                     taxes="[]", set_on=day))


def test_tax_0007_on_a_books_file_rebuilds_it_and_changes_no_row(tmp_path, monkeypatch, capsys):
    """The file edition: books built before the table have no `tax_item`; the update rebuilds them with it and
    every row of every other table comes across as it was."""
    from erpclaw_core import books_update
    from erpclaw_core.db import make_engine
    from tests.unit.test_sqlite_cli import ready_books, set_cli_env

    engine, url, cid = ready_books(tmp_path)
    with engine.begin() as conn:
        account = conn.scalar(select(models.account.c.id).where(models.account.c.company_id == cid).limit(1))
        conn.execute(rt.tax_rate.insert().values(
            id="r1", company_id=cid, name="VAT", kind="sale", type="percent", rate="20", fixed_amount=None,
            price_included=False, start_date=None, end_date=None, active=True, liability_account_id=account,
            source=None, checked_on=None))
        conn.execute(text("DROP TABLE tax_item"))
        assert conn.execute(text("UPDATE alembic_version SET version_num = 'tax_0006' "
                                 "WHERE version_num = 'tax_0007'")).rowcount == 1
    before = _snapshot(engine)
    engine.dispose()
    set_cli_env(monkeypatch, url)
    assert books_update.main([]) == 0
    capsys.readouterr()
    rebuilt = make_engine(url)
    with rebuilt.connect() as conn:
        assert "tax_0007" in set(conn.execute(text("SELECT version_num FROM alembic_version")).scalars())
        assert conn.scalar(select(func.count()).select_from(rt.tax_item)) == 0
        assert conn.scalar(text("SELECT sql FROM sqlite_master WHERE name = 'uq_tax_item_books_side'"))
    assert _snapshot(rebuilt) == before
    rebuilt.dispose()


def test_the_normal_row_has_its_own_partial_unique_index(engine):
    with engine.connect() as conn:
        if IS_SQLITE_RUN:
            sql = conn.scalar(text("SELECT sql FROM sqlite_master WHERE name = 'uq_tax_item_books_side'"))
        else:
            sql = conn.scalar(text("SELECT indexdef FROM pg_indexes WHERE indexname = 'uq_tax_item_books_side'"))
    assert sql is not None and "UNIQUE" in sql.upper() and "item_id IS NULL" in sql


# the hint, the exemption words and the read of what items hold

HINT = "items have no tax of their own, so a sale takes the tax of the till. Set them with set_item_tax."


def say(c: Counter, tool, **fields) -> dict:
    """The approved answer of a write: its text and data."""
    return c.approve(card(c, tool, **fields))


def test_the_hint_names_the_items_without_a_tax_when_there_are_two_taxes_or_a_till_tax(engine):
    c = Counter(engine).start(setup=False, opened=False)
    # the counter books start with one tax for sales: a tax for purchases alone says nothing
    before = say(c, "add_tax_rate", name="Input", kind="purchase", rate="20")
    assert HINT not in before["text"]
    first = say(c, "add_tax_rate", name="VAT in", kind="sale", rate="20", price_included=True)
    assert f"{without(engine)} {HINT}" in first["text"]
    # a till with a default tax says it too, when it is set up and when it is changed
    till = say(c, "set_up_till", **TILL)
    assert f"{without(engine)} {HINT}" in till["text"]
    again = say(c, "change_till", **TILL)
    assert f"{without(engine)} {HINT}" in again["text"]
    none = say(c, "change_till", **{**TILL, "default_taxes": []})
    assert HINT not in none["text"]
    # when every item holds a tax there is nothing to say
    say(c, "set_item_tax", all_without_tax=True, no_tax=True)
    assert without(engine) == 0
    last = say(c, "add_tax_rate", name="Extra", kind="sale", rate="5")
    assert "set_item_tax" not in last["text"]
    assert c.act("set_item_tax", all_without_tax=True, no_tax=True)["code"] == "item_tax_none_left"


def test_the_exempt_card_says_what_it_does_and_the_tax_list_says_who_holds_a_tax(engine):
    c = shop(engine)
    words = ("All later invoices to this customer have no tax, until you clear it. "
             "For one job, send no_tax on that invoice.")
    assert words in card(c, "set_customer_tax_exempt", customer="Counter Customer", exempt=True)["warnings"]
    assert words not in card(c, "set_customer_tax_exempt", customer="Counter Customer", exempt=False)["warnings"]
    c.play("set_item_tax", items=["Candle", "Wick"], taxes=[{"tax": "VAT in", "other_form": "VAT on"}],
           price_includes_tax=True)
    c.play("set_item_tax", normal_tax=True, taxes=[{"tax": "VAT on"}])
    listed = {r["name"]: r for r in c.read("list_tax_rates")["rows"]}
    assert (listed["VAT in"]["items"], listed["VAT on"]["items"], listed["Low in"]["items"]) == (2, 2, 0)
    assert (listed["VAT on"]["normal"], listed["VAT in"]["normal"]) == (True, False)
