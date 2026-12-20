"""The small apps share their approval tokens and voucher-number models."""
from __future__ import annotations

import ast
import hashlib
from datetime import date
from decimal import Decimal
from pathlib import Path

from sqlalchemy import select

from erpclaw_bank import statements
from erpclaw_bank import tables as bank
from erpclaw_core import door
from erpclaw_core import models as m

ROOT = Path(__file__).resolve().parents[2]
APPS = ("bank", "bank-feeds", "chart", "expenses", "journal", "transfer")
VOUCHER_MODELS = {"VoucherPair", "VoucherNumbersIn", "VoucherNumber", "VoucherPosting", "VoucherNumbersOut"}


def test_no_token_or_number_model_copies_in_the_small_apps():
    """Test 1. Each token builder and voucher-number model has one home."""
    copies = []
    for app in APPS:
        source = ROOT / "plugins" / f"erpclaw-{app}" / "src"
        for path in sorted(source.rglob("*.py")):
            tree = ast.parse(path.read_text(encoding="utf-8"))
            for node in ast.walk(tree):
                if ((isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name == "_token")
                        or (isinstance(node, ast.ClassDef) and node.name in VOUCHER_MODELS)):
                    copies.append(f"{path.relative_to(ROOT)}:{node.lineno} {node.name}")
    assert not copies, "Local token builders or voucher-number models remain:\n" + "\n".join(copies)


def test_a_bank_account_name_matching_a_sibling_group_is_refused_before_approval(base_books):
    owner = door.person(base_books)
    group = door.act(base_books, "add_account", {
        "name": "Reserves", "parent": "1000", "number": "1050", "is_group": True,
    }, owner)
    assert group["kind"] == "card", group
    added = door.approve(base_books, group["card_id"], group["digest"], owner)
    assert added["kind"] == "posted", added

    refused = door.act(base_books, "add_bank_account", {"name": "Reserves"}, owner)
    assert refused["kind"] == "refusal", refused
    assert refused["code"] == "account_exists"
    assert refused["text"] == "Reserves already exists under 1000 Assets."
    with base_books.connect() as conn:
        assert conn.execute(select(m.account.c.number).where(
            m.account.c.name == "Reserves")).scalars().one() == "1050"
        assert conn.execute(select(bank.detail.c.id)).first() is None


def test_a_bank_card_token_survives_the_builder(base_books, monkeypatch):
    """Test 2. A card prepared with the old builder approves once with the same token."""
    owner = door.person(base_books)
    account = door.act(base_books, "add_bank_account", {"name": "Rainy Day Savings"}, owner)
    assert account["kind"] == "card", account
    added = door.approve(base_books, account["card_id"], account["digest"], owner)
    assert added["kind"] == "posted", added
    number = added["data"]["number"]
    content = (ROOT / "tests" / "bank" / "fixtures" / "sample.csv").read_text(encoding="utf-8").strip()
    with base_books.connect() as conn:
        account_id = conn.execute(select(m.account.c.id).where(m.account.c.number == number)).scalar_one()

    # The original preview's inputs for this file, independent of what the current preview passes.
    old_parts = (
        account_id, "january.csv", "csv", hashlib.sha256(content.encode()).hexdigest(), "2026-01-31",
        Decimal("8.00"), 3, None, None, 0, "%Y-%m-%d", "read_from_file",
        [
            (1, "2026-01-05", Decimal("270.00"), "Bright Dental payment", None, "PAY-7", "{}", None),
            (2, "2026-01-12", Decimal("-250.00"), "City Power bill", None, "SPAY-1", "{}", None),
            (3, "2026-01-31", Decimal("-12.00"), "Monthly fee", None, "FEE-JAN", "{}", None),
        ],
        [], [], [],
    )
    old_token = hashlib.sha256("|".join(map(str, old_parts)).encode()).hexdigest()

    builder_name = "state_token" if hasattr(statements, "state_token") else "_token"
    builder = getattr(statements, builder_name)
    checked = []

    def current_builder(*parts):
        value = builder(*parts)
        checked.append(value)
        return value

    with monkeypatch.context() as patch:
        patch.setattr(statements, builder_name, lambda *_parts: old_token)
        card = door.act(base_books, "import_statement",
                        {"account": number, "file_name": "january.csv", "content": content}, owner)
    assert card["kind"] == "card", card
    assert next(row["value"] for row in card["rows"] if row["label"] == "Total") == "8.00 USD"

    monkeypatch.setattr(statements, builder_name, current_builder)
    posted = door.approve(base_books, card["card_id"], card["digest"], owner)
    assert posted["kind"] == "posted", posted
    assert set(checked) == {old_token}
    assert posted["data"] == {"name": "january.csv", "lines": 3, "total": "8.00"}
    assert posted["ledger"] == []
    repeated = door.approve(base_books, card["card_id"], card["digest"], owner)
    assert repeated == posted

    with base_books.connect() as conn:
        statement = conn.execute(select(bank.statement)).mappings().one()
        assert statement["status"] == "draft"
        assert statement["line_count"] == 3
        assert statement["total_amount"] == Decimal("8.00")
        lines = conn.execute(select(
            bank.statement_line.c.statement_id, bank.statement_line.c.line_date,
            bank.statement_line.c.amount, bank.statement_line.c.description,
            bank.statement_line.c.reference,
        ).order_by(bank.statement_line.c.line_no)).all()
        assert lines == [
            (statement["id"], date(2026, 1, 5), Decimal("270.00"), "Bright Dental payment", "PAY-7"),
            (statement["id"], date(2026, 1, 12), Decimal("-250.00"), "City Power bill", "SPAY-1"),
            (statement["id"], date(2026, 1, 31), Decimal("-12.00"), "Monthly fee", "FEE-JAN"),
        ]
        assert conn.execute(select(m.posting.c.id)).first() is None
        assert conn.execute(select(m.audit_log.c.document_id).where(
            m.audit_log.c.action == "import_statement")).scalars().one() == statement["id"]
