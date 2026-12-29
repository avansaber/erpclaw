"""Sales, their payments and their stock movements at the counter."""
from decimal import Decimal
from pathlib import Path
import ast
import pytest

from sqlalchemy import func, select

from erpclaw_core import models
from erpclaw_sales import tables as sales
from tests.pos.scenarios import Counter, TILL


def book_counts(engine):
    from erpclaw_pos import tables as pos
    from erpclaw_stock import tables as stock

    with engine.connect() as conn:
        return [conn.scalar(select(func.count()).select_from(table))
                for table in (pos.sale, pos.tender, models.posting, sales.invoice, sales.payment, stock.entry)]


@pytest.mark.parametrize("with_goods", [True, False], ids=["goods", "service"])
def test_cash_sale_one_invoice_one_issue(engine, with_goods):
    """1 and 7. The till warehouse supplies one invoice and one stock issue."""
    c = Counter(engine).start(with_goods=with_goods)
    before = book_counts(engine)
    card = c.sale() if with_goods else c.sale(lines=[dict(item="Gift Wrap", quantity="3", rate="10.00")])
    posted = c.approve(card)
    sale = posted["data"]
    assert [p["voucher_type"] for p in posted["ledger"]] == ["sales_invoice", "sales_payment"]
    legs = [leg for posting in posted["ledger"] for leg in posting["lines"]]
    assert [(r["side"], r["amount"]) for r in legs if r["account"] == "5100"] == (
        [("debit", "12.00")] if with_goods else [])
    for card_leg, leg in zip(card["books"], legs, strict=True):
        assert card_leg["text"] == f"{leg['side'].capitalize()} {leg['account']} {leg['name']} {leg['amount']} USD"
    assert {r["value"] for r in card["rows"] if r["label"] == "Tax"} == {"Sales Tax on 30.00 = 2.40"}
    assert (sale["total"], sale["cash_due"], sale["change"]) == ("32.40", "32.40", "7.60")
    after = book_counts(engine)
    assert [end - start for start, end in zip(before, after)] == [1, 1, 2, 1, 1, int(with_goods)]
    assert [(t["account"], t["amount"]) for t in sale["tenders"]] == [("1010", "32.40")]
    assert c.sales()[0]["number"] == sale["number"]
    detail = c.read("get_counter_sale", sale=sale["number"])
    assert detail["invoice"] == sale["invoice"] and detail["rounding"] == "0.00"
    with engine.connect() as conn:
        inv = conn.execute(select(sales.invoice).where(sales.invoice.c.number == sale["invoice"])).mappings().one()
        assert inv["status"] == "paid" and Decimal(inv["outstanding"]) == 0
    if not with_goods:
        return
    from erpclaw_stock import service
    from erpclaw_core.common import company_ctx
    with engine.connect() as conn:
        ctx = company_ctx(conn)
        mug = conn.scalar(select(models.item.c.id).where(models.item.c.name == "Mug"))
        balances = {w["name"]: service.on_hand(ctx, mug, w["id"]) for w in service.warehouses(ctx)}
        assert balances["Shop Front"][0] == 17 and balances["Main"][0] == 5


@pytest.mark.parametrize("stock_basket", [False, True], ids=["service", "goods"])
def test_rounding_posts_once_beside_the_invoice(engine, stock_basket):
    """2. Rounding, change and replay leave the invoice at its exact total."""
    c = Counter(engine).start(with_goods=stock_basket)
    for rate, due, rounding in (("12.96", "12.95", "-0.01"), ("12.98", "13.00", "0.02")):
        lines = [dict(item="Gift Wrap", quantity="1", rate=rate, taxes=[])]
        if stock_basket and rate == "12.96":
            lines = [dict(item="Mug", quantity="1"), dict(item="Gift Wrap", quantity="1")]
        card = c.sale(lines=lines)
        posted = c.approve(card)
        sale = posted["data"]
        rounded, = [p for p in posted["ledger"] if p["voucher_type"] == "pos_rounding"]
        accounts = ["6511", "1010"] if rounding.startswith("-") else ["1010", "4210"]
        assert [(r["account"], r["side"], r["amount"]) for r in rounded["lines"]] == [
            (accounts[0], "debit", rounding.lstrip("-")), (accounts[1], "credit", rounding.lstrip("-"))]
        assert c.act("recategorize_transaction", voucher=sale["number"], line=1, account="6300")["code"] == "document_has_undo"
        assert c.approve(card)["data"] == sale
        assert (sale["total"], sale["cash_due"], sale["rounding"]) == (rate, due, rounding)
        assert sale["tenders"][0]["amount"] == rate
        assert sale["number"] in str(c.read("list_transactions"))
    assert len(c.sales()) == 2


