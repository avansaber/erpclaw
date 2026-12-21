"""An invoice or a journal that a standing disposal counts, as its proceeds or its cost, is not cancelled."""
import pytest
from sqlalchemy import select

from erpclaw_core import door, models as m
from erpclaw_core.common import company_ctx
from erpclaw_core.plugins import REGISTRY
from test_asset_register import CATEGORY, LINE, books, enable, journal, record, refusal, us_books
from test_disposal import credit_line, register

HELD = "held_by_disposal"
DAY = "2026-03-31"


@pytest.fixture
def press(books):
    """One registered asset, and an income account that an invoice or a journal can credit."""
    enable(books)
    books.play("add_asset_category", **dict(CATEGORY, gain_loss_account="4220"))
    number, _ = register(books)
    books.play("add_account", number="4230", name="Asset sales", parent="4000")
    return number


def income_invoice(book, amount="3500.00"):
    with book.engine.begin() as conn:
        conn.execute(m.account.update().where(m.account.c.number == "4100").values(account_type=None))
        conn.execute(m.account.update().where(m.account.c.number == "4230").values(account_type="income"))
    book.play("add_customer", name="Buyer")
    book.play("add_item", name="Old press", price=amount, kind="service", unit="each")
    number = book.play("create_invoice", customer="Buyer",
                       items=[{"item": "Old press", "quantity": "1"}])["data"]["number"]
    return number, credit_line(book, "sales_invoice").line_no


def income_journal(book, amount="3500.00"):
    number = journal(book, "1100", "4230", amount)
    return number, credit_line(book, "journal", "4230").line_no


def dispose(book, asset, **fields):
    book.play("dispose_asset", asset=asset, disposal_date=DAY, **(fields or {"kind": "scrap"}))


def sell(book, asset, document, line):
    dispose(book, asset, kind="sell", proceeds_document=document, proceeds_line=line)


def card(book, tool, **fields):
    """A card of its own conversation, so a later card does not set it aside."""
    out = door.act(book.engine, tool, fields, book.owner, conversation_id=tool)
    assert out["kind"] == "card", out
    return out


def reversals(book):
    with book.engine.connect() as conn:
        return conn.execute(select(m.posting.c.id).where(m.posting.c.reverses_posting_id.is_not(None))).all()


def held(book, posting_type, voucher=None):
    """What the service answers for the one posting of the type (and voucher number)."""
    query = select(m.posting.c.id).where(m.posting.c.voucher_type == posting_type)
    if voucher:
        query = query.where(m.posting.c.voucher_id == voucher)
    with book.engine.connect() as conn:
        posting_id = conn.execute(query).scalar_one()
        service = REGISTRY.services["fixed_assets.disposals_of_posting"]
        found = service.fn(company_ctx(conn), service.input_model(posting_id=posting_id))
    return {kind: found[kind] for kind in ("proceeds", "cost")}


CANCELS = {"invoice": (income_invoice, "cancel_invoice", "invoice", "sales_invoice", "cancel the invoice"),
           "journal": (income_journal, "reverse_journal", "journal", "journal", "undo the journal")}


@pytest.mark.parametrize("kind", CANCELS)
def test_a_counted_credit_is_not_cancelled_until_the_disposal_is_reversed(books, press, kind):
    make, tool, field, _, then = CANCELS[kind]
    document, line = make(books)
    sell(books, press, document, line)
    text = refusal(books, tool, HELD, **{field: document})
    assert document in text and press in text, text
    assert f"Reverse the disposal of {press} first, then {then}." in text, text
    assert reversals(books) == []
    books.play("reverse_asset_disposal", asset=press, reversal_date=DAY)
    books.play(tool, **{field: document})


@pytest.mark.parametrize("kind", CANCELS)
def test_a_cancel_card_made_before_the_disposal_is_refused_after_it(books, press, kind):
    make, tool, field, _, _ = CANCELS[kind]
    document, line = make(books)
    waiting = card(books, tool, **{field: document})
    sell(books, press, document, line)
    out = books.approve(waiting)
    assert out.get("code") == HELD and press in out["text"], out
    assert [r for r in reversals(books)] == []


