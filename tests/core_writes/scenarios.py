"""Core writes approved over real books with an existing ledger."""
from sqlalchemy import select

from erpclaw_core import models as m
from erpclaw_core.administration import ensure_owner
from erpclaw_core.common import new_id, now
from erpclaw_core.setup import _chart


def add_customer(request, engine):
    return ({"name": "Juniper Instruments", "email": "orders@juniper.example", "city": "Madison"},
            "Add Juniper Instruments, orders@juniper.example, in Madison as a customer.")


def add_supplier(request, engine):
    return ({"name": "Juniper Supplies", "email": "orders@juniper.example", "city": "Madison"},
            "Add Juniper Supplies, orders@juniper.example, in Madison as a supplier.")


def add_cash_account(request, engine):
    return ({}, "Add a cash account.")


def change_customer(request, engine):
    return {"customer": "Hooli", "city": "York"}, "Change Hooli city to York"


def change_supplier(request, engine):
    from erpclaw_core import masters
    from erpclaw_core.common import company_ctx
    with engine.begin() as conn:
        masters.create_party(company_ctx(conn), "supplier", "Copperline Metals")
    return {"supplier": "Copperline Metals", "city": "York"}, "Change Copperline Metals city to York"


def change_item(request, engine):
    return {"item": "Copper Wire", "name": "Lakeside Parts"}, "Change Copper Wire name to Lakeside Parts"


def set_up_company(request, engine):
    """A second company in the bootstrap's pending state; the demo company retains its real postings."""
    with engine.begin() as conn:
        assert conn.execute(select(m.posting.c.id)).first()
        assert conn.execute(select(m.ledger_entry.c.id)).first()
        company = new_id()
        conn.execute(m.company.insert().values(id=company, name=None, functional_currency=None,
            fiscal_year_start_month=None, date_order=None, status="pending", created_at=now()))
        _chart(conn, company)
        ensure_owner(conn, company)
    return ({"name": "Juniper Trading", "currency": "USD", "fiscal_year_start_month": 1, "date_order": "MDY", "time_zone": "UTC"},
            "Set up Juniper Trading in USD, with a January financial year and month-first dates.")


def resend_message(request, engine):
    from test_resend_message import seed_message

    oid = seed_message(engine)
    return {"message": oid}, f"Send message {oid} again"


def switch_on_plugin(request, engine):
    from erpclaw_core import plugins

    with engine.begin() as conn:
        plugins.disable_plugin(conn, "manufacturing")
    return ({"plugin": "manufacturing"}, "")


def switch_off_plugin(request, engine):
    return ({"plugin": "manufacturing"}, "")


def add_app(request, engine):
    """A checked outside app staged for its card, signed with a key made for this run."""
    import importlib.util
    from pathlib import Path

    from erpclaw_core import admission

    tmp_path = request.getfixturevalue("tmp_path")
    monkeypatch = request.getfixturevalue("monkeypatch")
    wheels_path = Path(__file__).resolve().parent.parent / "admission" / "wheels.py"
    spec = importlib.util.spec_from_file_location("admission_wheels", wheels_path)
    wheels = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(wheels)
    staged, approved, staging = tmp_path / "staged", tmp_path / "approved", tmp_path / "staging"
    for folder in (staged, approved, staging):
        folder.mkdir(parents=True, exist_ok=True)
    monkeypatch.setenv("ERPCLAW_STAGED_APPS", str(staged))
    monkeypatch.setenv("ERPCLAW_APPROVED_APPS", str(approved))
    wheel = wheels.build_wheel(tmp_path / "scenario.whl")
    statement, signature = wheels.sign_wheel(wheel, monkeypatch)
    folder, record = admission.check_signature(wheel, statement, signature,
                                               approved_apps=approved, staging_root=staging)
    card = admission.check_manifest(folder, record, timeout=120)
    candidate_id = admission.stage_candidate(folder, record, card, statement=statement,
                                             signature=signature, staged_apps=staged,
                                             trial=wheels.passed_trial(record))
    return ({"candidate_id": candidate_id}, "Add the checked outside app.")


