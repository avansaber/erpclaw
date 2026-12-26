"""Customers, suppliers and items: resolution from the owner's words to records.

The model passes names exactly as the owner said them. The engine matches.
An unknown or ambiguous name never falls through to a guess.
"""
from __future__ import annotations

import re
import unicodedata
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


def _alike(said: str, name: str, plural: bool) -> bool:
    """Two names come near: every word of the shorter name stands in the longer one; or both have as many words and
    each word comes near its partner; or the texts without spaces differ by one letter at most. Legal forms are left
    out of the words. One word that is alike between two longer names is no likeness."""
    want, have = _core_list(said), _core_list(name)
    short, long = (want, have) if len(want) <= len(have) else (have, want)
    if short and all(any(w == h or (plural and same_word(w, h)) for h in long) for w in short):
        return True
    if want and len(want) == len(have) and all(_word_match(a, b, plural) for a, b in zip(want, have)):
        return True
    return _distance(_norm(said).replace(" ", ""), _norm(name).replace(" ", "")) <= 1


def _near(rows: list[dict], said: str, limit: int = 5, plural: bool = False) -> list[dict]:
    """At most `limit` records whose names come near what was said (`_alike`): most shared core words, then the
    smallest edit distance, then alphabetical."""
    want, s = _core_words(said), _norm(said)
    scored = []
    for r in rows:
        if not _alike(said, r["name"], plural):
            continue
        have = _core_words(r["name"])
        shared = sum(1 for w in want if any(w == h or (plural and same_word(w, h)) for h in have))
        scored.append((-shared, _distance(s, _norm(r["name"])), r["name"], r))
    return [r for *_, r in sorted(scored, key=lambda x: x[:3])[:limit]]


def _strict(text: str) -> tuple[str, ...]:
    """The words of a text as a landing compares them: capitals and signs away, but a figure keeps its point,
    stroke and sign, and a word keeps the marks of its script. 2.5 is not 25, 3/4 is not 34, -1.50 is not +1.50."""
    out = []
    for word in unicodedata.normalize("NFC", text.casefold()).split():
        kept = ""
        for i, c in enumerate(word):
            if c.isalnum() or unicodedata.category(c)[0] == "M":
                kept += c
            elif word[i + 1:i + 2].isdigit() and (word[i - 1:i].isdigit() and c in ".,/:-\u2013\u2212"
                                                  or i == 0 and c in "+-\u2013\u2212"):
                kept += "-" if c in "\u2013\u2212" else c
        if kept:
            out.append(kept)
    return tuple(out)


def _bare(word: str) -> str:
    """A word without the accents of Latin letters. A mark of another script is a letter there and stays."""
    out, latin = "", False
    for c in word:
        first = unicodedata.normalize("NFD", c)[0]
        if unicodedata.category(c)[0] == "M":
            out += "" if latin else c
            continue
        latin = unicodedata.name(first, "").startswith("LATIN")
        out += first if latin else c
    return out


def _word_is(said: str, have: str, plural: bool) -> bool:
    """Two words are one, letter for letter: an accent of a Latin letter may be left out, never changed; with
    `plural`, one may be the other's generated plural."""
    for a, b in ((said, have), (_bare(said), have), (said, _bare(have))):
        if a == b or (plural and same_word(a, b)):
            return True
    return False


def _holds(said: str, name: str, plural: bool) -> bool:
    """Each sent word is a word of the name and uses up one word of it; legal forms are left out, and words with
    figures stand in the same order as in the name."""
    want = [w for w in _strict(said) if w not in STOP]
    have = [w for w in _strict(name) if w not in STOP]
    used: set[int] = set()
    last = -1
    for w in want:
        free = [i for i, h in enumerate(have) if i not in used and _word_is(w, h, plural)]
        if not free:
            return False
        i = min(free, key=lambda i: (have[i] != w, i))
        used.add(i)
        if any(c.isdigit() for c in w):
            if i < last:
                return False
            last = i
    return bool(want)


def _same_words(said: str, name: str, plural: bool) -> bool:
    """The same words in the same order, compared strictly; with `plural`, the last may be singular or plural."""
    s, n = _strict(said), _strict(name)
    if not plural:
        return s == n
    return len(s) == len(n) > 0 and s[:-1] == n[:-1] and same_word(s[-1], n[-1])


def _same_text(a: str, b: str) -> bool:
    """Capitals and spaces are no difference. Nothing else is."""
    key = lambda s: " ".join(unicodedata.normalize("NFC", s).casefold().split())
    return key(a) == key(b)


def _which(what: str, said: str, rows: list[dict]) -> Refusal:
    names = sorted(r["name"] for r in rows)
    choices = [{"label": n, "ref": n} for n in names]
    ask = "Which one?"
    if what == "tax":
        # Often every tax that fits is meant (a state and a county tax). A choice with no ref sends
        # no field: the model reads it as the answer "all of them" and names each tax.
        ask = "Which one, or both?" if len(names) == 2 else "Which one, or all of them?"
        choices.append({"label": "all of them"})
    return Refusal(f"More than one {what} matches '{said}': {', '.join(names)}. {ask}",
                   f"{what}_ambiguous", options=names, field=what, choices=choices)


