"""Customers and suppliers from a held spreadsheet file.

One module for both kinds; they differ by the vocabulary and the party kind.
Each file gets one card; nothing posts. Rows become parties, and each old id
links to its new party.
"""
from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass, field
from typing import Literal

from pydantic import Field as PydanticField
from pydantic import field_validator as pydantic_validator

from erpclaw_core.codes import next_code, peek_code
from erpclaw_core.common import Ctx, Refusal
from erpclaw_core.contracts import Input, Preview, Result, Shown, WriteContract
from erpclaw_core.declarations import ToolPlace
from erpclaw_core.ledger import lock_chain
from erpclaw_core.masters import _near, _norm, _same_name, customers, suppliers
from erpclaw_core.outcomes import committed_result
from erpclaw_core.party_contracts import AddCustomer, AddSupplier, party_plan

from .batches import check_new_file, record
from .card import (
    SOURCE_DEFAULT,
    SOURCE_DESCRIPTION,
    column_map_field,
    file_field,
    head,
    nothing_posted,
    rows,
)
from .column_map import Field, add_party, check_map, check_old_id_and_link, typed_rows
from .csv_file import parse_csv
from .held import held_file

CUSTOMER_VOCAB = {
    "customer": Field(name="customer", kind="text", required=True, length=200),
    "email": Field(name="email", kind="text", required=False, length=200),
    "city": Field(name="city", kind="text", required=False, length=100),
    "payment_days": Field(name="payment_days", kind="whole", required=False),
    "old_id": Field(name="old_id", kind="text", required=False, length=200),
}

SUPPLIER_VOCAB = {
    "supplier": Field(name="supplier", kind="text", required=True, length=200),
    "email": Field(name="email", kind="text", required=False, length=200),
    "city": Field(name="city", kind="text", required=False, length=100),
    "payment_days": Field(name="payment_days", kind="whole", required=False),
    "code": Field(name="code", kind="text", required=False, length=40),
    "phone": Field(name="phone", kind="text", required=False, length=40),
    "tax_number": Field(name="tax_number", kind="text", required=False, length=60),
    "currency": Field(name="currency", kind="text", required=False, length=16),
    "old_id": Field(name="old_id", kind="text", required=False, length=200),
}


class ImportCustomers(Input):
    file: str = file_field()
    source: Literal["spreadsheet"] = PydanticField(
        default=SOURCE_DEFAULT, description=SOURCE_DESCRIPTION
    )
    column_map: dict[str, str] = column_map_field()

    @pydantic_validator("column_map", mode="before")
    @classmethod
    def _order_map(cls, values):
        """A column map with its keys in order, so the card reads the same at approval."""
        return dict(sorted(values.items())) if isinstance(values, dict) else values

    def takes_no_date(self, ctx: Ctx) -> bool:
        """Importing customers posts nothing, so it takes no date."""
        return True


class ImportSuppliers(Input):
    file: str = file_field()
    source: Literal["spreadsheet"] = PydanticField(
        default=SOURCE_DEFAULT, description=SOURCE_DESCRIPTION
    )
    column_map: dict[str, str] = column_map_field()

    @pydantic_validator("column_map", mode="before")
    @classmethod
    def _order_map(cls, values):
        """A column map with its keys in order, so the card reads the same at approval."""
        return dict(sorted(values.items())) if isinstance(values, dict) else values

    def takes_no_date(self, ctx: Ctx) -> bool:
        """Importing suppliers posts nothing, so it takes no date."""
        return True


def _token(*parts) -> str:
    return hashlib.sha256("|".join(str(p) for p in parts).encode()).hexdigest()


def _model_error(row_no: int, exc: Exception) -> Refusal:
    """A hand model's failure as an import_row refusal in the model's own words."""
    message = str(exc)
    if hasattr(exc, "errors"):
        try:
            errors = exc.errors()  # type: ignore[attr-defined]
            if errors:
                message = str(errors[0].get("msg", message))
        except Exception:  # noqa: BLE001 - fall back to the full message
            pass
    for prefix in ("Value error, ", "value_error, "):
        if message.startswith(prefix):
            message = message[len(prefix):]
            break
    if message and message[-1] not in ".!?":
        message += "."
    return Refusal(f"Row {row_no}: {message}", "import_row", field="file")