def test_mixed_tender_card_first(engine):
    """3. Card and cash settle just the named invoice in tender order."""
    c = Counter(engine).start()
    older = c.play("create_invoice", customer="Counter Customer", items=[dict(item="Gift Wrap", quantity="1")])
    sale = c.approve(c.sale(card_amount="20.00", cash_tendered="15.00",
                            lines=[dict(item="Gift Wrap", quantity="15")]))["data"]
    assert (sale["cash_due"], sale["change"]) == ("12.40", "2.60")
    assert [(r["kind"], r["account"], r["amount"]) for r in sale["tenders"]] == [
        ("card", "1015", "20.00"), ("cash", "1010", "12.40")]
    with engine.connect() as conn:
        assert Decimal(conn.scalar(select(sales.invoice.c.outstanding).where(
            sales.invoice.c.number == older["number"]))) == Decimal("2.00")
        allocated = conn.execute(select(sales.allocation.c.payment_id, sales.allocation.c.amount).where(
            sales.allocation.c.invoice_id == sale["invoice_id"])).all()
        assert {key: Decimal(amount) for key, amount in allocated} == {
            r["payment_id"]: Decimal(r["amount"]) for r in sale["tenders"]}


def test_refusals_write_nothing(engine):
    """4. An open session and enough money are required."""
    c = Counter(engine).start(opened=False)
    before = book_counts(engine)
    assert c.sale()["code"] == "pos_no_session"
    c.play("change_till", **(TILL | {"card_account": None}))
    c.session = c.play("open_till_session", till="Front", float_counted="0")["number"]
    for fields, code in [({"cash_tendered": "1"}, "pos_short_tender"), ({"card_amount": "40"}, "pos_card_over_total"),
                         ({"card_amount": "1"}, "pos_no_card_account")]:
        assert c.sale(lines=[dict(item="Gift Wrap", quantity="15")], **fields)["code"] == code
    assert c.sales() == []
    assert book_counts(engine) == before


def test_scan_and_short_stock(engine):
    """5. Scanning an item supplies the line, unknown scans and short stock refuse."""
    c = Counter(engine).start(with_goods=True)
    c.play("add_barcode", item="Mug", type="EAN-13", code="5901234123457")
    sale = c.approve(c.sale(lines=[dict(scanned_code="5901234123457", quantity="1")]))["data"]
    assert sale["lines"][0]["item"] == "Mug"
    before = book_counts(engine)
    assert c.sale(lines=[dict(item="Mug", quantity="25")])["code"] == "insufficient_stock"
    assert len(c.sales()) == 1
    assert book_counts(engine) == before


def test_a_routine_sale_posts_within_the_owner_limit(engine):
    """6. A sale uses the exact invoice total for the posting limit."""
    c = Counter(engine).start()
    c.play("set_policy_limit", amount="50.00")
    out = c.sale(lines=[dict(item="Gift Wrap", quantity="15")])
    assert out["kind"] == "posted" and "Posted within the owner's limit, without a card. Rechecked before saving." in out["text"]
    assert c.sale(lines=[dict(item="Gift Wrap", quantity="30")], cash_tendered="65")["kind"] == "card"