NO_MONEY_UPDATES = {"change_item": {"item": ("name",)}, "add_item": {"item": None},
                    "set_policy_limit": {"policy_limit": None},
                    "set_earlier_books": {"earlier_books": None, "earlier_books_item": None}}
def add_item(request, engine):
    return ({"name": "Maple Dowel", "price": "12.50", "unit": "each", "kind": "service"},
            "Add Maple Dowel at 12.50 each as a service item.")


def set_policy_limit(request, engine):
    return {"amount": "500.00"}, "Set my posting limit to 500.00."


def set_earlier_books(request, engine):
    return {"earlier_books": "no"}, "Say that my earlier books did not count money on the day it came in or went out."


def consent_hosted_model(request, engine):
    from erpclaw_core.hosted_consent import route_fields

    return route_fields("muse", "muse", "muse-spark-1.3", "api.meta.ai"), ""


def _feedback_on(engine):
    """Feedback switched on by the owner's approved consent card."""
    from erpclaw_core import approvals
    from erpclaw_core.plugins import REGISTRY

    card = approvals.propose(engine, REGISTRY.contracts["consent_feedback"], {})
    done = approvals.approve(engine, card.approval_id, card.digest)
    assert done.status == "committed", done


def consent_feedback(request, engine):
    return {}, "Switch on feedback."


def give_feedback(request, engine):
    _feedback_on(engine)
    return {"answer": "The invoice card was easy to read."}, "Save my feedback: the invoice card was easy to read."


def withdraw_feedback_consent(request, engine):
    _feedback_on(engine)
    return {}, "Switch off feedback."


def withdraw_hosted_consent(request, engine):
    """A live consent for the Muse route, approved first; the card withdraws it."""
    from erpclaw_core import approvals
    from erpclaw_core.plugins import REGISTRY

    args, _ = consent_hosted_model(request, engine)
    card = approvals.propose(engine, REGISTRY.contracts["consent_hosted_model"], args)
    assert approvals.approve(engine, card.approval_id, card.digest).status == "committed"
    return {"provider": "muse", "model": "muse-spark-1.3"}, ""


NO_MONEY_SCENARIOS = {"consent_hosted_model": consent_hosted_model, "withdraw_hosted_consent": withdraw_hosted_consent,
                      "consent_feedback": consent_feedback, "give_feedback": give_feedback,
                      "withdraw_feedback_consent": withdraw_feedback_consent,
                      "change_customer": change_customer, "change_supplier": change_supplier,
                      "change_item": change_item, "add_customer": add_customer, "add_supplier": add_supplier, "add_cash_account": add_cash_account,
                      "set_up_company": set_up_company, "resend_message": resend_message,
                      "switch_on_plugin": switch_on_plugin, "switch_off_plugin": switch_off_plugin, "add_app": add_app, "add_item": add_item,
                      "set_policy_limit": set_policy_limit, "set_earlier_books": set_earlier_books}


def record_opening_position(request, engine):
    """Bank and cash figures; the caller proposes and approves the opening through the write path."""
    from erpclaw_core import approvals
    from erpclaw_core.plugins import REGISTRY

    card = approvals.propose(engine, REGISTRY.contracts["add_cash_account"], {})
    done = approvals.approve(engine, card.approval_id, card.digest)
    assert done.status == "committed", done
    return ({"bank_lines": [{"account": "1100", "amount": "1234.56"},
                            {"account": "Cash on Hand", "amount": "78.91"}]},
            "Record an opening position with 1234.56 in Bank and 78.91 in Cash on Hand.")



def _supplier_with_bill(engine, supplier: str, amount: str, day: str):
    """A supplier with one submitted home-currency bill; returns the bill's number."""
    from erpclaw_core import approvals
    from erpclaw_core.plugins import REGISTRY

    card = approvals.propose(engine, REGISTRY.contracts["add_supplier"], {"name": supplier})
    out = approvals.approve(engine, card.approval_id, card.digest)
    assert out.status == "committed", out
    card = approvals.propose(engine, REGISTRY.contracts["record_bill"],
                             {"supplier": supplier, "date": day,
                              "lines": [{"account": "Electricity", "amount": amount}]})
    out = approvals.approve(engine, card.approval_id, card.digest)
    assert out.status == "committed", out
    return out.data["number"]