@dataclass
class _Row:
    number: int
    name: str
    email: str | None = None
    city: str | None = None
    payment_days: int | None = None
    old_id: str | None = None
    code: str | None = None
    phone: str | None = None
    tax_number: str | None = None
    currency: str | None = None


@dataclass
class _Plan:
    header: list[str]
    sha: str
    rows: list[_Row]
    warnings: list[str] = field(default_factory=list)
    codes: list[str] = field(default_factory=list)


def _text(values: dict, key: str) -> str | None:
    value = values.get(key)
    return value if isinstance(value, str) else None


def _whole(values: dict, key: str) -> int | None:
    value = values.get(key)
    return value if isinstance(value, int) and not isinstance(value, bool) else None


def _plan(ctx: Ctx, kind: str, source: str, column_map: dict[str, str], held) -> _Plan:
    """The held file checked end to end: parse, map, dedup, then each row."""
    is_customer = kind == "customer"
    required = "customer" if is_customer else "supplier"
    vocab = CUSTOMER_VOCAB if is_customer else SUPPLIER_VOCAB
    action = "import_movein_customers" if is_customer else "import_movein_suppliers"
    parsed = parse_csv(held)
    check_map(vocab, parsed.header, column_map)
    check_new_file(ctx, held)
    typed = typed_rows(ctx, parsed, vocab, column_map)
    book_rows = customers(ctx) if is_customer else suppliers(ctx)
    plan = _Plan(header=list(parsed.header), sha=held.sha256, rows=[])
    seen_names: list[str] = []
    seen_old: dict[str, str] = {}
    seen_codes: set[str] = set()
    for typed_row in typed.rows:
        row_no = typed_row.number
        values = typed_row.values
        name_sent = _text(values, required) or ""
        try:
            if is_customer:
                checked = AddCustomer(
                    name=name_sent,
                    email=_text(values, "email"),
                    city=_text(values, "city"),
                    payment_days=_whole(values, "payment_days"),
                )
            else:
                checked = AddSupplier(
                    name=name_sent,
                    email=_text(values, "email"),
                    city=_text(values, "city"),
                    code=_text(values, "code"),
                    phone=_text(values, "phone"),
                    tax_number=_text(values, "tax_number"),
                    currency=_text(values, "currency"),
                    payment_days=_whole(values, "payment_days"),
                )
        except Refusal as exc:
            raise Refusal(f"Row {row_no}: {exc.message}", "import_row", field="file") from None
        except Exception as exc:  # noqa: BLE001 - every model failure names its row
            raise _model_error(row_no, exc) from None
        try:
            near_book = party_plan(ctx, checked, caller=action)
        except Refusal as exc:
            raise Refusal(f"Row {row_no}: {exc.message}", "import_row", field="file") from None
        name = checked.name
        if any(_same_name(name, earlier, False) for earlier in seen_names):
            raise Refusal(f"Row {row_no}: {_norm(name)} appears twice in this file.", "party_twice")
        old_id = _text(values, "old_id")
        if old_id is not None:
            check_old_id_and_link(
                ctx, row_no=row_no, kind=kind, source=source,
                old_id=old_id, label=name, seen=seen_old,
            )
        if not is_customer and isinstance(checked.code, str):
            folded = checked.code.casefold()
            if folded in seen_codes:
                raise Refusal(
                    f"Row {row_no}: {checked.code} is already a supplier code.",
                    "import_row", field="file",
                )
            seen_codes.add(folded)
        near_name = near_book["name"] if near_book is not None else None
        if near_name is None and seen_names:
            earlier = _near([{"name": item} for item in seen_names], name)
            near_name = earlier[0]["name"] if earlier else None
        if near_name is not None:
            plan.warnings.append(
                f"Row {row_no}: {near_name} is already a {required}; "
                f"this adds {name} as another one."
            )
        seen_names.append(name)
        currency = None
        if not is_customer and isinstance(checked.currency, str) and checked.currency.strip():
            currency = checked.currency.strip().upper()
        plan.rows.append(_Row(
            number=row_no, name=name, email=checked.email, city=checked.city,
            payment_days=checked.payment_days, old_id=old_id,
            code=checked.code if not is_customer else None,
            phone=checked.phone if not is_customer else None,
            tax_number=checked.tax_number if not is_customer else None,
            currency=currency,
        ))
    if not is_customer:
        missing = [item for item in plan.rows if not item.code]
        if missing:
            taken = {str(item.get("code") or "").casefold() for item in book_rows if item.get("code")}
            taken |= {item.code.casefold() for item in plan.rows if item.code}
            plan.codes = _peek_many(ctx, len(missing), taken)
    return plan