def _find(rows: list[dict], said: str, what: str, plural: bool = False,
          references: bool = False) -> tuple[dict, bool]:
    """The record a typed name means, and whether it was found by its city alone. In this order: the stored name
    exactly; the same words in the same order; an email; each sent word a word of the name, or a city; else a
    question with the similar names, else unknown. A similar name is never used."""
    said_n = _norm(said)
    if not said_n:
        raise Refusal(f"Which {what}?", f"{what}_missing")
    exact = [r for r in rows if r["name"] == said]  # the stored name, raw: unique per company and kind
    if exact:
        return exact[0], False
    named = [r for r in rows if _same_words(said, r["name"], plural)]
    if len(named) == 1:
        return named[0], False
    if len(named) > 1:  # names that read alike never resolve silently: only the raw name does
        raise Refusal(f"More than one {what} matches '{said}': {', '.join(sorted(r['name'] for r in named))}. "
                      "Which one?", f"{what}_ambiguous", options=[r["name"] for r in named])
    text = said.strip().lower()
    if references and re.fullmatch(r"[^@\s]+@[^@\s]+", text):  # one customer's email
        refs = [r for r in rows if (r.get("email") or "").lower() == text]
        if len(refs) == 1:
            return refs[0], False
        if refs:
            raise Refusal(f"More than one {what} matches '{said}': {', '.join(sorted(r['name'] for r in refs))}. "
                          "Which one?", f"{what}_ambiguous", options=[r["name"] for r in refs])
    fit = [r for r in rows if _holds(said, r["name"], plural)]
    town = [r for r in rows if references and r.get("city") and _norm(r["city"]) == said_n]
    found = {id(r): r for r in fit + town}
    if len(found) == 1:
        [row] = found.values()
        return row, not fit
    if found:
        raise _which(what, said, list(found.values()))
    # Nothing holds every sent word: the names that come near (up to a third of the letters of a word may
    # differ) are a question, never a landing. None is one sentence, with no choices for a customer, supplier or
    # item (the door names the action that adds it) and the given rows as choices for a warehouse or an account.
    want = _core_list(said)
    near = sorted(r["name"] for r in rows if _fits(want, _core_list(r["name"]), plural))
    if near:
        raise similar_refusal(said, near, what)
    if what in ("warehouse", "account"):
        labels = [r["name"] for r in rows]
        raise Refusal(f"I can't find a {what} called '{said}'.", f"{what}_unknown",
                      options=labels, field=what, choices=[{"label": n, "ref": n} for n in labels])
    raise Refusal(f"I can't find a {what} called '{said}'.", f"{what}_unknown")


def _match(rows: list[dict], said: str, what: str, plural: bool = False, references: bool = False) -> dict:
    return _find(rows, said, what, plural, references)[0]


def similar_refusal(said: str, near: list[str], what: str, kind: str | None = None) -> Refusal:
    """The question when no record holds every sent word and only these names come near: never a landing. `what`
    is the kind in the words ("customer", "customer or supplier"); `kind` names the code and the field of the
    refusal (`<kind>_ambiguous`), `what` itself unless a caller says another ("party" for a customer or supplier)."""
    shown = said.strip()
    similar = (f"A similar name is in the books: {near[0]}." if len(near) == 1
               else f"Similar names are in the books: {', '.join(near)}.")
    kind = kind or what
    return Refusal(f"There is no {what} called {shown}. {similar} Ask the person which one. Do not choose for "
                   f"them. If it is a new one, add {shown} first.", f"{kind}_ambiguous", options=near,
                   field=kind, choices=[{"label": n, "ref": n} for n in near], similar=True)


def only_similar(refusal: Refusal) -> bool:
    """Whether an `..._ambiguous` refusal is the question about similar names (no record holds every sent word)
    and not the question between records that do hold them. A caller that looks in two kinds of record lets a
    record of the other kind that holds the words win over a similar name."""
    return bool(refusal.data.get("similar"))


def match_noted(ctx: Ctx, rows: list[dict], said: str, what: str, plural: bool = False,
                references: bool = False) -> dict:
    """`_match`, and a note in `ctx.extra["read_as"]` when the sent text is not the name of the record: capitals
    and spaces are no difference, nor the singular or plural of an item. The card turns each note into a
    `filled_in` row; the returned row is the record's own, with no extra key. A customer, supplier or item that the
    books do not hold, while a tag value holds the name, says so in one more sentence."""
    try:
        row, by_city = _find(rows, said, what, plural, references)
    except Refusal as refusal:
        if (what in ("customer", "supplier", "item") and getattr(ctx, "conn", None) is not None
                and (refusal.code == f"{what}_unknown" or only_similar(refusal))):
            from .dimensions import not_a_master

            tag = not_a_master(ctx, said, what)
            if tag:
                refusal.message = f"{refusal.message} {tag}"
                refusal.args = (refusal.message,)
        raise
    name = row["name"]
    if not (_same_text(said, name) or (what == "item" and _same_words(said, name, True))):
        shown = said.strip()
        where = f"{name}, of {row['city']}" if by_city else name
        ctx.extra.setdefault("read_as", []).append(
            {"what": what, "said": said, "name": name, "text": f"You said {shown}. In the books: {where}."})
    return row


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
    return match_noted(ctx, customers(ctx), said, "customer", references=True)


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
    return match_noted(ctx, suppliers(ctx), said, "supplier", references=True)


def find_item(ctx: Ctx, said: str) -> dict:
    rows = [dict(r) for r in ctx.conn.execute(select(m.item).where(
        m.item.c.company_id == ctx.company_id)).mappings()]
    return match_noted(ctx, rows, said, "item", plural=True)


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
