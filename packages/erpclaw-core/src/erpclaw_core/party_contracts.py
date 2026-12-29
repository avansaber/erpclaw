"""Master records by chat: customers, suppliers and the shared master machinery.

Split out of `core_contracts.py`: the party actions live here, following the
`dimension_contracts.py` pattern, together with the listing that the item list reuses and the
parties' change path. `core_contracts.py` re-exports every moved name, so no import elsewhere changes.
This module imports nothing from `core_contracts` at load: the owner wording (`say`), the
posted-nothing line and the e-mail/quote shapes are read lazily inside functions, and the
`_committed` and `resolution_field` copies below are identical to core's.
"""
from __future__ import annotations

import datetime as dt
import json
from typing import Annotated

from pydantic import Field, field_validator, model_validator
from sqlalchemy import select

from . import dimensions, models as m
from .codes import ensure_unique_code, next_code, peek_code
from .common import Ctx, Refusal, audit
from .contracts import Amount, Contract, Input, Preview, Result, Shown, WriteContract, state_token
from .dates import display_day
from .masters import (_core_words, _distance, _near, _norm, _same_name, create_party, customer_label, customers,
                      find_customer, find_supplier, master_page, suppliers)
from .textkey import text_key


def resolution_field(kind: str, **how) -> dict:
    """How the assistant resolves a field from the owner's words (kept out of the tool schema)."""
    return {"erpclaw": {"kind": kind, **how}}


# Keep existing core declarations compatible; plugins use the public name.
_mark = resolution_field



def _committed(ctx: Ctx, key: str) -> Result | None:
    """A committed setup or master by its operation key, from its outcome row (its rows carry no key)."""
    o = ctx.conn.execute(select(m.operation_outcome).where(m.operation_outcome.c.key == key,
                                                           m.operation_outcome.c.company_id == ctx.company_id,
                                                           m.operation_outcome.c.status == "committed")).mappings().first()
    if o is None:
        return None
    r = json.loads(o["result_json"])
    return Result(r.get("text") or "", r.get("data") or {})


# --- the master list ---------------------------------------------------------------------------------

MASTER_PAGE_SIZE = 25


class ListMasters(Input):
    name_filter: str | None = Field(default=None, min_length=1, max_length=200,
                                    description="Name or part of a name to filter the list.")
    page: int = Field(default=1, ge=1, le=1000000,
                      description="Page number requested by the owner; the first page is 1.")


def _list_masters(ctx: Ctx, inp: ListMasters, what: str) -> Result:
    from .core_contracts import say

    plural = {"customer": "customers", "supplier": "suppliers", "item": "items"}[what]
    total, rows = master_page(ctx, what, (inp.page - 1) * MASTER_PAGE_SIZE, MASTER_PAGE_SIZE, inp.name_filter)
    lines = []
    all_total = total
    if total == 0 and inp.name_filter is not None:
        all_total, _ = master_page(ctx, what, 0, 0)
    if total == 0 and all_total:
        lines.append(say("master_no_match", plural=plural, name_filter=inp.name_filter))
        lines.append(say("master_all_one", what=what) if all_total == 1 else
                     say("master_all", count=all_total, plural=plural))
    elif total == 0:
        lines.append(say("no_records", what=what))
    elif not rows:
        lines.append(say("master_empty_page", plural=plural))
    else:
        lines.append(say("master_page", plural_capitalised=plural.capitalize(), page=inp.page))
    lines.append(say("master_total", plural=plural, count=total))
    amounts = []
    for row in rows:
        if what == "item":
            price = format(row["standard_rate"], "f")
            lines.append(say("master_item", name=row["name"], price=price, currency=ctx.currency, unit=row["unit"]))
            amounts.append(Amount("rate", row["name"], price, ctx.currency, kind="unit_price"))
        else:
            lines.append(say("master_name", name=row["name"]))
    if not all_total:
        lines.append(say("master_add", article="an" if what[0] in "aeiou" else "a", what=what))
    elif inp.page * MASTER_PAGE_SIZE < total:
        lines.append(say("master_more", next_page=inp.page + 1, what=what))
    if total == 0 and inp.name_filter is not None and what != "item":
        tag = dimensions.not_a_master(ctx, inp.name_filter, what, as_filter=True)
        if tag:
            lines.append(tag)
    return Result("\n".join(lines), {"count": total, "page": inp.page}, amounts=amounts)