def _peek_many(ctx: Ctx, count: int, taken: set[str]) -> list[str]:
    """The next free supplier codes without taking them, for the card."""
    out: list[str] = []
    claimed = set(taken)
    while len(out) < count:
        code = peek_code(ctx, "SUP", lambda c: c.casefold() in claimed)
        out.append(code)
        claimed.add(code.casefold())
    return out


def _render(row: _Row, is_customer: bool) -> str:
    parts = [row.name]
    if row.email:
        parts.append(row.email)
    if row.city:
        parts.append(row.city)
    if not is_customer:
        if row.code:
            parts.append(f"code {row.code}")
        if row.phone:
            parts.append(f"phone {row.phone}")
        if row.tax_number:
            parts.append(f"tax number {row.tax_number}")
        if row.currency:
            parts.append(row.currency)
    if row.payment_days is not None:
        parts.append(f"{row.payment_days} days")
    if row.old_id:
        parts.append(f"old id {row.old_id}")
    return ", ".join(parts)


def _preview(ctx: Ctx, kind: str, inp: ImportCustomers | ImportSuppliers) -> Preview:
    is_customer = kind == "customer"
    plural = "customers" if is_customer else "suppliers"
    held = held_file(ctx, inp.file)
    plan = _plan(ctx, kind, inp.source, inp.column_map, held)
    sh = Shown(ctx.currency)
    sh.title(f"Import {plural}")
    head(sh, file=inp.file, kind=plural, source=inp.source,
         column_map=inp.column_map, header=plan.header, count=len(plan.rows))
    if plan.codes:
        first, last = plan.codes[0], plan.codes[-1]
        if len(plan.codes) == 1:
            sh.line("Codes", f"{first} (the next supplier code)")
        else:
            sh.line("Codes", f"{first} to {last} (the next supplier codes)")
    rows(sh, plan.rows, lambda item: _render(item, is_customer))
    for warning in plan.warnings:
        sh.warning(warning)
    nothing_posted(sh)
    return Preview(sh.card(), _token(inp.file, inp.source, json.dumps(inp.column_map, sort_keys=True),
                                     plan.sha, json.dumps([item.__dict__ for item in plan.rows], sort_keys=True,
                                                          default=str),
                                     json.dumps(plan.warnings), json.dumps(plan.codes)))