def pay_supplier(request, engine):
    _supplier_with_bill(engine, "Lakeside Paper Supply", "250.00", "2026-10-16")
    return ({"supplier": "Lakeside Paper Supply", "amount": "250.00"},
            "Pay Lakeside Paper Supply 250.00.")


def reverse_supplier_payment(request, engine):
    from erpclaw_core import approvals
    from erpclaw_core.plugins import REGISTRY

    _supplier_with_bill(engine, "Lakeside Paper Supply", "250.00", "2026-10-16")
    card = approvals.propose(engine, REGISTRY.contracts["pay_supplier"],
                             {"supplier": "Lakeside Paper Supply", "amount": "250.00"})
    out = approvals.approve(engine, card.approval_id, card.digest)
    assert out.status == "committed", out
    return ({"payment": out.data["number"]},
            f"Reverse supplier payment {out.data['number']}.")


MONEY_SCENARIOS = {"record_opening_position": record_opening_position,
                   "pay_supplier": pay_supplier, "reverse_supplier_payment": reverse_supplier_payment}


def stored_opening_position(engine, out, before):
    """Read the committed posting and its ordered ledger lines independently of the card."""
    from bookdiff import changes, snapshot

    with engine.connect() as conn:
        posting = dict(conn.execute(select(m.posting).where(
            m.posting.c.operation_key == out.operation_key)).mappings().one())
        lines = [dict(row) for row in conn.execute(select(m.ledger_entry).where(
            m.ledger_entry.c.posting_id == posting["id"]).order_by(m.ledger_entry.c.line_no)).mappings()]
        accounts = {row["id"]: dict(row) for row in conn.execute(select(m.account).where(
            m.account.c.company_id == posting["company_id"])).mappings()}
    return {"posting": posting, "lines": lines, "accounts": accounts,
            "ledger": changes(before, snapshot(engine)).get("ledger_entry", {}).get("added", [])}


def opening_position_value_problems(card, texts, stored):
    """The opening card's figures and result, compared with the persisted bank and equity entries."""
    from collections import Counter
    from decimal import Decimal

    equity = "Opening balance (owner's equity)"
    posting, lines, accounts = stored["posting"], stored["lines"], stored["accounts"]
    when = posting["posting_date"]
    dated = f"{when.day} {when:%b %Y}"
    currency = lines[0]["currency"]
    amount = lambda value: f"{Decimal(str(value)):,.2f}"
    debits = [line for line in lines if Decimal(str(line["debit"]))]
    total = sum((Decimal(str(line["debit"])) for line in debits), Decimal(0))
    expected = [("Date", f"{dated} (when these books start)")]
    expected += [(accounts[line["account_id"]]["name"], f"{amount(line['debit'])} {currency}") for line in debits]
    expected += [("Total starting value", f"{amount(total)} {currency}"),
                 ("Total owed to suppliers", f"{amount(0)} {currency}"),
                 (equity, f"what the business owns minus what it owes, at the start: {amount(total)} {currency}")]
    books = []
    for line in lines:
        account = accounts[line["account_id"]]
        credit = Decimal(str(line["credit"]))
        name = equity if credit else account["name"]
        side, value = ("credit", credit) if credit else ("debit", line["debit"])
        books.append(f"{account['number']} {name}: {side} {amount(value)} {currency}")
    problems = []
    shown = [(k, v) for k, v in card["lines"] if k != "Company"]
    if shown != expected:
        problems.append(f"card lines: shown {shown}, stored {expected}")
    if Counter(card["books"]) != Counter(books):
        problems.append(f"books: shown {card['books']}, stored {books}")
    result = (f"Recorded the opening position dated {dated}: total starting value {amount(total)} {currency}, "
              f"total owed to suppliers {amount(0)} {currency}, {equity.lower()} {amount(total)} {currency}.")
    for text in texts:
        if text != result:
            problems.append(f"text: shown {text}, stored {result}")
    return problems
