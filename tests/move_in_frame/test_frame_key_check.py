"""The key check reads every row and cell of a move-in file, not only the rows its card shows.

A hit refuses the import before the card, and again at approval, with the file, the row and the column number. The
refusal never holds anything of the cell. The values here are short words, which the upload check of typed text
lets through, so the file is held and the import's own check has to stop it.
"""
from __future__ import annotations

import hashlib

import pytest
from sqlalchemy import func, select

from erpclaw_core import credentials, door
from erpclaw_core import models as m
from erpclaw_core.common import Refusal
from erpclaw_core.credentials import CREDENTIAL_REFUSED
from erpclaw_move_in import csv_file
from move_in_support import hold_csv

SECRET = "tin owl"
ASSIGNED = f"password: {SECRET}"
# Distinct names, so near-name warnings do not fill a 500-row card.
NAMES = [hashlib.sha256(str(number).encode()).hexdigest()[:16] for number in range(500)]
CUSTOMER_MAP = {"Customer": "customer", "City": "city"}
ACTIONS = ("import_movein_customers", "import_movein_suppliers", "import_movein_items", "import_movein_stock",
           "import_movein_open_invoices", "import_movein_open_bills", "import_movein_balances", "import_chart")


def _customers(bad: dict[int, str] | None = None) -> bytes:
    """500 customer rows on file lines 2 to 501; `bad` gives the city cell of a line."""
    bad = bad or {}
    return ("Customer,City\n" + "".join(f"{name},{bad.get(line, 'Austin')}\n"
                                        for line, name in enumerate(NAMES, 2))).encode()


def _import(engine, owner, file: str, column_map: dict[str, str] = CUSTOMER_MAP) -> dict:
    return door.act(engine, "import_movein_customers", {"file": file, "column_map": column_map}, owner)


def _refused(out: dict, place: str) -> None:
    assert out["kind"] == "refusal" and out["code"] == "credential_refused", out
    assert out["text"].endswith(f"{place}. {CREDENTIAL_REFUSED}"), out
    assert SECRET not in str(out)


def _parties(engine) -> int:
    with engine.connect() as conn:
        return conn.execute(select(func.count()).select_from(m.party)).scalar_one()


@pytest.mark.parametrize("line", [21, 22, 501])
def test_a_key_in_any_row_refuses_before_the_card(engine, line):
    owner = door.person(engine)
    before = _parties(engine)
    hold_csv(engine, owner["name"], "people.csv", _customers({line: ASSIGNED}))
    out = _import(engine, owner, "people.csv")
    _refused(out, f"people.csv, row {line}, column 2")
    assert NAMES[line - 2] not in str(out)
    assert _parties(engine) == before


def test_a_clean_file_of_500_rows_shows_its_first_rows_and_saves_them_all(engine):
    owner = door.person(engine)
    before = _parties(engine)
    hold_csv(engine, owner["name"], "people.csv", _customers())
    card = _import(engine, owner, "people.csv")
    assert card["kind"] == "card", card
    lines = {row["label"]: row["value"] for row in card["rows"]}
    assert [label for label in lines if label.startswith("Row ")] == [f"Row {line}" for line in range(2, 22)]
    assert [lines[f"Row {line}"] for line in range(2, 22)] == [f"{name}, Austin" for name in NAMES[:20]]
    assert (lines["Rows"], lines["More"]) == ("500 rows", "and 480 more rows")
    posted = door.approve(engine, card["card_id"], card["digest"], owner)
    assert posted["kind"] == "posted" and posted["data"]["count"] == 500, posted
    assert _parties(engine) == before + 500


def test_the_check_at_approval_reads_every_row_again(engine):
    """A newer file of the same name, with a key past the card's rows, stops the approval with its place."""
    owner = door.person(engine)
    before = _parties(engine)
    hold_csv(engine, owner["name"], "people.csv", _customers())
    card = _import(engine, owner, "people.csv")
    assert card["kind"] == "card", card
    hold_csv(engine, owner["name"], "people.csv", _customers({501: ASSIGNED}))
    out = door.approve(engine, card["card_id"], card["digest"], owner)
    assert out["kind"] == "refusal" and out["code"] == "credential_refused", out
    assert out["text"] == f"Nothing was saved: people.csv, row 501, column 2. {CREDENTIAL_REFUSED}", out
    assert SECRET not in str(out)
    assert _parties(engine) == before


