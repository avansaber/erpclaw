"""Customers, suppliers and items: resolution from the owner's words to records.

The model passes names exactly as the owner said them. The engine matches.
An unknown or ambiguous name never falls through to a guess.
"""
from __future__ import annotations

import re
from decimal import Decimal

from sqlalchemy import func, select

from . import dialect, models as m
from .common import Ctx, Refusal, new_id
from .textkey import text_key

STOP = {"inc", "inc.", "corp", "corp.", "corporation", "co", "co.", "ltd", "llc", "the", "company", "limited"}


def normalise_name(s: str) -> str:
    """Case-fold, remove punctuation and collapse runs of whitespace."""
    return " ".join(re.sub(r"[^\w\s]|_", "", s.casefold()).split())


_norm = normalise_name  # compatibility for existing core and plugin name readers


def _core_words(s: str) -> set[str]:
    return {w for w in _norm(s).split() if w not in STOP}


# A language's regular plural, as data: the first rule whose ending matches the singular applies; `drop` letters
# come off the end and `add` goes on. Only English ships; the logic below holds no English of its own.
PLURALS = {
    "en": [
        {"endings": ("s", "x", "z", "ch", "sh"), "drop": 0, "add": "es"},
        {"endings": ("by", "cy", "dy", "fy", "gy", "hy", "jy", "ky", "ly", "my", "ny", "py", "qy", "ry", "sy", "ty",
                     "vy", "wy", "xy", "zy"), "drop": 1, "add": "ies"},
        {"endings": ("",), "drop": 0, "add": "s"},
    ],
}
LANGUAGE = "en"


def regular_plural(word: str, rules: list[dict] | None = None) -> str:
    """The regular plural, generated from a singular by the language's rules, never guessed backwards from a plural
    (so "caps" and "capes" never meet)."""
    for rule in rules if rules is not None else PLURALS[LANGUAGE]:
        if word.endswith(rule["endings"]):
            return word[: len(word) - rule["drop"]] + rule["add"]
    return word


def same_word(a: str, b: str, rules: list[dict] | None = None) -> bool:
    """Equal, or one is exactly the other's generated plural."""
    return a == b or regular_plural(a, rules) == b or regular_plural(b, rules) == a


def _same_name(said: str, name: str, plural: bool) -> bool:
    """Every word equal, normalised; with `plural`, the final words may be a generated singular/plural pair."""
    s, n = _norm(said).split(), _norm(name).split()
    if not plural:
        return s == n
    return len(s) == len(n) > 0 and s[:-1] == n[:-1] and same_word(s[-1], n[-1])


def _word_match(a: str, b: str, plural: bool) -> bool:
    """Two name words match: equal, a generated singular/plural pair (items), or within a third of the longer word."""
    return a == b or (plural and same_word(a, b)) or _distance(a, b) <= max(len(a), len(b)) // 3


def _fits(want: list[str], have: list[str], plural: bool) -> bool:
    """Every word sent matches a word of the record's name."""
    return bool(want) and all(any(_word_match(w, h, plural) for h in have) for w in want)


def _core_list(s: str) -> list[str]:
    return [w for w in _norm(s).split() if w not in STOP]


def _distance(a: str, b: str) -> int:
    prev = list(range(len(b) + 1))
    for i, ca in enumerate(a, 1):
        cur = [i]
        for j, cb in enumerate(b, 1):
            cur.append(min(prev[j] + 1, cur[j - 1] + 1, prev[j - 1] + (ca != cb)))
        prev = cur
    return prev[-1]


def _near(rows: list[dict], said: str, limit: int = 5, plural: bool = False) -> list[dict]:
    """At most `limit` records whose names are near what was said: most shared core words, then the smallest edit
    distance, then alphabetical; only those sharing a core word or within a third of the longer text."""
    want, s = _core_words(said), _norm(said)
    scored = []
    for r in rows:
        n = _norm(r["name"])
        have = _core_words(r["name"])
        shared = sum(1 for w in want if any(w == h or (plural and same_word(w, h)) for h in have))
        d = _distance(s, n)
        if shared or d <= max(len(s), len(n)) // 3:
            scored.append((-shared, d, r["name"], r))
    return [r for *_, r in sorted(scored, key=lambda x: x[:3])[:limit]]


def _references(rows: list[dict], said: str) -> list[dict]:
    """Customers whose stored email (one address said, any case) or city (normalised) is what was said."""
    text = said.strip().lower()
    if re.fullmatch(r"[^@\s]+@[^@\s]+", text):
        return [r for r in rows if (r.get("email") or "").lower() == text]
    return [r for r in rows if r.get("city") and _norm(r["city"]) == _norm(said)]