def list_customers(ctx: Ctx, inp: ListMasters) -> Result:
    return _list_masters(ctx, inp, "customer")


def list_suppliers(ctx: Ctx, inp: ListMasters) -> Result:
    return _list_masters(ctx, inp, "supplier")


# --- add_customer ------------------------------------------------------------------------------------

class AddCustomer(Input):
    name: Annotated[str, _mark("text")] = Field(
        min_length=1, max_length=200, description="The customer's name.")
    email: Annotated[str | None, _mark("text")] = Field(
        default=None, max_length=200, description="The customer's email address.")
    city: Annotated[str | None, _mark("text")] = Field(
        default=None, max_length=100, description="The customer's city.")
    payment_days: int | None = Field(
        default=None,
        description="Days from the document date to the due date, e.g. 30. Leave out for 30.")
    new_customer: bool | None = Field(
        default=None, description="True adds as a new customer when a similar name exists; false refuses if one exists.")

    @field_validator("name")
    @classmethod
    def _unquote(cls, v: str | None) -> str | None:
        from .core_contracts import _unquoted

        return _unquoted(v)

    @field_validator("email")
    @classmethod
    def _address(cls, v: str | None) -> str | None:
        from .core_contracts import EMAIL

        if v is not None and not EMAIL.match(v):
            raise ValueError("an email address is like name@example.com")
        return v

    def takes_no_date(self, ctx: Ctx) -> bool:
        """Adding a customer posts nothing, so it takes no date."""
        return True


def _check_payment_days(days: int | None) -> None:
    """Net days are 0 to 365; checked here, not by a schema bound, so the refusal carries its own code."""
    if days is not None and (isinstance(days, bool) or not 0 <= days <= 365):
        raise Refusal("Payment days are 0 to 365.", "bad_payment_days")


def _customer_plan(ctx: Ctx, inp: AddCustomer) -> dict | None:
    """An exact duplicate (the same name once normalised) refused; a near one is shown on the card. Returns the near
    customer, if any."""
    from .core_contracts import say

    rows = customers(ctx)
    same = [r for r in rows if _same_name(inp.name, r["name"], False)]
    if same:
        raise Refusal(say("customer_exists", name=same[0]["name"]), "customer_exists")
    _check_payment_days(inp.payment_days)
    near = _near(rows, inp.name)
    if not near:
        return None
    r = near[0]
    if inp.new_customer is False:
        raise Refusal(say("customer_exists", name=r["name"]), "customer_exists")
    return r


def preview_add_customer(ctx: Ctx, inp: AddCustomer) -> Preview:
    from .core_contracts import NOTHING_POSTED

    near = party_plan(ctx, inp, caller="add_customer")
    sh = Shown(ctx.currency)
    sh.line("Name", inp.name)
    sh.line("Email", inp.email or "none given")
    sh.line("City", inp.city or "none given")
    if inp.payment_days is not None:
        sh.line("Payment days", str(inp.payment_days))
    if near is not None:
        sh.warning(f"{near['name']} is already a customer; this adds {inp.name} as another one.")
    sh.book(NOTHING_POSTED)
    sh.title("Add a customer")
    return Preview(sh.card(), state_token(inp.name, inp.email, inp.city, inp.payment_days, near and near["id"]))


def read_set_add_customer(ctx: Ctx, inp: AddCustomer) -> list[tuple[str, str]]:
    return [("company", ctx.company_id)]


def commit_add_customer(ctx: Ctx, inp: AddCustomer, key: str) -> Result:
    party_plan(ctx, inp, caller="add_customer")
    pid = create_party(ctx, "customer", inp.name, inp.email, inp.city, payment_days=inp.payment_days)
    audit(ctx, "add_customer", "party", pid, detail={"name": inp.name, "email": inp.email, "city": inp.city,
                                                     "payment_days": inp.payment_days})
    return Result(f"Added {inp.name} as a customer.", {"name": inp.name})


# --- add_supplier ------------------------------------------------------------------------------------