@pytest.mark.parametrize("action", ACTIONS)
def test_every_kind_of_import_reads_every_cell(engine, action):
    """The hit is in the last row, past the header's columns, so no column map names it."""
    owner = door.person(engine)
    rows = "".join(f"a{number},b\n" for number in range(30))
    hold_csv(engine, owner["name"], "any.csv", f"One,Two\n{rows}c,d,{ASSIGNED}\n".encode())
    args = {"file": "any.csv"}
    if action != "import_chart":
        args["column_map"] = {"One": "name"}
    _refused(door.act(engine, action, args, owner), "any.csv, row 32, column 3")


def test_a_password_column_is_checked_also_when_the_map_leaves_it_out(engine):
    owner = door.person(engine)
    blank = "Customer,City, Password \n" + "".join(f"{name},Austin,\n" for name in NAMES[:30])
    hold_csv(engine, owner["name"], "blank.csv", blank.encode())
    assert _import(engine, owner, "blank.csv")["kind"] == "card"
    hold_csv(engine, owner["name"], "filled.csv", (blank + f"North,Austin,{SECRET}\n").encode())
    _refused(_import(engine, owner, "filled.csv"), "filled.csv, row 32, column 3")


@pytest.mark.parametrize("header, column", [(f"Customer,{ASSIGNED}", 2), (f"{ASSIGNED},{ASSIGNED}", 1)])
def test_a_key_in_the_header_row_refuses_without_repeating_it(engine, header, column):
    owner = door.person(engine)
    hold_csv(engine, owner["name"], "head.csv", f"{header}\nNorth,Austin\n".encode())
    _refused(_import(engine, owner, "head.csv", {"Customer": "customer"}), f"head.csv, row 1, column {column}")


#: The column names the change log gives, in some of the ways a file writes them.
NAMED = ("password", "Passwd", "PWD", " Secret ", "token", "Authorization", "client_secret", "client-secret",
         "clientsecret", "api_key", "API-Key", "apikey", "api_token", "api-token", "apitoken", "access_key",
         "access-key", "accesskey", "secret_access_key", "secret-access-key", "secretaccesskey", "PayPal client ID",
         "PayPal client secret", "paypal_client_id", "paypal-client-secret")
NOT_NAMED = ("API key", "client secret", "access token", "Secret key", "User password", "Login Password",
             "Password:", "Passcode")


@pytest.mark.parametrize("column", NAMED)
def test_a_value_in_a_column_of_a_named_form_is_refused(column):
    with pytest.raises(Refusal) as refused:
        csv_file.parse(f"Customer,{column}\nNorth,{SECRET}\n".encode(), "named.csv")
    assert refused.value.code == "credential_refused"
    assert str(refused.value) == f"named.csv, row 2, column 2. {CREDENTIAL_REFUSED}"


@pytest.mark.parametrize("column", NOT_NAMED)
def test_another_column_name_does_not_make_a_plain_value_a_key(column):
    parsed = csv_file.parse(f"Customer,{column}\nNorth,{SECRET}\n".encode(), "other.csv")
    assert parsed.rows[0].cells == ("North", SECRET)


def test_a_column_name_is_judged_once_not_once_for_each_cell(monkeypatch):
    seen = []
    real = credentials.check
    monkeypatch.setattr(credentials, "check", lambda value: seen.append(value) or real(value))
    csv_file.parse(("A long column name\n" + "a\n" * 30).encode(), "long.csv")
    assert (seen.count("A long column name"), seen.count("a")) == (1, 30)
    assert all(isinstance(value, str) for value in seen)


def test_a_file_name_that_holds_a_key_is_not_repeated():
    with pytest.raises(Refusal) as refused:
        credentials.refuse_cells(ASSIGNED, ["Customer"], [(2, [ASSIGNED])])
    assert str(refused.value) == f"The file, row 2, column 1. {CREDENTIAL_REFUSED}"
