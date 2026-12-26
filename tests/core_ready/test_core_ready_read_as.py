"""A record is used only when each sent word is a word of its name; a similar name is a question; a name that is
not the record's own is noted on the card ("You said Smith. In the books: Smith & Sons.") and, within the posting
limit, in the answer.

The demo books are in USD. An invoice of one Motor Housing Unit at its listed 120.00 posts 120.00 to receivables
and 120.00 to sales. Lakeside Paper Supply gets a bill of 1,500.00 for electricity, and is paid 50.00 of it.
"""
from __future__ import annotations

import json
import unicodedata

import pytest
from sqlalchemy import func, select

from erpclaw_core import approvals, door, masters
from erpclaw_core import models as m
from erpclaw_core.common import Refusal, company_ctx
from erpclaw_core.masters import match_noted

RAM, RAMA, RIMA = "\u0930\u093e\u092e", "\u0930\u092e\u093e", "\u0930\u0940\u092e\u093e"  # three Devanagari names
POSTED = "Posted within the owner's limit, without a card. Rechecked before saving."


def one(*names):
    return [(name, None) for name in names]


# (the records, what was sent, kind, what happens): "use X" without a note, "say X" with the note, "ask", "unknown".
NAMES = [
    (one("Harris Joinery", "Hillside Preserves"), "Morris Joinery", "customer", "ask"),
    (one("Harris Joinery", "Hillside Preserves"), "Fellside", "customer", "ask"),
    (one("Smith", "Smith & Sons"), "Smith", "customer", "use Smith"),
    (one("Smith & Sons"), "Smith", "customer", "say Smith & Sons"),
    (one("Acme Ltd"), "Acme", "customer", "say Acme Ltd"),
    (one("Acme Ltd", "Acme Foods"), "Acme", "customer", "ask"),
    (one("Anna Schmidt"), "Schmidt", "customer", "say Anna Schmidt"),
    (one("Anna Schmidt"), "Peter Schmidt", "customer", "unknown"),
    (one("Anna Schmidt"), "Schmidt, Anna", "customer", "say Anna Schmidt"),
    (one("Andersen"), "Anderson", "customer", "ask"),
    (one("Bolt M8 x 40"), "Bolt M8 x 45", "item", "unknown"),
    (one("Paint 5L"), "Paint 1L", "item", "unknown"),
    (one("Wire 2.5 mm"), "Wire 25 mm", "item", "ask"),
    (one("Pipe 3/4"), "Pipe 34", "item", "ask"),
    (one("Lens +1.50"), "Lens -1.50", "item", "ask"),
    (one("Wire 2.5 mm"), "Wire 25", "item", "ask"),
    (one("Mug"), "Mugs", "item", "use Mug"),
    (one("Glass", "Glasses"), "Glasses", "item", "use Glasses"),
    (one("M\u00fcller GmbH"), "Muller GmbH", "customer", "say M\u00fcller GmbH"),
    (one(RAM), RAMA, "customer", "ask"),
    (one(RAM), RIMA, "customer", "ask"),
    (one("Caf\u00e9 Luna"), unicodedata.normalize("NFD", "Caf\u00e9 Luna"), "customer", "use Caf\u00e9 Luna"),
    (one("Northwind Traders", "Northwind Foods"), "Northwind", "customer", "ask"),
    (one("Acme Ltd"), "Acme Inc", "customer", "say Acme Ltd"),
    (one("IBM"), "IKM", "customer", "ask"),
    (one("James Thomas"), "Thomas James", "customer", "say James Thomas"),
    (one("Harris Joinery"), "the joinery", "customer", "say Harris Joinery"),
    (one("O'Brien & Co"), "OBrien & Co", "customer", "say O'Brien & Co"),
    ([("Charlotte Reed", "Boston"), ("Bright Foods", "Charlotte")], "Charlotte", "customer", "ask"),
    ([("Hill Farm", "Lincoln")], "Lincoln", "customer", "say Hill Farm"),
    (one("VAT Reduced"), "VAT", "tax", "say VAT Reduced"),
    (one("Bank", "Bank Charges", "Rent", "Repairs"), "Bank", "account", "use Bank"),
    (one("Bank", "Bank Charges", "Rent", "Repairs"), "Rents", "account", "say Rent"),
    (one("Bolt 8 x 40"), "Bolt 8 x 8", "item", "ask"),
    (one("Adapter 1/2 to 3/4"), "Adapter 3/4 to 1/2", "item", "ask"),
    (one("Harris Joinery"), "Harris & Harris", "customer", "ask"),
    (one("\u30d0\u30c8"), "\u30cf\u30c8", "customer", "unknown"),  # two Japanese words that differ by a mark
    (one("H\u1ed3 Caf\u00e9"), "H\u1ed9 Caf\u00e9", "customer", "unknown"),  # two Vietnamese words
    (one("H\u1ed3 Caf\u00e9"), "Ho Cafe", "customer", "say H\u1ed3 Caf\u00e9"),
]