class AddSupplier(Input):
    name: Annotated[str, _mark("text")] = Field(
        min_length=1, max_length=200, description="The supplier's name.")
    email: Annotated[str | None, _mark("text")] = Field(
        default=None, max_length=200, description="The supplier's email address.")
    city: Annotated[str | None, _mark("text")] = Field(
        default=None, max_length=100, description="The supplier's city.")
    code: Annotated[str | None, _mark("text")] = Field(
        default=None, max_length=40, description="Supplier code, e.g. SUP-0007. Leave out for the next code.")
    phone: Annotated[str | None, _mark("text")] = Field(
        default=None, max_length=40, description="Phone number.")
    tax_number: Annotated[str | None, _mark("text")] = Field(
        default=None, max_length=60, description="Tax number, as written.")
    currency: Annotated[str | None, _mark("text")] = Field(
        default=None, max_length=16, description="Billing currency, e.g. EUR. Leave out for the books currency.")
    payment_days: int | None = Field(
        default=None,
        description="Days from the document date to the due date, e.g. 30. Leave out for 30.")
    new_supplier: bool | None = Field(
        default=None, description="True adds as a new supplier when a similar name exists; false refuses if one exists.")

    @model_validator(mode="before")
    @classmethod
    def _required_name(cls, data):
        from .core_contracts import QUOTES

        if isinstance(data, dict):
            name = data.get("name")
            if isinstance(name, str):
                name = name.strip()
                if len(name) >= 2 and QUOTES.get(name[0]) == name[-1]:
                    name = name[1:-1].strip()
            if name is None or name == "":
                raise Refusal("Which supplier?", "supplier_missing")
        return data

    @field_validator("name")
    @classmethod
    def _unquote(cls, v: str) -> str:
        from .core_contracts import _unquoted

        return _unquoted(v)

    @field_validator("email")
    @classmethod
    def _address(cls, v: str | None) -> str | None:
        return AddCustomer._address(v)

    def takes_no_date(self, ctx: Ctx) -> bool:
        """Adding a supplier posts nothing, so it takes no date."""
        return True


def _sent_code(raw: str | None) -> str | None:
    """A typed code stripped; blank means none was sent."""
    code = raw.strip() if isinstance(raw, str) else None
    return code or None


def _sent_currency(raw: str | None) -> str | None:
    """A typed currency stripped and upper-cased; blank means none was sent."""
    currency = raw.strip().upper() if isinstance(raw, str) else None
    return currency or None


def _check_currency(ctx: Ctx, currency: str | None) -> None:
    """A sent currency names a currency the books know."""
    if currency is None:
        return
    known = ctx.conn.execute(select(m.currency.c.code).where(m.currency.c.code == currency)).first()
    if known is None:
        raise Refusal(f"ERPClaw knows no currency {currency}.", "unknown_currency", field="currency")


def _supplier_codes(ctx: Ctx, but: str | None = None):
    """Whether a code is held by one of the company's suppliers (other than `but`), compared without case in
    Python: the shape the code counter and its unique check take."""
    folds = {r["code"].casefold() for r in suppliers(ctx) if r.get("code") and r["id"] != but}
    return lambda code: code.casefold() in folds


def _check_supplier_code(ctx: Ctx, code: str, but: str | None = None) -> None:
    ensure_unique_code(code, _supplier_codes(ctx, but), f"{code} is already a supplier code.")


def _supplier_plan(ctx: Ctx, inp: AddSupplier) -> dict | None:
    """Refuse an exact duplicate; a near name is shown on the card."""
    from .core_contracts import say

    rows = suppliers(ctx)
    same = [r for r in rows if _same_name(inp.name, r["name"], False)]
    if same:
        raise Refusal(say("supplier_exists", name=same[0]["name"]), "supplier_exists")
    code = _sent_code(inp.code)
    if code is not None:
        _check_supplier_code(ctx, code)
    _check_currency(ctx, _sent_currency(inp.currency))
    _check_payment_days(inp.payment_days)
    near = _near(rows, inp.name)
    if not near:
        return None
    r = near[0]
    if inp.new_supplier is False:
        raise Refusal(say("supplier_exists", name=r["name"]), "supplier_exists")
    return r


def party_plan(ctx: Ctx, inp: AddCustomer | AddSupplier, *, caller: str) -> dict | None:
    """The checks of adding a party, for the hand card and for a file import.

    `caller` names the calling action (the hand card passes its own name; an
    import passes its own). Returns the near record, if any, for the card's
    warning; refusals carry the same codes as the hand card.
    """
    if isinstance(inp, AddSupplier):
        return _supplier_plan(ctx, inp)
    return _customer_plan(ctx, inp)