def _commit(ctx: Ctx, kind: str, inp: ImportCustomers | ImportSuppliers, key: str) -> Result:
    is_customer = kind == "customer"
    plural = "customers" if is_customer else "suppliers"
    singular = "customer" if is_customer else "supplier"
    lock_chain(ctx)
    held = held_file(ctx, inp.file)
    plan = _plan(ctx, kind, inp.source, inp.column_map, held)
    file_codes = {str(item.code).casefold() for item in plan.rows if item.code}
    parties: list[str] = []
    seen_link: dict[str, str] = {}
    for row in plan.rows:
        if is_customer:
            pid = add_party(ctx, kind, row.name, file=inp.file, email=row.email,
                            city=row.city, payment_days=row.payment_days)
        else:
            if row.code is not None:
                code = row.code
            else:
                def _taken(candidate: str, _sent: frozenset[str] = frozenset(file_codes)) -> bool:
                    if candidate.casefold() in _sent:
                        return True
                    return any((item.get("code") or "").casefold() == candidate.casefold()
                               for item in suppliers(ctx))

                code = next_code(ctx, "SUP", _taken)
            pid = add_party(ctx, kind, row.name, file=inp.file, email=row.email,
                            city=row.city, payment_days=row.payment_days, code=code,
                            phone=row.phone, tax_number=row.tax_number, currency=row.currency)
        if row.old_id:
            check_old_id_and_link(ctx, row_no=row.number, kind=kind, source=inp.source,
                                  old_id=row.old_id, label=row.name,
                                  seen=seen_link, local_id=pid)
        parties.append(pid)
    entries = [{"row_no": item.number, "old_ref": item.old_id, "local_kind": kind,
                "local_id": pid, "label": item.name}
               for item, pid in zip(plan.rows, parties)]
    number = record(ctx, plural, held, inp.source, inp.column_map, entries, operation_key=key)
    count = len(plan.rows)
    word = singular if count == 1 else plural
    return Result(f"Imported {count} {word} from {inp.file} as batch {number}.",
                  {"batch": number, "count": count})


def preview_import_customers(ctx: Ctx, inp: ImportCustomers) -> Preview:
    return _preview(ctx, "customer", inp)


def commit_import_customers(ctx: Ctx, inp: ImportCustomers, key: str) -> Result:
    return _commit(ctx, "customer", inp, key)


def found_import_customers(ctx: Ctx, key: str) -> Result | None:
    return committed_result(ctx, key, contract="import_movein_customers")


def read_set_import_customers(ctx: Ctx, inp: ImportCustomers) -> list[tuple[str, str]]:
    return [("company", ctx.company_id)] + [("party", item["id"]) for item in customers(ctx)]


def preview_import_suppliers(ctx: Ctx, inp: ImportSuppliers) -> Preview:
    return _preview(ctx, "supplier", inp)


def commit_import_suppliers(ctx: Ctx, inp: ImportSuppliers, key: str) -> Result:
    return _commit(ctx, "supplier", inp, key)


def found_import_suppliers(ctx: Ctx, key: str) -> Result | None:
    return committed_result(ctx, key, contract="import_movein_suppliers")


def read_set_import_suppliers(ctx: Ctx, inp: ImportSuppliers) -> list[tuple[str, str]]:
    return [("company", ctx.company_id)] + [("party", item["id"]) for item in suppliers(ctx)]


IMPORT_CUSTOMERS = WriteContract(
    "import_movein_customers", "move_in", "write",
    "Import customers from a held CSV file. Call movein_file_header first to see the file's "
    "columns, then map each column you use to one field: customer (required), email, city, "
    "payment_days, old_id. Nothing posts; each row becomes a customer, and each old id links "
    "to its new customer.",
    ImportCustomers, preview=preview_import_customers, commit=commit_import_customers,
    find_by_operation_key=found_import_customers, read_set=read_set_import_customers,
    moves_money=False, no_date_reason={"en": "Importing customers posts nothing."})

IMPORT_SUPPLIERS = WriteContract(
    "import_movein_suppliers", "move_in", "write",
    "Import suppliers from a held CSV file. Call movein_file_header first to see the file's "
    "columns, then map each column you use to one field: supplier (required), email, city, "
    "payment_days, code, phone, tax_number, currency, old_id. Nothing posts; each row becomes "
    "a supplier with the next supplier code when no code column is mapped, and each old id "
    "links to its new supplier.",
    ImportSuppliers, preview=preview_import_suppliers, commit=commit_import_suppliers,
    find_by_operation_key=found_import_suppliers, read_set=read_set_import_suppliers,
    moves_money=False, no_date_reason={"en": "Importing suppliers posts nothing."})

CONTRACTS = [IMPORT_CUSTOMERS, IMPORT_SUPPLIERS]

DECLARES = {"tool_areas": {"import_movein_customers": ToolPlace(area="move_in", place=20),
                           "import_movein_suppliers": ToolPlace(area="move_in", place=30)}}