class _Ctx:
    def __init__(self):
        self.extra = {}


def _outcome(rows, said, kind) -> tuple[str, dict | None]:
    records = [{"id": str(i), "name": name, "city": city, "email": None} for i, (name, city) in enumerate(rows)]
    ctx = _Ctx()
    try:
        row = match_noted(ctx, records, said, kind, plural=kind in ("item", "account"), references=kind == "customer")
    except Refusal as refusal:
        return ("ask" if refusal.code == f"{kind}_ambiguous" else
                "unknown" if refusal.code == f"{kind}_unknown" else refusal.code), None
    notes = ctx.extra.get("read_as", [])
    assert len(notes) <= 1
    return ("say " if notes else "use ") + row["name"], (notes[0] if notes else None)


def test_the_table_of_names():
    wrong = []
    for rows, said, kind, right in NAMES:
        got, _note = _outcome(rows, said, kind)
        if got != right:
            wrong.append(f"{said!r} among {[n for n, _ in rows]}: {got}, not {right}")
    assert wrong == []


def test_the_words_of_a_note_a_city_and_a_similar_name():
    assert _outcome(one("Smith & Sons"), "Smith", "customer")[1]["text"] == "You said Smith. In the books: Smith & Sons."
    assert _outcome([("Hill Farm", "Lincoln")], "Lincoln", "customer")[1]["text"] == (
        "You said Lincoln. In the books: Hill Farm, of Lincoln.")
    with pytest.raises(Refusal) as caught:
        masters._match([{"id": "1", "name": "Harris Joinery"}], "Morris Joinery", "customer")
    assert caught.value.message == (
        "There is no customer called Morris Joinery. A similar name is in the books: Harris Joinery. Ask the person "
        "which one. Do not choose for them. If it is a new one, add Morris Joinery first.")
    assert caught.value.code == "customer_ambiguous" and caught.value.options == ["Harris Joinery"]
    assert caught.value.data["choices"] == [{"label": "Harris Joinery", "ref": "Harris Joinery"}]


def _add_customer(engine, name: str) -> None:
    with engine.begin() as conn:
        masters.create_party(company_ctx(conn), "customer", name)


def _postings(engine) -> int:
    with engine.connect() as conn:
        return conn.execute(select(func.count()).select_from(m.posting)).scalar_one()


def _invoice(customer: str) -> dict:
    return {"customer": customer, "items": [{"item": "Motor Housing Unit", "quantity": "1"}]}


SMITH_ROW = {"field": "customer", "value": "Smith & Sons", "why": "read_as",
             "text": "You said Smith. In the books: Smith & Sons."}


def test_an_invoice_for_a_short_name_notes_it_on_the_card_and_a_yes_posts(engine):
    _add_customer(engine, "Smith & Sons")
    owner = door.person(engine)
    card = door.act(engine, "create_invoice", _invoice("Smith"), owner)
    assert card["kind"] == "card", card
    assert ["Customer", "Smith & Sons"] in [[r["label"], r["value"]] for r in card["rows"]]
    assert [row for row in card["filled_in"] if row["why"] == "read_as"] == [SMITH_ROW]
    before = _postings(engine)
    posted = door.approve(engine, card["card_id"], card["digest"], owner)
    assert posted["kind"] == "posted", posted
    assert _postings(engine) == before + 1


