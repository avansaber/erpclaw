"""Refusals, warnings and replays of the file imports of masters."""

from __future__ import annotations

import pytest
from sqlalchemy import select

from conftest import IS_SQLITE_RUN, drop_everything, empty_books
from erpclaw_core import administration as admin
from erpclaw_core import approvals, models as m, setup
from erpclaw_core import principals as pr
from erpclaw_core.common import Refusal, company_ctx
from erpclaw_core.plugins import REGISTRY, load_plugins

TWICE_CSV = "Customer\nAcme Corporation\nHooli\nacme corporation\n"
TWICE_MAP = {"Customer": "customer"}


@pytest.fixture
def books():
    load_plugins()
    eng = empty_books()
    try:
        setup.create_company(eng, "Acme Test Co")
        yield eng
    finally:
        drop_everything(eng)
        eng.dispose()


def _hold(eng, name, text, person="owner"):
    from move_in_support import hold_as_csv, hold_csv

    data = text.encode("utf-8")
    first = data.decode("utf-8-sig").splitlines()[0] if data else ""
    if "," in first or "\t" in first:
        hold_csv(eng, person, name, data)
    else:
        hold_as_csv(eng, person, name, data)


def _run(eng, action, fields):
    contract = REGISTRY.contracts[action]
    with eng.connect() as conn:
        return contract.run(company_ctx(conn), contract.input_model.model_validate(fields))


def _refuses(eng, action, fields):
    contract = REGISTRY.contracts[action]
    with pytest.raises(Refusal) as caught:
        approvals.propose(eng, contract, fields)
    return caught.value


def test_same_name_twice_in_file_refuses_and_stores_nothing(books):
    _hold(books, "customers.csv", TWICE_CSV)
    refused = _refuses(books, "import_movein_customers",
                       {"file": "customers.csv", "source": "spreadsheet",
                        "column_map": TWICE_MAP})
    assert refused.code == "party_twice"
    assert "Row 4" in refused.message
    assert "acme corporation" in refused.message
    assert _run(books, "list_customers", {}).data["count"] == 0
    assert _run(books, "movein_status", {}).data == {"batches": [], "signoff": None}


def test_blank_lines_keep_row_numbers(books):
    _hold(books, "blanks.csv", "Customer\nAcme Corporation\n\nHooli\nacme corporation\n")
    refused = _refuses(books, "import_movein_customers",
                       {"file": "blanks.csv", "source": "spreadsheet",
                        "column_map": TWICE_MAP})
    assert refused.code == "party_twice"
    assert "Row 5" in refused.message


def test_bad_email_names_its_row(books):
    _hold(books, "bad-email.csv", "Customer,Email\nAcme,not-an-email\n")
    refused = _refuses(books, "import_movein_customers",
                       {"file": "bad-email.csv", "source": "spreadsheet",
                        "column_map": {"Customer": "customer", "Email": "email"}})
    assert refused.code == "import_row"
    assert refused.message == "Row 2: an email address is like name@example.com."


def test_name_in_books_refuses(books):
    with books.begin() as conn:
        from erpclaw_core import masters

        masters.create_party(company_ctx(conn), "customer", "Acme Corporation")
    _hold(books, "known.csv", "Customer\nAcme Corporation\n")
    refused = _refuses(books, "import_movein_customers",
                       {"file": "known.csv", "source": "spreadsheet",
                        "column_map": TWICE_MAP})
    assert refused.code == "import_row"
    assert refused.message == "Row 2: Acme Corporation is already a customer."


def test_old_id_twice_in_file_refuses(books):
    _hold(books, "olds.csv", "Customer,Old ID\nAcme Corporation,C-001\nHooli,C-001\n")
    refused = _refuses(books, "import_movein_customers",
                       {"file": "olds.csv", "source": "spreadsheet",
                        "column_map": {"Customer": "customer", "Old ID": "old_id"}})
    assert refused.code == "import_row"
    assert refused.message == "Row 3: old id C-001 already names Acme Corporation."


def test_old_id_already_in_books_refuses(books):
    _hold(books, "first.csv", "Customer,Old ID\nAcme Corporation,C-001\n")
    contract = REGISTRY.contracts["import_movein_customers"]
    card = approvals.propose(books, contract, {"file": "first.csv", "source": "spreadsheet",
                                               "column_map": {"Customer": "customer",
                                                             "Old ID": "old_id"}})
    out = approvals.approve(books, card.approval_id, card.digest)
    assert out.status == "committed"
    _hold(books, "second.csv", "Customer,Old ID\nHooli,C-001\n")
    refused = _refuses(books, "import_movein_customers",
                       {"file": "second.csv", "source": "spreadsheet",
                        "column_map": {"Customer": "customer", "Old ID": "old_id"}})
    assert refused.code == "import_row"
    assert refused.message == "Row 2: old id C-001 already names Acme Corporation."


def test_same_name_twice_in_one_file_refuses_in_exact_words(books):
    _hold(books, "twice-words.csv", "Customer\nAcme Corporation\nHooli\nacme corporation\n")
    refused = _refuses(books, "import_movein_customers",
                       {"file": "twice-words.csv", "source": "spreadsheet",
                        "column_map": TWICE_MAP})
    assert refused.code == "party_twice"
    assert refused.message == "Row 4: acme corporation appears twice in this file."