def _match(rows: list[dict], said: str, what: str, plural: bool = False, references: bool = False) -> dict:
    said_n = _norm(said)
    if not said_n:
        raise Refusal(f"Which {what}?", f"{what}_missing")
    exact = [r for r in rows if r["name"] == said]  # the stored name, raw: unique per company and kind
    if exact:
        return exact[0]
    named = [r for r in rows if _same_name(said, r["name"], plural)]
    if len(named) == 1:
        return named[0]
    if len(named) > 1:  # names that normalise alike never resolve silently: only the raw name does
        raise Refusal(f"More than one {what} matches '{said}': {', '.join(sorted(r['name'] for r in named))}. "
                      "Which one?", f"{what}_ambiguous", options=[r["name"] for r in named])
    if references:  # an exact reference resolves: one customer's email, or a city only one customer has
        refs = _references(rows, said)
        if len(refs) == 1:
            return refs[0]
        if refs:
            raise Refusal(f"More than one {what} matches '{said}': {', '.join(sorted(r['name'] for r in refs))}. "
                          "Which one?", f"{what}_ambiguous", options=[r["name"] for r in refs])
    # A record fits when every word sent matches a word of its name. Exactly one fit is used; several are a
    # question with each as a choice; none is one sentence, with no choices for a customer, supplier or item (the
    # door names the action that adds it) and the given rows as choices for a warehouse or an account.
    want = _core_list(said)
    cands = [r for r in rows if _fits(want, _core_list(r["name"]), plural)]
    if len(cands) == 1:
        return cands[0]
    if cands:
        names = sorted(r["name"] for r in cands)
        raise Refusal(f"More than one {what} matches '{said}': {', '.join(names)}. Which one?",
                      f"{what}_ambiguous", options=names, field=what,
                      choices=[{"label": n, "ref": n} for n in names])
    if what in ("warehouse", "account"):
        labels = [r["name"] for r in rows]
        raise Refusal(f"I can't find a {what} called '{said}'.", f"{what}_unknown",
                      options=labels, field=what, choices=[{"label": n, "ref": n} for n in labels])
    raise Refusal(f"I can't find a {what} called '{said}'.", f"{what}_unknown")


def find_person(ctx: Ctx, said: str) -> dict:
    """The person a said name means, among the persons with any grant on the company, by the same name match as a
    customer's. A disabled person never matches."""
    granted = select(m.principal_grant.c.principal_id).where(m.principal_grant.c.company_id == ctx.company_id)
    rows = [dict(r) for r in ctx.conn.execute(select(m.principal.c.id, m.principal.c.name).where(
        m.principal.c.id.in_(granted), m.principal.c.disabled.is_(False)).order_by(m.principal.c.name)).mappings()]
    return _match(rows, said, "person")


def customers(ctx: Ctx) -> list[dict]:
    return [dict(r) for r in ctx.conn.execute(select(m.party).where(
        m.party.c.company_id == ctx.company_id, m.party.c.kind == "customer")).mappings()]


def find_customer(ctx: Ctx, said: str) -> dict:
    return _match(customers(ctx), said, "customer", references=True)


def suppliers(ctx: Ctx) -> list[dict]:
    return [dict(r) for r in ctx.conn.execute(select(m.party).where(
        m.party.c.company_id == ctx.company_id, m.party.c.kind == "supplier")).mappings()]


def _filter_name_matches(needle: str, name: str) -> bool:
    words = _norm(name).split()
    compact = "".join(words)
    plural = "".join(words[:-1]) + regular_plural(words[-1]) if words else ""
    return bool(needle) and (needle in compact or needle == plural)


def filter_matches(needle: str, *, name: str, code: str | None = None) -> bool:
    """Whether one master matches a text filter: its code holds the needle, compared without case, or its
    name matches as a name filter does. The needle is the filter text as sent; an empty one matches nothing."""
    if not needle:
        return False
    if isinstance(code, str) and needle.casefold() in code.casefold():
        return True
    return _filter_name_matches(_norm(needle).replace(" ", ""), name)


def _byte_order_key(row) -> tuple:
    """The PostgreSQL byte-order key for one row, as Python bytes.

    `convert_to(name, "UTF8")` sorts by the name's UTF-8 bytes, then the
    id's. A missing name sorts last, as it does on PostgreSQL.
    """
    name, row_id = row["name"], row["id"]
    return ((1, b"") if name is None else (0, name.encode("utf-8")),
            (1, b"") if row_id is None else (0, row_id.encode("utf-8")))


