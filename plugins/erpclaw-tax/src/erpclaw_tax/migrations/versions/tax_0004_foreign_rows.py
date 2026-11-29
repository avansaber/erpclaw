"""The tax rows of a foreign document stored before the foreign-rows fix, recomputed in the document's money

Revision ID: tax_0004
Revises: tax_0003
Create Date: 2026-11-19
Data class: schema and backfill

Before the foreign-rows fix, `tax.compute` worked a foreign document's tax out at the books
scale and `tax.store` labelled every row with the books currency
(`to_amount(..., ctx.currency)`): the rows of a foreign invoice or bill carry
the books currency and books-scale figures (3 places for KWD books with a
USD bill; books like JPY with no cents lost the cents), and the tax report
adds them as books money.

What it changes:
- It finds the old rows by the voucher's own currency: the rows of a sales
  invoice or a supplier bill in another currency than its company's books,
  labelled with another currency than the document's. Not by the row's label.
- It recomputes each of them from the source document with today's compute
  (`erpclaw_tax/compute.py`: `_included`, `_excluded`, the line base as the
  net less its included taxes), in the document's currency and scale: a
  bill line's net is its amount (quantity 1); an invoice line's net is its
  amount less its share of the creation discount (cumulative rounding, as
  sales `split_discount`), at its quantity. Each line keeps the taxes its
  rows name (the rate versions it was charged at). No relabel: both the
  label and the figures are new. Rows store no books figure: the report
  values them at the voucher's rate, as the posting did.
- It never changes the ledger, the document or its lines. Where the
  recomputed tax, valued at the voucher's rate, differs from the tax the
  posting holds, the tax report lists the voucher under its tax with both
  figures (`erpclaw_tax/report.py`, `TaxCheck`); the report finds them by
  comparing the rows with the ledger, so the list needs no table of its own.
- A voucher it cannot recompute (a line or a rate version gone) keeps its
  rows as they are.
- `tax_line` refuses every UPDATE (tax_0002, tax_0003): its guard steps aside
  for this one backfill and is put back in the same migration, with the same
  function, as sales_0008 does for its allocations.
No downgrade: it holds books.
"""
from __future__ import annotations

from decimal import ROUND_HALF_UP, Decimal

from alembic import op
import sqlalchemy as sa

revision = 'tax_0004'
down_revision = 'tax_0003'
branch_labels = None
depends_on = None
creates = ()

# the voucher types whose documents carry a currency of their own, and how to read them
DOCUMENTS = {
    "supplier_bill": ("purchase_bill", "purchase_bill_line", "bill_id"),
    "sales_invoice": ("sales_invoice", "sales_invoice_line", "invoice_id"),
}


def _round(value: Decimal, places: int) -> Decimal:
    return value.quantize(Decimal(1).scaleb(-places), rounding=ROUND_HALF_UP)


def _text(value: Decimal, places: int) -> str:
    """The one stored spelling: the currency's scale, plain notation, no -0."""
    out = format(_round(value, places), "f")
    return out[1:] if out.startswith("-") and Decimal(out) == 0 else out


def _shares(nets: list[Decimal], money: Decimal, places: int) -> list[Decimal]:
    """Each line's share of a creation discount, cumulative rounding, as sales `split_discount`."""
    net = sum(nets, Decimal(0))
    if money == 0 or net == 0:
        return [Decimal(0) for _ in nets]
    shares, prefix, target = [], Decimal(0), Decimal(0)
    for n in nets:
        prefix += n
        goal = _round(money * prefix / net, places)
        shares.append(goal - target)
        target = goal
    return shares


def _line(net: Decimal, quantity: Decimal, versions: list, places: int) -> dict:
    """One line's (base, amount) per rate version, as today's `compute_fn`: price-included taxes first
    (base = (net - fixed) / (1 + rate / 100), amount = net - base), then the line base (net less the included
    amounts) and each added tax on it (percent of the base, or fixed times quantity)."""
    net = _round(net, places)
    out: dict[str, tuple[Decimal, Decimal]] = {}
    for v in versions:
        if v["price_included"]:
            rate = Decimal(v["rate"]) if v["type"] == "percent" else Decimal(0)
            fixed = Decimal(v["fixed_amount"]) * quantity if v["type"] == "fixed" else Decimal(0)
            base = _round((net - fixed) / (1 + rate / 100), places)
            out[v["id"]] = (base, net - base)
    line_base = net - sum((amount for _, amount in out.values()), Decimal(0))
    for v in versions:
        if v["id"] in out:
            continue
        if v["type"] == "percent":
            amount = _round(line_base * Decimal(v["rate"]) / 100, places)
        else:
            amount = _round(Decimal(v["fixed_amount"]) * quantity, places)
        out[v["id"]] = (line_base, amount)
    return out