def test_a_supplier_paid_by_a_short_name_posts_on_a_yes(engine):
    owner = door.person(engine)
    card = door.act(engine, "add_supplier", {"name": "Lakeside Paper Supply"}, owner)
    assert door.approve(engine, card["card_id"], card["digest"], owner)["kind"] == "posted"
    card = door.act(engine, "record_bill", {"supplier": "Lakeside Paper Supply", "date": "2026-10-16",
                                            "lines": [{"account": "Electricity", "amount": "1500.00"}]}, owner)
    assert door.approve(engine, card["card_id"], card["digest"], owner)["kind"] == "posted"
    card = door.act(engine, "pay_supplier", {"supplier": "Lakeside", "amount": "50.00"}, owner)
    assert card["kind"] == "card", card
    assert {"field": "supplier", "value": "Lakeside Paper Supply", "why": "read_as",
            "text": "You said Lakeside. In the books: Lakeside Paper Supply."} in card["filled_in"]
    before = _postings(engine)
    posted = door.approve(engine, card["card_id"], card["digest"], owner)
    assert posted["kind"] == "posted", posted
    assert _postings(engine) == before + 1
    assert "50.00" in [a["value"] for a in posted["amounts"]]


def test_within_the_limit_the_answer_says_how_the_name_was_read(engine):
    _add_customer(engine, "Smith & Sons")
    owner = door.person(engine)
    card = door.act(engine, "set_policy_limit", {"amount": "500.00"}, owner)
    assert door.approve(engine, card["card_id"], card["digest"], owner)["kind"] == "posted"
    before = _postings(engine)
    out = door.act(engine, "create_invoice", _invoice("Smith"), owner)
    assert out["kind"] == "posted", out
    assert _postings(engine) == before + 1
    assert out["text"].endswith(f"{POSTED} You said Smith. In the books: Smith & Sons.")
    assert out["filled_in"] == [SMITH_ROW]


def test_a_card_after_an_old_card_with_another_short_name_has_only_its_own_note(engine):
    _add_customer(engine, "Smith & Sons")
    owner = door.person(engine)
    old = door.act(engine, "create_invoice", _invoice("Smith"), owner)
    assert door.approve(engine, old["card_id"], old["digest"], owner)["kind"] == "posted"
    card = door.act(engine, "create_invoice", _invoice("Wayne"), owner)
    assert card["kind"] == "card", card
    assert [row for row in card["filled_in"] if row["why"] == "read_as"] == [
        {"field": "customer", "value": "Wayne Enterprises", "why": "read_as",
         "text": "You said Wayne. In the books: Wayne Enterprises."}]
    with engine.connect() as conn:
        stored = json.loads(conn.execute(select(m.approval.c.card_json).where(
            m.approval.c.id == card["card_id"])).scalar_one())
    assert "Smith & Sons" not in json.dumps(stored)
    # the same card made again for the same words has the same note, and its Yes posts
    assert door.approve(engine, card["card_id"], card["digest"], owner)["kind"] == "posted"


def test_a_name_in_a_free_text_field_makes_no_row():
    class Request(approvals.BaseModel):
        customer: str
        note: str

    notes = [{"what": "customer", "said": "Smith", "name": "Smith & Sons", "text": "You said Smith. In the "
              "books: Smith & Sons."}]
    rows = approvals._read_as_rows(Request(customer="Smith", note="Smith"), notes, [])
    assert [row["field"] for row in rows] == ["customer"]
    assert approvals._read_as_rows(object(), notes, []) == []  # a request that is no input model


def test_a_note_left_from_before_the_card_makes_no_row_on_it(engine, monkeypatch):
    _add_customer(engine, "Smith & Sons")
    left = {"what": "customer", "said": "Smith", "name": "Smith Old Co",
            "text": "You said Smith. In the books: Smith Old Co."}
    contract = approvals.REGISTRY.contracts["create_invoice"]
    from erpclaw_core import repeat_note

    def warn_and_look_up(ctx, **_kw):  # the lookups of an older card, made while this card is made
        ctx.extra.setdefault("read_as", []).append(dict(left))
        return None

    monkeypatch.setattr(repeat_note, "repeat_warning", warn_and_look_up)
    with engine.begin() as conn:
        ctx = company_ctx(conn)
        ctx.extra["read_as"] = [dict(left)]
        owner = door.person(engine)
        card = approvals._preview(ctx, contract, contract.input_model(**_invoice("Smith")), principal_id=owner["id"])
        assert "read_as" not in ctx.extra
    assert [row for row in card["filled_in"] if row["why"] == "read_as"] == [SMITH_ROW]


class _Lines(approvals.BaseModel):
    customer: str
    supplier: str = ""
    party: str = ""
    items: list[dict] = []


def _note(what, said, name):
    return {"what": what, "said": said, "name": name, "text": f"You said {said}. In the books: {name}."}