@pytest.mark.parametrize("kind", CANCELS)
def test_the_service_names_the_assets_that_count_a_line_of_the_posting(books, press, kind):
    make, _, _, posting_type, _ = CANCELS[kind]
    document, line = make(books)
    voucher = document if kind == "journal" else None
    assert held(books, posting_type, voucher) == {"proceeds": [], "cost": []}
    sell(books, press, document, line)
    assert held(books, posting_type, voucher) == {"proceeds": [press], "cost": []}
    books.play("reverse_asset_disposal", asset=press, reversal_date=DAY)
    assert held(books, posting_type, voucher) == {"proceeds": [], "cost": []}


def cost_journal(book):
    """An asset whose cost a journal posted."""
    source = book.play("record_journal", date="2026-01-15", lines=[
        {"account": "1430", "debit": "1200.00"}, {"account": "1100", "credit": "1200.00"}])["data"]["number"]
    number = book.play("add_asset", category="Machinery", name="Lathe", source_document=source,
                       in_use_date="2026-01-01")["data"]["number"]
    return source, number


def test_the_cost_journal_of_a_disposed_asset_is_not_reversed(books, press):
    source, number = cost_journal(books)
    waiting = card(books, "reverse_journal", journal=source)
    dispose(books, number)
    assert held(books, "journal", source) == {"proceeds": [], "cost": [number]}
    out = books.approve(waiting)
    assert out.get("code") == HELD, out
    text = refusal(books, "reverse_journal", HELD, journal=source)
    assert source in text and number in text, text
    assert f"Reverse the disposal of {number} first, then undo the journal." in text, text
    assert len(reversals(books)) == 0
    books.play("reverse_asset_disposal", asset=number, reversal_date=DAY)
    books.play("reverse_journal", journal=source)


def test_the_cost_journal_of_a_registered_asset_is_reversed_as_before(books, press):
    source, number = cost_journal(books)
    books.play("reverse_journal", journal=source)
    assert books.read("get_asset", asset=number)["source_status"] == "reversed"


def test_a_refusal_names_every_asset_that_counts_the_journal(books, press):
    second, _ = register(books)
    books.play("add_account", number="4240", name="Other asset sales", parent="4000")
    document = books.play("record_journal", lines=[{"account": "1100", "debit": "300.00"},
                                                   {"account": "4230", "credit": "100.00"},
                                                   {"account": "4240", "credit": "200.00"}])["data"]["number"]
    sell(books, press, document, 2)
    sell(books, second, document, 3)
    text = refusal(books, "reverse_journal", HELD, journal=document)
    assert f"Reverse the disposals of {press}, {second} first, then undo the journal." in text, text


@pytest.mark.parametrize("switched", ["never on", "switched off"])
def test_books_with_the_app_off_cancel_as_before(books, switched):
    """An app that posted a disposal cannot be switched off, so these books hold none."""
    books.play("add_account", number="4230", name="Asset sales", parent="4000")
    invoice, _ = income_invoice(books)
    source = journal(books, "1430", "1100", "1200.00")
    if switched == "switched off":
        enable(books)
        books.play("add_asset_category", **CATEGORY)
        books.play("add_asset", category="Machinery", name="Lathe", source_document=source,
                   in_use_date="2026-01-01")
        books.play("switch_off_plugin", plugin="fixed_assets")
    books.play("cancel_invoice", invoice=invoice)
    books.play("reverse_journal", journal=source)
    assert len(reversals(books)) == 2


@pytest.mark.parametrize("kind", CANCELS)
def test_a_host_without_the_app_cancels_as_before(books, press, kind, monkeypatch):
    make, tool, field, _, _ = CANCELS[kind]
    document, line = make(books)
    sell(books, press, document, line)
    monkeypatch.delitem(REGISTRY.services, "fixed_assets.disposals_of_posting")
    books.play(tool, **{field: document})
    assert len(reversals(books)) == 1