def preview_add_supplier(ctx: Ctx, inp: AddSupplier) -> Preview:
    near = party_plan(ctx, inp, caller="add_supplier")
    sent = _sent_code(inp.code)
    if sent is None:
        code = peek_code(ctx, "SUP", _supplier_codes(ctx))
        code_line = f"{code} (the next supplier code)"
    else:
        code, code_line = sent, sent
    currency = _sent_currency(inp.currency)
    sh = Shown(ctx.currency)
    sh.line("Name", inp.name)
    sh.line("Email", inp.email or "none given")
    sh.line("City", inp.city or "none given")
    sh.line("Code", code_line)
    if inp.phone is not None:
        sh.line("Phone", inp.phone)
    if inp.tax_number is not None:
        sh.line("Tax number", inp.tax_number)
    if currency is not None:
        sh.line("Currency", currency)
    if inp.payment_days is not None:
        sh.line("Payment days", str(inp.payment_days))
    if near is not None:
        sh.warning(f"{near['name']} is already a supplier; this adds {inp.name} as another one.")
    sh.book("Nothing in the books changes.")
    sh.title("Add a supplier")
    return Preview(sh.card(), state_token(inp.name, inp.email, inp.city, code, inp.phone, inp.tax_number, currency,
                                          inp.payment_days, near and near["id"]))


def read_set_add_supplier(ctx: Ctx, inp: AddSupplier) -> list[tuple[str, str]]:
    return [("company", ctx.company_id)]


def commit_add_supplier(ctx: Ctx, inp: AddSupplier, key: str) -> Result:
    party_plan(ctx, inp, caller="add_supplier")
    sent = _sent_code(inp.code)
    code = sent if sent is not None else next_code(ctx, "SUP", _supplier_codes(ctx))
    currency = _sent_currency(inp.currency)
    pid = create_party(ctx, "supplier", inp.name, inp.email, inp.city, code=code, phone=inp.phone,
                       tax_number=inp.tax_number, currency=currency, payment_days=inp.payment_days)
    audit(ctx, "add_supplier", "party", pid, detail={"name": inp.name, "email": inp.email, "city": inp.city,
                                                     "code": code, "phone": inp.phone, "tax_number": inp.tax_number,
                                                     "currency": currency, "payment_days": inp.payment_days})
    return Result(f"Added {inp.name} as a supplier, code {code}.", {"name": inp.name, "code": code})


# --- change_customer, change_supplier ------------------------------------------------------------------

class ChangeParty(Input):
    name: Annotated[str | None, _mark("text")] = Field(default=None, min_length=1, max_length=200,
        description="The new name, if changed.")
    email: Annotated[str | None, _mark("text")] = Field(default=None, min_length=1, max_length=200,
        description="The new email, if changed.")
    city: Annotated[str | None, _mark("text")] = Field(default=None, min_length=1, max_length=100,
        description="The new city, if changed.")
    payment_days: int | None = Field(
        default=None, description="Days from the document date to the due date, e.g. 30, if changed.")

    @field_validator("name")
    @classmethod
    def _name(cls, value):
        from .core_contracts import _unquoted

        return _unquoted(value) if value is not None else None

    @field_validator("email")
    @classmethod
    def _email(cls, value):
        return AddCustomer._address(value)

    def takes_no_date(self, ctx: Ctx) -> bool:
        return True


class ChangeCustomer(ChangeParty):
    customer: Annotated[str, _mark("text")] = Field(min_length=1, max_length=200,
        description="The name of the customer to change.")
    new_customer: bool | None = Field(
        default=None, description="True renames to a new customer when a similar name exists; false refuses if one exists.")


class ChangeSupplier(ChangeParty):
    supplier: Annotated[str, _mark("text")] = Field(min_length=1, max_length=200,
        description="The name of the supplier to change.")
    new_supplier: bool | None = Field(
        default=None, description="True renames to a new supplier when a similar name exists; false refuses if one exists.")
    code: Annotated[str | None, _mark("text")] = Field(default=None, min_length=1, max_length=40,
        description="Supplier code, e.g. SUP-0007, if changed.")
    phone: Annotated[str | None, _mark("text")] = Field(default=None, min_length=1, max_length=40,
        description="Phone number, if changed.")
    tax_number: Annotated[str | None, _mark("text")] = Field(default=None, min_length=1, max_length=60,
        description="Tax number, as written, if changed.")
    currency: Annotated[str | None, _mark("text")] = Field(default=None, min_length=1, max_length=16,
        description="Billing currency, e.g. EUR, if changed.")
    on_hold: bool | None = Field(
        default=None, description="True stops buying from this supplier; false lifts it.")
    hold_until: dt.date | None = Field(
        default=None, description="The day buying opens again, YYYY-MM-DD, only with a hold.")