def _recompute(bind, voucher_type: str, doc: dict, rows: list[dict], versions: dict,
               places: int) -> dict[str, tuple[str, str]] | None:
    """The new (base, amount) text of each old row of one document, or None when it can't be recomputed."""
    _, line_table, key = DOCUMENTS[voucher_type]
    quantity = "quantity" if voucher_type == "sales_invoice" else "1 AS quantity"
    lines = [dict(r) for r in bind.execute(sa.text(
        f"SELECT line_no, amount, {quantity} FROM {line_table} "
        f"WHERE company_id = :company AND {key} = :doc ORDER BY line_no, id"),
        {"company": doc["company_id"], "doc": doc["id"]}).mappings()]
    nets = [Decimal(ln["amount"]) for ln in lines]
    if voucher_type == "sales_invoice" and doc.get("discount_amount"):
        nets = [n - share for n, share in zip(nets, _shares(nets, Decimal(doc["discount_amount"]), places))]
    by_no = {ln["line_no"] if ln["line_no"] is not None else pos: (net, Decimal(ln["quantity"]))
             for pos, (ln, net) in enumerate(zip(lines, nets), 1)}
    named: dict[int, list[str]] = {}
    for r in rows:
        if r["kind"] == "tax":
            named.setdefault(r["line_no"], []).append(r["tax_rate_id"])
    figures: dict[tuple[int, str], tuple[Decimal, Decimal]] = {}
    for line_no, ids in named.items():
        if line_no not in by_no or any(i not in versions for i in ids):
            return None
        net, qty = by_no[line_no]
        for tax_id, pair in _line(net, qty, [versions[i] for i in sorted(set(ids))], places).items():
            figures[(line_no, tax_id)] = pair
    out: dict[str, tuple[str, str]] = {}
    for r in rows:
        pair = figures.get((r["line_no"], r["tax_rate_id"]))
        if pair is None:
            return None
        base, amount = pair
        out[r["id"]] = (_text(base, places), _text(base if r["kind"] == "base" else amount, places))
    return out


def _require_postgresql(bind) -> None:
    if bind.dialect.name != "postgresql":
        raise RuntimeError("the books run on PostgreSQL only")


def upgrade() -> None:
    bind = op.get_bind()
    _require_postgresql(bind)
    tables = set(sa.inspect(bind).get_table_names())
    places = {code: int(units) for code, units in bind.execute(sa.text(
        "SELECT code, minor_units FROM currency")).all()}
    versions = {r["id"]: dict(r) for r in bind.execute(sa.text(
        "SELECT id, type, rate, fixed_amount, price_included FROM tax_rate")).mappings()}
    updates: list[dict] = []
    for voucher_type, (doc_table, line_table, _) in DOCUMENTS.items():
        if doc_table not in tables or line_table not in tables:
            continue
        discount = ", d.discount_amount" if voucher_type == "sales_invoice" else ""
        docs = [dict(r) for r in bind.execute(sa.text(
            f"SELECT DISTINCT d.id, d.company_id, d.currency{discount} FROM tax_line tl "
            f"JOIN {doc_table} d ON d.company_id = tl.company_id AND d.id = tl.voucher_id "
            f"JOIN company c ON c.id = d.company_id "
            f"WHERE tl.voucher_type = :vt AND d.currency <> c.functional_currency "
            f"AND tl.currency <> d.currency ORDER BY d.id"), {"vt": voucher_type}).mappings()]
        for doc in docs:
            rows = [dict(r) for r in bind.execute(sa.text(
                "SELECT id, line_no, tax_rate_id, kind FROM tax_line "
                "WHERE company_id = :company AND voucher_type = :vt AND voucher_id = :doc ORDER BY id"),
                {"company": doc["company_id"], "vt": voucher_type, "doc": doc["id"]}).mappings()]
            new = _recompute(bind, voucher_type, doc, rows, versions, places[doc["currency"]])
            if new is None:
                continue
            updates += [{"id": rid, "currency": doc["currency"], "base": base, "amount": amount}
                        for rid, (base, amount) in new.items()]
    if not updates:
        return
    # tax_line refuses every UPDATE: the guard steps aside for this one backfill and is put back at once
    op.execute("DROP TRIGGER tax_line_no_change ON tax_line")
    bind.execute(sa.text("UPDATE tax_line SET currency = :currency, base = :base, amount = :amount "
                         "WHERE id = :id"), updates)
    op.execute("CREATE TRIGGER tax_line_no_change BEFORE UPDATE OR DELETE ON tax_line "
               "FOR EACH ROW EXECUTE FUNCTION erpclaw_tax_line_change()")


def downgrade() -> None:
    raise NotImplementedError("revisions that hold books do not downgrade")