def test_a_note_stands_never_on_a_field_named_after_another_kind():
    supplier = _note("supplier", "Acme", "Acme Supplies")
    customer = _note("customer", "Acme", "Acme Ltd")
    rows = approvals._read_as_rows(_Lines(customer="Acme"), [supplier, customer], [])
    assert rows == [{"field": "customer", "value": "Acme Ltd", "why": "read_as",
                     "text": "You said Acme. In the books: Acme Ltd."}]
    assert approvals._read_as_rows(_Lines(customer="Acme Ltd", supplier="Acme"), [supplier], []) == [
        {"field": "supplier", "value": "Acme Supplies", "why": "read_as",
         "text": "You said Acme. In the books: Acme Supplies."}]
    assert [r["field"] for r in approvals._read_as_rows(_Lines(customer="Wayne", party="Acme"), [customer], [])] == [
        "party"]


def test_one_row_for_each_note_however_many_fields_hold_its_text():
    request = _Lines(customer="Smith & Sons", items=[{"item": "Copper", "quantity": "1"},
                                                     {"item": "Copper", "quantity": "2"}])
    rows = approvals._read_as_rows(request, [_note("item", "Copper", "Copper Wire")], [])
    assert rows == [{"field": "items.0.item", "value": "Copper Wire", "why": "read_as",
                     "text": "You said Copper. In the books: Copper Wire."}]


class _TaxAndStore(approvals.BaseModel):
    tax: str = ""
    warehouse: str = ""


def test_a_tax_note_stands_on_the_tax_field_and_a_warehouse_note_on_the_warehouse_field():
    tax = _note("tax", "VAT", "VAT Reduced")
    store = _note("warehouse", "Main", "Main Warehouse")
    assert approvals._read_as_rows(_TaxAndStore(tax="VAT"), [tax], []) == [
        {"field": "tax", "value": "VAT Reduced", "why": "read_as", "text": "You said VAT. In the books: VAT Reduced."}]
    assert approvals._read_as_rows(_TaxAndStore(warehouse="Main"), [store], []) == [
        {"field": "warehouse", "value": "Main Warehouse", "why": "read_as",
         "text": "You said Main. In the books: Main Warehouse."}]
    # a customer's note never stands on either field
    assert approvals._read_as_rows(_TaxAndStore(tax="VAT"), [_note("customer", "VAT", "VAT Traders")], []) == []
    assert approvals._read_as_rows(_TaxAndStore(warehouse="Main"), [_note("customer", "Main", "Main Street Shop")],
                                   []) == []


def _opening(customers: list[tuple[str, str]]) -> dict:
    return {"customer_lines": [{"customer": name, "amount": amount, "old_reference": f"old {index}"}
                               for index, (name, amount) in enumerate(customers, 1)]}


def test_two_opening_lines_on_one_customer_by_two_names_are_refused(engine):
    _add_customer(engine, "Smith & Sons")
    owner = door.person(engine)
    before = _postings(engine)
    for lines in ([("Smith", "600.00"), ("Smith & Sons", "400.00")],
                  [("Smith & Sons", "600.00"), ("Smith", "400.00")]):
        out = door.act(engine, "record_opening_position", _opening(lines), owner)
        assert out["kind"] != "card", out
        assert out["code"] == "duplicated_part", out
        assert out["text"].startswith(f"Smith & Sons appears twice, as {lines[0][0]} and as {lines[1][0]}; give one "
                                      "name for it on each line."), out["text"]
    assert _postings(engine) == before


@pytest.mark.parametrize("names", [("Smith", "Smith"), ("Smith & Sons", "Smith & Sons"),
                                   ("Smith & Sons", "smith & sons")])
def test_two_opening_lines_on_one_customer_by_one_name_post_as_two_old_invoices(engine, names):
    _add_customer(engine, "Smith & Sons")
    owner = door.person(engine)
    card = door.act(engine, "record_opening_position", _opening([(names[0], "600.00"), (names[1], "400.00")]),
                    owner)
    assert card["kind"] == "card", card
    noted = [row for row in card["filled_in"] if row["why"] == "read_as"]
    assert noted == ([{"field": "customer_lines.0.customer", "value": "Smith & Sons", "why": "read_as",
                       "text": "You said Smith. In the books: Smith & Sons."}] if names[0] == "Smith" else [])
    before = _postings(engine)
    posted = door.approve(engine, card["card_id"], card["digest"], owner)
    assert posted["kind"] == "posted", posted
    assert _postings(engine) == before + 1