def test_pos_posts_only_its_two_kinds():
    """13. Stock issues belong to Sales and payments name the invoice."""
    root = Path(__file__).resolve().parents[2] / "plugins/erpclaw-pos/src"
    for path in root.rglob("*.py"):
        for node in ast.walk(ast.parse(path.read_text())):
            if isinstance(node, ast.Call) and ast.unparse(node.func) == "ledger.post":
                assert ast.literal_eval(node.args[2]) in ("pos_rounding", "pos_session_close")
            if isinstance(node, ast.Call) and ast.unparse(node.func) == "call_service":
                service = ast.literal_eval(node.args[2])
                assert service != "stock.issue"
                if service == "sales.make_customer_payment":
                    fields = node.args[3]
                    assert isinstance(fields, ast.Dict)
                    literals = {k.value: v for k, v in zip(fields.keys, fields.values) if isinstance(k, ast.Constant)}
                    assert ast.literal_eval(literals["mode"]) == "invoice" and "invoice" in literals


def test_service_and_scan_with_stock_off(engine):
    """5. A service still sells at a configured till with stock switched off."""
    c = Counter(engine).start()
    assert c.sale(lines=[dict(scanned_code="absent", quantity="1")])["code"] == "pos_unknown_barcode"
    c.enable("warehouse")
    c.play("add_bin", warehouse="Shop Front", code="Shelf")
    c.play("add_barcode", warehouse="Shop Front", bin="Shelf", code="shelf-front", type="plain")
    assert c.sale(lines=[dict(scanned_code="shelf-front", quantity="1")])["code"] == "pos_barcode_is_bin"
    c.play("switch_off_plugin", plugin="warehouse")
    c.play("switch_off_plugin", plugin="manufacturing")
    c.play("switch_off_plugin", plugin="stock")
    off = c.sale(lines=[dict(scanned_code="absent", quantity="1")])
    assert (off["kind"], off["plugin"]) == ("switch_on", "stock")
    assert c.approve(c.sale(lines=[dict(item="Gift Wrap", quantity="1")]))["data"]["total"] == "2.16"
    assert len(c.sales()) == 1


@pytest.mark.parametrize(("line", "field", "words"), [
    (dict(rate="0"), "rate", "Line 2: the rate must be a number above zero"),
    (dict(rate="-5"), "rate", "Line 2: the rate must be a number above zero"),
    (dict(rate="3.33333"), "rate", "with at most 4 decimal places"),
    (dict(quantity="0.33333"), "quantity", "with at most 4 decimal places"),
    (dict(quantity="0"), "quantity", "Line 2: the quantity must be a number above zero"),
    (dict(quantity="two"), "quantity", "Line 2: the quantity must be a number above zero"),
    (dict(quantity="0.0001", rate="0.01"), "rate", "comes to nothing"),
], ids=["free", "negative", "rate places", "quantity places", "no quantity", "words", "rounds away"])
def test_a_line_the_books_refuse_gets_no_card(engine, line, field, words):
    """A till line has the invoice tool's bounds, inside the owner's limit too."""
    c = Counter(engine).start()
    c.play("set_policy_limit", amount="50.00")
    before = book_counts(engine)
    out = c.sale(lines=[dict(item="Gift Wrap", quantity="10"),
                        dict(item="Gift Wrap", quantity="1", rate="1") | line])
    assert out["kind"] == "refusal", out
    assert out["field"] == f"lines.1.{field}" and words in out["text"]
    assert book_counts(engine) == before and c.sales() == []
    with engine.connect() as conn:
        assert conn.scalar(select(func.count()).select_from(models.approval).where(
            models.approval.c.contract == "record_counter_sale")) == 0


@pytest.mark.parametrize(("fields", "field"), [
    ({"discount_percent": "10%"}, "discount_percent"), ({"discount_amount": "one"}, "discount_amount"),
    ({"cash_tendered": "forty"}, "cash_tendered"), ({"card_amount": "-1"}, "card_amount"),
], ids=["percent", "amount", "cash", "card"])
def test_a_figure_that_is_not_a_number_names_its_field(engine, fields, field):
    c = Counter(engine).start()
    out = c.sale(lines=[dict(item="Gift Wrap", quantity="1")], **fields)
    assert (out["kind"], out["field"]) == ("refusal", field), out