def test_name_near_an_earlier_row_of_the_same_file_warns_in_exact_words(books):
    _hold(books, "near-rows.csv", "Customer\nHooli North\nHooli North East\n")
    contract = REGISTRY.contracts["import_movein_customers"]
    card = approvals.propose(books, contract, {"file": "near-rows.csv", "source": "spreadsheet",
                                               "column_map": TWICE_MAP})
    assert card.status == "card", (card.status, card.text)
    assert card.card["warnings"] == [
        "Row 3: Hooli North is already a customer; this adds Hooli North East as another one."]
    out = approvals.approve(books, card.approval_id, card.digest)
    assert out.status == "committed", (out.status, out.text)
    assert _run(books, "list_customers", {}).data["count"] == 2


def test_near_name_warns_and_imports(books):
    with books.begin() as conn:
        from erpclaw_core import masters

        masters.create_party(company_ctx(conn), "customer", "Hooli North")
    _hold(books, "near.csv", "Customer\nHooli North East\n")
    contract = REGISTRY.contracts["import_movein_customers"]
    card = approvals.propose(books, contract, {"file": "near.csv", "source": "spreadsheet",
                                               "column_map": TWICE_MAP})
    assert card.status == "card", (card.status, card.text)
    assert ("Row 2: Hooli North is already a customer; "
            "this adds Hooli North East as another one.") in card.card["warnings"]
    out = approvals.approve(books, card.approval_id, card.digest)
    assert out.status == "committed", (out.status, out.text)
    assert _run(books, "list_customers", {}).data["count"] == 2


def test_second_import_of_same_file_refuses(books):
    _hold(books, "once.csv", "Customer\nAcme\n")
    contract = REGISTRY.contracts["import_movein_customers"]
    card = approvals.propose(books, contract, {"file": "once.csv", "source": "spreadsheet",
                                               "column_map": TWICE_MAP})
    out = approvals.approve(books, card.approval_id, card.digest)
    assert out.status == "committed"
    refused = _refuses(books, "import_movein_customers",
                       {"file": "once.csv", "source": "spreadsheet", "column_map": TWICE_MAP})
    assert refused.code == "file_already_imported"
    assert refused.message == "once.csv was already imported as batch 1."
    assert len(_run(books, "movein_status", {}).data["batches"]) == 1


def test_map_with_unknown_column_refuses(books):
    _hold(books, "map.csv", "Customer,Email\nAcme,a@x.example\n")
    refused = _refuses(books, "import_movein_customers",
                       {"file": "map.csv", "source": "spreadsheet",
                        "column_map": {"Customer": "customer", "Nope": "email"}})
    assert refused.code == "import_map_unknown"
    assert "Nope" in refused.message


def test_blank_file_refuses(books):
    _hold(books, "blank.csv", "Customer\n")
    refused = _refuses(books, "import_movein_customers",
                       {"file": "blank.csv", "source": "spreadsheet", "column_map": TWICE_MAP})
    assert refused.code == "import_blank_file"


def test_a_row_the_card_shows_holding_a_password_refuses(books):
    """A customer file whose second row holds a password in its City column is refused with the key refusal before
    any card, and no customer is stored. The password is short words, which the upload check lets through."""
    _hold(books, "keys.csv", "Customer,City\nAcme Corporation,Austin\nHooli,password: red fox\n")
    refused = _refuses(books, "import_movein_customers",
                       {"file": "keys.csv", "source": "spreadsheet",
                        "column_map": {"Customer": "customer", "City": "city"}})
    assert refused.code == "credential_refused"
    assert _run(books, "list_customers", {}).data["count"] == 0


def _person(eng, name):
    with eng.begin() as conn:
        ctx = company_ctx(conn)
        if IS_SQLITE_RUN:  # file books refuse a second person at creation; seed the row as setup
            from erpclaw_core.common import new_id, now

            pid = new_id()
            conn.execute(m.principal.insert().values(
                id=pid, name=name, kind="person", disabled=False, grants_version=1,
                token_sha256=None, created_at=now()))
            for perm in ("view", "draft", "approve", "post"):
                conn.execute(m.principal_grant.insert().values(
                    principal_id=pid, company_id=ctx.company_id, permission=perm))
            return pr.by_id(conn, pid)
        token = admin.add_principal(conn, name, ["view", "draft", "approve", "post"],
                                    [ctx.company_id])
        return pr.authenticate(conn, token)


def test_second_person_approves_preparers_file(books):
    preparer = _person(books, "Preparer")
    approver = _person(books, "Approver")
    _hold(books, "shared.csv", "Customer\nAcme\n", person="Preparer")
    contract = REGISTRY.contracts["import_movein_customers"]
    card = approvals.propose(books, contract, {"file": "shared.csv", "source": "spreadsheet",
                                               "column_map": TWICE_MAP}, principal=preparer)
    assert card.status == "card", (card.status, card.text)
    out = approvals.approve(books, card.approval_id, card.digest, principal=approver)
    assert out.status == "committed", (out.status, out.text)
    assert out.data == {"batch": 1, "count": 1}
    assert _run(books, "list_customers", {}).data["count"] == 1


def test_supplier_twice_and_old_id_refusals(books):
    _hold(books, "sup-twice.csv", "Supplier\nAcme\nacme\n")
    refused = _refuses(books, "import_movein_suppliers",
                       {"file": "sup-twice.csv", "source": "spreadsheet",
                        "column_map": {"Supplier": "supplier"}})
    assert refused.code == "party_twice"
    assert "Row 3" in refused.message
    _hold(books, "sup-mail.csv", "Supplier,Email\nAcme,bad\n")
    refused = _refuses(books, "import_movein_suppliers",
                       {"file": "sup-mail.csv", "source": "spreadsheet",
                        "column_map": {"Supplier": "supplier", "Email": "email"}})
    assert refused.code == "import_row"
    assert "Row 2" in refused.message
