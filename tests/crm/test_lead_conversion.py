"""Customer conversion through the books door."""
from datetime import date

import pytest
from sqlalchemy import func, select

from erpclaw_core import db, door, models, setup

from conftest import empty_books

TODAY = date(2026, 11, 17)


class Books:
    def __init__(self, engine):
        self.engine = engine
        self.owner = door.person(engine)

    def act(self, action, **fields):
        return door.act(self.engine, action, fields, self.owner)

    def card(self, action, **fields):
        card = self.act(action, **fields)
        assert card["kind"] == "card", card
        return card

    def approve(self, card):
        return door.approve(self.engine, card["card_id"], card["digest"], self.owner)

    def save(self, action, **fields):
        result = self.approve(self.card(action, **fields))
        assert result["kind"] == "posted", result
        assert result["ledger"] == []
        return result["data"]

    def read(self, action, **fields):
        answer = self.act(action, **fields)
        assert answer["kind"] == "read", answer
        return answer["data"]

    def refuse(self, action, code, words=None, **fields):
        answer = self.act(action, **fields)
        assert (answer["kind"], answer.get("code")) == ("refusal", code), answer
        if words is not None:
            assert answer["text"] == words
        return answer

    def switch_on_crm(self):
        self.save("switch_on_plugin", plugin="crm")

    def count(self, table):
        with self.engine.connect() as conn:
            return conn.scalar(select(func.count()).select_from(table))


@pytest.fixture
def books_off(monkeypatch):
    monkeypatch.setenv("ERPCLAW_TODAY", TODAY.isoformat())
    engine = empty_books()
    try:
        setup.create_own_books(engine)
        db.mark_demo(engine, db.EVAL_MARK)
        books = Books(engine)
        books.save("set_up_company", name="Stark Manufacturing", currency="USD", fiscal_year_start_month=1,
                   date_order="MDY", time_zone="UTC", books_start="2025-01-01")
        yield books
    finally:
        engine.dispose()


@pytest.fixture
def books(engine, monkeypatch):
    monkeypatch.setenv("ERPCLAW_TODAY", TODAY.isoformat())
    return Books(engine)


@pytest.fixture
def hooli_labs(books):
    books.save("add_customer", name="Hooli Labs")


def test_lead_becomes_a_customer(books, monkeypatch):
    """Lead 1. Approve once, read the customer and lead, and replay the original approval."""
    before = books.count(models.posting)
    invalid = books.act("add_lead", name="Invalid", email="bad")
    assert invalid["kind"] == "refusal"
    assert "an email address is like name@example.com" in invalid["text"]
    assert books.act("add_lead", name="  ")["kind"] == "refusal"

    lead = books.save("add_lead", name="Bella", company="Bright Dental", email="office@bright.example",
                      city="Leeds", phone="123", note="Called on Monday")["number"]
    assert books.read("list_leads", status="open", name="bell")["rows"][0]["number"] == lead
    card = books.card("convert_lead", lead=lead[-5:])
    rows = {row["label"]: row["value"] for row in card["rows"]}
    assert (rows["Customer"], rows["Email"], rows["City"]) == ("Bright Dental", "office@bright.example", "Leeds")
    result = books.approve(card)
    assert result["kind"] == "posted", result
    assert books.approve(card)["data"] == result["data"]
    assert books.read("list_customers", name_filter="Bright Dental")["count"] == 1
    saved = books.read("get_lead", lead=lead)
    assert (saved["status"], saved["customer_id"], saved["customer"], saved["closed_on"]) == (
        "converted", result["data"]["customer_id"], "Bright Dental", TODAY.isoformat())
    assert saved["phone"] == "123"
    assert books.count(models.posting) == before
    for action in ("convert_lead", "close_lead"):
        books.refuse(action, "crm_already_converted", f"Lead {lead} is already converted to Bright Dental.", lead=lead)

    monkeypatch.setenv("ERPCLAW_TODAY", "2025-11-17")
    older = books.save("add_lead", name="Silver Clinic")["number"]
    ambiguous = books.refuse("get_lead", "crm_number_ambiguous", lead=lead[-5:])
    assert {choice["label"] for choice in ambiguous["choices"]} == {lead, older}
    assert books.read("get_lead", lead=lead)["status"] == "converted"


def test_a_near_name_is_shown_on_the_card(books, hooli_labs):
    """Lead 2. An explicit approval can create a separate customer with a near name."""
    lead = books.save("add_lead", name="Hooli Lab")["number"]
    with books.engine.connect() as conn:
        existing = conn.scalar(select(models.party.c.id).where(models.party.c.name == "Hooli Labs"))
    card = books.card("convert_lead", lead=lead)
    assert "Hooli Labs is already a customer; this adds Hooli Lab as another one." in card["warnings"]
    out = books.approve(card)
    assert out["kind"] == "posted", out
    assert out["data"]["customer_id"] != existing
    assert books.read("get_lead", lead=lead)["customer_id"] == out["data"]["customer_id"]


def test_the_same_name_refused(books, hooli_labs):
    """Lead 3. The normalised exact name cannot make a second customer."""
    lead = books.save("add_lead", name="hooli labs")["number"]
    parties = books.count(models.party)
    books.refuse("convert_lead", "customer_exists", "Hooli Labs is already a customer.", lead=lead)
    assert books.read("get_lead", lead=lead)["status"] == "open"
    assert books.count(models.party) == parties


def test_a_lost_lead_cannot_be_converted(books):
    """Lead 4. A closed lead keeps its note and cannot be converted or closed again."""
    parties = books.count(models.party)
    lead = books.save("add_lead", name="Rose Clinic")["number"]
    card = books.card("close_lead", lead=lead, note="no answer")
    assert books.approve(card)["kind"] == "posted"
    closed, = books.read("list_leads", status="lost")["rows"]
    saved = books.read("get_lead", lead=closed["number"])
    assert (saved["note"], saved["closed_on"]) == ("no answer", TODAY.isoformat())
    for action in ("convert_lead", "close_lead"):
        books.refuse(action, "crm_lead_lost", f"Lead {lead} is lost; it is closed.", lead=lead)
    books.refuse("get_lead", "crm_unknown_lead", "There is no lead 99999.", lead="99999")
    assert books.count(models.party) == parties


def test_a_near_name_added_after_the_card_comes_back(books):
    """Lead 5. A new near match replaces an earlier approval card."""
    # Give the original Hooli customer a different name to start without a near match.
    books.save("change_customer", customer="Hooli", name="Maple Studio")
    lead = books.save("add_lead", name="Hooli Lab")["number"]
    card = books.card("convert_lead", lead=lead)
    assert not card["warnings"]
    books.save("add_customer", name="Hooli Labs")
    parties = books.count(models.party)
    fresh = books.approve(card)
    assert fresh["kind"] == "card", fresh
    assert "Hooli Labs is already a customer; this adds Hooli Lab as another one." in fresh["warnings"]
    assert books.count(models.party) == parties
    assert books.approve(fresh)["kind"] == "posted"
    assert books.count(models.party) == parties + 1