def master_page(ctx: Ctx, what: str, offset: int, limit: int,
                name_filter: str | None = None, query: str | None = None) -> tuple[int, list[dict]]:
    """Count and page this company's masters in raw-name and id order."""
    source = m.item if what == "item" else m.party
    conditions = [source.c.company_id == ctx.company_id]
    if what != "item":
        conditions.append(source.c.kind == what)
    if dialect.is_sqlite(ctx.conn):
        # SQLite has no convert_to. Fetch the matching rows, sort them by
        # UTF-8 bytes in Python, then slice the page here.
        rows = [dict(row) for row in ctx.conn.execute(
            select(source).where(*conditions)).mappings()]
        if what == "item" and query is not None:
            def _matches(row) -> bool:
                if name_filter is not None and not filter_matches(name_filter, name=row["name"]):
                    return False
                try:
                    code = row["code"]
                except (KeyError, AttributeError):
                    code = None
                return filter_matches(query, name=row["name"], code=code)

            rows = [row for row in rows if _matches(row)]
        elif name_filter is not None:
            rows = [row for row in rows if filter_matches(name_filter, name=row["name"])]
        rows.sort(key=_byte_order_key)
        return len(rows), rows[offset:offset + limit]
    if what == "item" and query is not None:
        def _matches(row) -> bool:
            if name_filter is not None and not filter_matches(name_filter, name=row["name"]):
                return False
            try:
                code = row["code"]
            except (KeyError, AttributeError):
                code = None
            return filter_matches(query, name=row["name"], code=code)

        matches = (row for row in ctx.conn.execute(select(source).where(*conditions).order_by(
            *dialect.byte_order_columns(source))).mappings()
                   if _matches(row))
        count, page = 0, []
        for row in matches:
            if offset <= count < offset + limit:
                page.append(dict(row))
            count += 1
        return count, page
    if name_filter is not None:
        matches = (row for row in ctx.conn.execute(select(source).where(*conditions).order_by(
            *dialect.byte_order_columns(source))).mappings()
                   if filter_matches(name_filter, name=row["name"]))
        count, page = 0, []
        for row in matches:
            if offset <= count < offset + limit:
                page.append(dict(row))
            count += 1
        return count, page
    count = ctx.conn.execute(select(func.count()).select_from(source).where(*conditions)).scalar_one()
    rows = ctx.conn.execute(select(source).where(*conditions).order_by(
        *dialect.byte_order_columns(source))
        .offset(offset).limit(limit)).mappings()
    return count, [dict(row) for row in rows]


def find_supplier(ctx: Ctx, said: str) -> dict:
    return _match(suppliers(ctx), said, "supplier", references=True)


def find_item(ctx: Ctx, said: str) -> dict:
    rows = [dict(r) for r in ctx.conn.execute(select(m.item).where(
        m.item.c.company_id == ctx.company_id)).mappings()]
    return _match(rows, said, "item", plural=True)


def customer_label(ctx: Ctx, customer: dict) -> str:
    """The customer's name, with its city (or email) when another customer's name is close: shares a core word,
    or is within two edits, so two similar names are told apart on a card."""
    words, n = _core_words(customer["name"]), _norm(customer["name"])
    close = any(r["id"] != customer["id"] and (words & _core_words(r["name"]) or _distance(n, _norm(r["name"])) <= 2)
                for r in customers(ctx))
    if not close:
        return customer["name"]
    where = customer.get("city") or customer.get("email")
    return f"{customer['name']} ({where})" if where else f"{customer['name']} (no city or email on file)"


def create_party(ctx: Ctx, kind: str, name: str, email: str | None = None, city: str | None = None,
                 *, code: str | None = None, phone: str | None = None, tax_number: str | None = None,
                 currency: str | None = None, payment_days: int | None = None) -> str:
    """Core writes its own master tables; plugins call this, never insert."""
    pid = new_id()
    ctx.conn.execute(m.party.insert().values(id=pid, company_id=ctx.company_id, kind=kind, name=name,
                                             email=email, city=city, city_key=text_key(city), code=code,
                                             phone=phone, tax_number=tax_number, currency=currency,
                                             payment_days=payment_days))
    return pid


def mark_stock_item(ctx: Ctx, item_id: str) -> None:
    """The item is kept in stock from now on: its kind moves from service to stock, never back (the database refuses
    the way back). The stock plugin calls this when it makes an item a stock item; no plugin writes `item` itself."""
    res = ctx.conn.execute(m.item.update().where(m.item.c.company_id == ctx.company_id, m.item.c.id == item_id)
                           .values(kind="stock"))
    if res.rowcount != 1:
        raise Refusal(f"{ctx.company_name} has no such item.", "item_unknown", item=item_id)


def create_item(ctx: Ctx, name: str, standard_rate: Decimal, unit: str = "unit", *,
                code: str | None = None, status: str = "active",
                lot_tracked: bool = False, lot_required_on: str = "none",
                serial_tracked: bool = False, shelf_life_days: int | None = None,
                min_shelf_life_days: int | None = None) -> str:
    iid = new_id()
    values = dict(id=iid, company_id=ctx.company_id, name=name, unit=unit, standard_rate=standard_rate,
                  code=code, status=status, lot_tracked=lot_tracked, lot_required_on=lot_required_on,
                  serial_tracked=serial_tracked, shelf_life_days=shelf_life_days,
                  min_shelf_life_days=min_shelf_life_days)
    known = set(m.item.c.keys())
    ctx.conn.execute(m.item.insert().values(**{k: v for k, v in values.items() if k in known}))
    return iid


match = _match
near = _near
same_name = _same_name
