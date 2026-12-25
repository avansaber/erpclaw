"""Names resolve by the fit rule: each sent word is a word of the name. One
fit is used, with a note when the sent text is not the name; several ask with
every fit as a choice; a similar name asks; none is one sentence with no
choices (warehouses and accounts carry the given rows as choices)."""
import sys

import pytest

sys.path.insert(0, "tests")
from bookdiff import changes, snapshot

from erpclaw_core import approvals, door
from erpclaw_core.common import Refusal, company_ctx
from erpclaw_core import masters
from erpclaw_core.masters import _match, find_customer, find_item
from erpclaw_core.plugins import REGISTRY


def resolve(engine, fn, said):
    with engine.connect() as conn:
        return fn(company_ctx(conn), said)["name"]


def refused(engine, fn, said) -> Refusal:
    with engine.connect() as conn, pytest.raises(Refusal) as e:
        fn(company_ctx(conn), said)
    return e.value


def add_hooli_labs(engine):
    with engine.begin() as conn:
        masters.create_party(company_ctx(conn), "customer", "Hooli Labs")


def test_hooly_with_two_hoolis_is_ambiguous_with_both(engine):
    add_hooli_labs(engine)
    r = refused(engine, find_customer, "hooly")
    assert r.code == "customer_ambiguous"
    assert r.options == ["Hooli", "Hooli Labs"]
    assert r.data["field"] == "customer"
    assert [(c["label"], c["ref"]) for c in r.data["choices"]] == [
        ("Hooli", "Hooli"), ("Hooli Labs", "Hooli Labs")]
    assert "Hooli Labs" in r.message


def test_hooly_with_one_hooli_asks_about_hooli(engine):
    r = refused(engine, find_customer, "hooly")
    assert r.code == "customer_ambiguous"
    assert r.options == ["Hooli"]
    assert r.message == ("There is no customer called hooly. A similar name is in the books: Hooli. Ask the person "
                         "which one. Do not choose for them. If it is a new one, add hooly first.")


def test_part_of_a_name_fitting_one_record_finds_it(engine):
    assert resolve(engine, find_customer, "Wayne") == "Wayne Enterprises"
    add_hooli_labs(engine)
    assert resolve(engine, find_customer, "labs") == "Hooli Labs"


def test_name_fitting_nothing_is_unknown_with_no_choices(engine):
    r = refused(engine, find_customer, "Initrode")
    assert r.code == "customer_unknown" and r.options == []
    assert r.message == "I can't find a customer called 'Initrode'."
    assert r.data == {}


def test_circuit_boards_finds_circuit_board(engine):
    assert resolve(engine, find_item, "Circuit Boards") == "Circuit Board"


def test_warehouse_and_account_unknown_carry_the_given_rows_as_choices():
    whs = [{"name": "Main Warehouse"}, {"name": "Shop Warehouse"}]
    with pytest.raises(Refusal) as e:
        _match(whs, "Nowhere", "warehouse")
    assert e.value.code == "warehouse_unknown"
    assert e.value.message == "I can't find a warehouse called 'Nowhere'."
    assert e.value.options == ["Main Warehouse", "Shop Warehouse"]
    assert e.value.data["field"] == "warehouse"
    assert [c["ref"] for c in e.value.data["choices"]] == ["Main Warehouse", "Shop Warehouse"]
    accs = [{"name": "Bank"}, {"name": "Cash on Hand"}]
    with pytest.raises(Refusal) as e:
        _match(accs, "Savings", "account")
    assert e.value.code == "account_unknown" and e.value.data["field"] == "account"
    assert [c["label"] for c in e.value.data["choices"]] == ["Bank", "Cash on Hand"]


def test_ambiguous_names_reach_the_door_with_both_labels(engine):
    add_hooli_labs(engine)
    out = door.act(engine, "change_customer", {"customer": "hooly", "city": "York"},
                   door.person(engine))
    assert out["kind"] == "refusal" and out["code"] == "customer_ambiguous"
    assert sorted(c["label"] for c in out["choices"]) == ["Hooli", "Hooli Labs"]
    assert out["choices"][0]["fields"] == {"customer": out["choices"][0]["label"]}


def test_part_of_a_name_is_noted_on_the_card_and_writes_only_approval(engine):
    before = snapshot(engine)
    card = approvals.propose(engine, REGISTRY.contracts["change_customer"],
                             {"customer": "Wayne", "city": "York"})
    assert card.status == "card", (card.status, card.text)
    assert ["Customer", "Wayne Enterprises"] in card.card["lines"]
    assert card.card.get("filled_in", []) == [
        {"field": "customer", "value": "Wayne Enterprises", "why": "read_as",
         "text": "You said Wayne. In the books: Wayne Enterprises."}]
    diff = changes(before, snapshot(engine))
    assert set(diff) == {"approval"}, diff
    out = approvals.approve(engine, card.approval_id, card.digest)
    assert out.status == "committed", (out.status, out.text)


def test_tool_schema_still_shows_name_fields():
    schemas = {n: REGISTRY.contracts[n].tool_schema()["function"]["parameters"] for n in (
        "change_customer", "change_supplier", "change_item", "pay_supplier",
        "reverse_supplier_payment", "add_item")}
    assert "customer" in schemas["change_customer"]["properties"]
    assert "supplier" in schemas["change_supplier"]["properties"]
    assert "item" in schemas["change_item"]["properties"]
    assert "supplier" in schemas["pay_supplier"]["properties"]
    assert schemas["pay_supplier"]["properties"]["amount"]["type"] == "string"
    assert "payment" in schemas["reverse_supplier_payment"]["properties"]
    assert schemas["add_item"]["properties"]["price"]["type"] == "string"