_CHANGE_FIELDS = {
    "customer": ("name", "email", "city", "payment_days"),
    "supplier": ("name", "email", "city", "payment_days", "code", "phone", "tax_number", "currency",
                 "on_hold", "hold_until"),
}


def _change_plan(ctx, inp, what):
    from .core_contracts import say

    row = {"customer": find_customer, "supplier": find_supplier}[what](ctx, getattr(inp, what))
    fields = _CHANGE_FIELDS[what]
    changes = {field: getattr(inp, field) for field in fields
               if getattr(inp, field) is not None and getattr(inp, field) != row[field]}
    if not any(getattr(inp, field) is not None for field in fields):
        raise Refusal(say("change_missing"), "change_missing")
    if "payment_days" in changes:
        _check_payment_days(changes["payment_days"])
    if what == "supplier":
        if "code" in changes:
            code = _sent_code(changes["code"])
            if code is None:
                del changes["code"]
            else:
                changes["code"] = code
                _check_supplier_code(ctx, code, but=row["id"])
        if "currency" in changes:
            currency = _sent_currency(changes["currency"])
            if currency is None:
                del changes["currency"]
            else:
                changes["currency"] = currency
                _check_currency(ctx, currency)
        hold_after = changes["on_hold"] if "on_hold" in changes else row["on_hold"]
        if "hold_until" in changes:
            if not hold_after:
                raise Refusal("A hold date needs a hold.", "bad_hold_date")
            if changes["hold_until"] <= ctx.today:
                raise Refusal("A hold date must be after today.", "bad_hold_date")
        if changes.get("on_hold") is False and row.get("hold_until") is not None:
            changes["hold_until"] = None  # lifting the hold clears the date
    near_record = None
    if "name" in changes:
        rows = customers(ctx) if what == "customer" else suppliers(ctx)
        rows = [r for r in rows if r["id"] != row["id"]]
        same = [r for r in rows if _same_name(inp.name, r["name"], False)]
        if same:
            raise Refusal(say(what + "_exists", name=same[0]["name"]), what + "_exists")
        near = _near(rows, inp.name)
        if near:
            r = near[0]
            answer = getattr(inp, "new_" + what)
            if answer is False:
                raise Refusal(say(what + "_exists", name=r["name"]), what + "_exists")
            near_record = r
    return row, changes, near_record


_CHANGE_LABELS = {"payment_days": "Payment days", "code": "Code", "phone": "Phone",
                  "tax_number": "Tax number", "currency": "Currency", "on_hold": "On hold",
                  "hold_until": "Hold until"}

def _audit_value(value):
    """An audit detail side: dates as ISO text, everything else as stored."""
    if isinstance(value, dt.date):
        return value.isoformat()
    return value


def _change_word(field: str, value, none: str) -> str:
    """One side of an old-to-new change line, in words: 0 days is "0", a hold is yes or no, a date reads as a date."""
    if value is None:
        return none
    if field == "on_hold":
        return "yes" if value else "no"
    if field == "hold_until":
        return display_day(value)
    return str(value)


def _preview_change(ctx, inp, what):
    from .core_contracts import NOTHING_POSTED, say

    row, changes, near = _change_plan(ctx, inp, what)
    sh = Shown(ctx.currency)
    sh.title(say("change_title", what=what))
    label = row["name"]
    if what == "customer":
        label = customer_label(ctx, row)
    elif what == "supplier":
        words, name = _core_words(row["name"]), _norm(row["name"])
        if any(other["id"] != row["id"] and
               (words & _core_words(other["name"]) or _distance(name, _norm(other["name"])) <= 2)
               for other in suppliers(ctx)):
            location = row.get("city") or row.get("email") or say("change_no_location")
            label = f"{label} ({location})"
    sh.line(say("change_" + what + "_label"), label)
    for field, value in changes.items():
        if field in _CHANGE_LABELS:
            sh.line(_CHANGE_LABELS[field],
                    f"{_change_word(field, row[field], say('change_none'))} → "
                    f"{_change_word(field, value, say('change_none'))}")
        else:
            sh.line(field.title(), f"{row[field] or say('change_none')} → {value}")
    if "name" in changes:
        sh.warning(say("change_name_warning"))
    if "email" in changes:
        sh.warning(say("change_email_warning"))
    if near is not None:
        sh.warning(f"{near['name']} is already a {what}; this renames {row['name']} to {inp.name} as another one.")
    sh.book(NOTHING_POSTED)
    return Preview(sh.card(), state_token(row["id"], json.dumps(changes, sort_keys=True, default=str),
                                          *(row[field] for field in changes)))


