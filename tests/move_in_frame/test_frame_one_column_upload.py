"""A one-column customers file goes through the real upload hold and is read by the move-in frame.

The hold keeps a `.csv` file of one column as CSV, so its header reads as one column and the customers import
takes it, with no helper that writes the hold's row directly. An empty file never reaches the hold."""
from __future__ import annotations

import pytest

from conftest import drop_everything, empty_books
from erpclaw_core import approvals, setup, uploads
from erpclaw_core.common import Refusal, company_ctx
from erpclaw_core.plugins import REGISTRY, load_plugins

from erpclaw_move_in import reads
from erpclaw_move_in.reads import MoveinFileHeader

TWICE = b"Customer\nAcme Corporation\nHooli\nacme corporation\n"
TWO = b"Customer\nAcme Corporation\nHooli\n"
CUSTOMER_MAP = {"Customer": "customer"}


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


def _hold(eng, name, data):
    with eng.begin() as conn:
        return uploads.hold(company_ctx(conn), "owner", name, data)


def _run(eng, action, fields):
    contract = REGISTRY.contracts[action]
    with eng.connect() as conn:
        return contract.run(company_ctx(conn), contract.input_model.model_validate(fields))


def test_the_header_of_a_held_one_column_file_reads_one_column(books):
    assert _hold(books, "customers.csv", TWICE)["media_type"] == "text/csv"
    with books.connect() as conn:
        result = reads.run_movein_file_header(company_ctx(conn), MoveinFileHeader(file="customers.csv"))
    assert result.data == {"file": "customers.csv", "header": ["Customer"], "columns": 1}


def test_the_import_reads_a_held_one_column_file_to_its_rows(books):
    _hold(books, "customers.csv", TWICE)
    with pytest.raises(Refusal) as caught:
        approvals.propose(books, REGISTRY.contracts["import_movein_customers"],
                          {"file": "customers.csv", "source": "spreadsheet", "column_map": CUSTOMER_MAP})
    assert caught.value.code == "party_twice"
    assert "Row 4" in caught.value.message and "acme corporation" in caught.value.message
    assert _run(books, "list_customers", {}).data["count"] == 0


def test_a_held_one_column_file_of_two_customers_is_imported(books):
    _hold(books, "two.csv", TWO)
    card = approvals.propose(books, REGISTRY.contracts["import_movein_customers"],
                             {"file": "two.csv", "source": "spreadsheet", "column_map": CUSTOMER_MAP})
    assert card.status == "card", (card.status, card.text)
    out = approvals.approve(books, card.approval_id, card.digest)
    assert out.status == "committed", (out.status, out.text)
    assert out.data == {"batch": 1, "count": 2}
    assert _run(books, "list_customers", {}).data["count"] == 2


def test_an_empty_customers_file_is_refused_at_the_hold(books):
    with pytest.raises(Refusal) as caught:
        _hold(books, "customers.csv", b"")
    assert caught.value.code == "file_empty" and caught.value.message == "The file is empty."
    with books.connect() as conn:
        assert uploads.held(company_ctx(conn), "owner") == []