def _read_set_change(ctx, inp, what):
    row, _, _ = _change_plan(ctx, inp, what)
    return [("party", row["id"])]


def _commit_change(ctx, inp, key, what):
    from .core_contracts import say

    row, changes, _ = _change_plan(ctx, inp, what)
    values = dict(changes)
    if "city" in values:
        values["city_key"] = text_key(values["city"])
    if values:
        ctx.conn.execute(m.party.update().where(m.party.c.company_id == ctx.company_id,
            m.party.c.id == row["id"]).values(name=values.get("name", row["name"]), email=values.get("email", row["email"]),
                     city=values.get("city", row["city"]), city_key=values.get("city_key", row["city_key"]),
                     code=values.get("code", row["code"]), phone=values.get("phone", row["phone"]),
                     tax_number=values.get("tax_number", row["tax_number"]),
                     currency=values.get("currency", row["currency"]),
                     payment_days=values.get("payment_days", row["payment_days"]),
                     on_hold=values.get("on_hold", row["on_hold"]),
                     hold_until=values.get("hold_until", row["hold_until"])))
    detail = {field: {"old": _audit_value(row[field]), "new": _audit_value(value)}
              for field, value in changes.items()}
    if "city" in changes:
        detail["city_key"] = {"old": row["city_key"], "new": text_key(changes["city"])}
    audit(ctx, "change_" + what, "party", row["id"], detail=detail)
    return Result(say("change_done", what=what), {"name": changes.get("name", row["name"])})


def _change_contract(what, model):
    return WriteContract("change_" + what, "core", "write",
        f"Change the {what}.", model,
        preview=lambda ctx, inp: _preview_change(ctx, inp, what),
        commit=lambda ctx, inp, key: _commit_change(ctx, inp, key, what),
        read_set=lambda ctx, inp: _read_set_change(ctx, inp, what), find_by_operation_key=_committed,
        plain=f"change {what}s",
        planned_name=f"changing a {what}", moves_money=False,
        no_date_reason={"en": f"changing a {what} posts nothing."}, policy_class="routine")


# --- contracts ---------------------------------------------------------------------------------------

ADD_CUSTOMER = WriteContract("add_customer", "core", "write",
              "Add a new customer with a name, email and city.",
              AddCustomer, preview=preview_add_customer, commit=commit_add_customer,
              find_by_operation_key=_committed, read_set=read_set_add_customer,
              plain="add customers", planned_name="adding a customer", moves_money=False,
              no_date_reason={"en": "adding a customer posts nothing."}, policy_class="routine")


ADD_SUPPLIER = WriteContract("add_supplier", "core", "write",
              "Add a new supplier with a name, email and city.",
              AddSupplier, preview=preview_add_supplier, commit=commit_add_supplier,
              find_by_operation_key=_committed, read_set=read_set_add_supplier,
              plain="add suppliers", planned_name="adding a supplier", moves_money=False,
              no_date_reason={"en": "adding a supplier posts nothing."}, policy_class="routine")


LIST_CUSTOMERS = Contract("list_customers", "core", "read", "List customers, or find one by name. Request a page to see more.",
         ListMasters, run=list_customers,
         plain="list customers", planned_name="listing customers")
LIST_SUPPLIERS = Contract("list_suppliers", "core", "read", "List suppliers, or find one by name. Request a page to see more.",
         ListMasters, run=list_suppliers,
         plain="list suppliers", planned_name="listing suppliers")


CHANGE_CUSTOMER = _change_contract("customer", ChangeCustomer)

CHANGE_SUPPLIER = _change_contract("supplier", ChangeSupplier)
