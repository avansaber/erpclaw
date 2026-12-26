"""Equipment cards and list, including the active serial rule."""
from contextlib import contextmanager

from pydantic import Field, model_validator
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError

from erpclaw_core import models as m
from erpclaw_core.common import Ctx, Refusal, new_id, now
from erpclaw_core.contracts import Contract, Input, Preview, Result, Shown, WriteContract, state_token
from erpclaw_core.masters import customer_label, find_customer, find_item
from erpclaw_core.numbering import next_number
from erpclaw_core.plugins import call_service
from erpclaw_core.outcomes import committed_result

from ..tables import ACTIVE_SERIAL_INDEX, equipment
from . import Name, Note, Number, RecordInput

ADD = "add_equipment"
CHANGE = "change_equipment"
NO_DATE = {"en": "saving equipment posts nothing."}


class AddEquipment(RecordInput):
    name: Name
    customer: Name = Field(description="The customer's name.")
    item: Name | None = Field(default=None, description="The item's name, if recorded in these books.")
    serial: str | None = Field(default=None, min_length=1, max_length=200, description="The serial as text.")
    note: Note | None = None


class ChangeEquipment(RecordInput):
    equipment: Number = Field(description="The equipment's EQ number.")
    name: Name | None = None
    customer: Name | None = Field(default=None, description="The new customer's name.")
    item: str | None = Field(default=None, max_length=200, description="The new item's name, or empty to clear it.")
    serial: str | None = Field(default=None, max_length=200, description="The new serial as text, or empty to clear it.")
    note: Note | None = Field(default=None, description="The new note, or empty to clear it.")
    active: bool | None = None

    @model_validator(mode="after")
    def change_given(self):
        if all(value is None for value in self.model_dump(exclude={"equipment"}).values()):
            raise Refusal("Say what to change on the equipment record.", "missing_field")
        return self


class ListEquipment(Input):
    customer: Name | None = Field(default=None, description="The exact customer name to list.")
    active: bool | None = Field(default=None, description="List only active records or only inactive records.")


def find_equipment(ctx: Ctx, number: str) -> dict:
    row = ctx.conn.execute(select(equipment).where(
        equipment.c.company_id == ctx.company_id, equipment.c.number == number.upper())).mappings().one_or_none()
    if row is None:
        raise Refusal(f"No equipment record named {number}.", "maint_unknown_equipment", field="equipment")
    return dict(row)


def active_equipment(ctx: Ctx, number: str) -> dict:
    row = find_equipment(ctx, number)
    if not row["active"]:
        raise Refusal(f"Equipment {row['number']} is not active.", "maint_equipment_inactive", field="equipment")
    return row


def _item(ctx: Ctx, name: str) -> dict:
    try:
        return find_item(ctx, name)
    except Refusal as exc:
        if exc.code != "item_unknown":
            raise
        raise Refusal(exc.message, "maint_unknown_item", field="item") from None


def _master_by_id(ctx: Ctx, table, key: str) -> dict:
    return dict(ctx.conn.execute(select(table).where(
        table.c.company_id == ctx.company_id, table.c.id == key)).mappings().one())


def _duplicate(item: str, serial: str) -> Refusal:
    return Refusal(f"{item} with serial {serial} already has an equipment record.",
                   "maint_duplicate_serial", field="serial")


def _plan(ctx: Ctx, inp: AddEquipment | ChangeEquipment):
    before = find_equipment(ctx, inp.equipment) if isinstance(inp, ChangeEquipment) else {}
    customer = (find_customer(ctx, inp.customer) if inp.customer is not None
                else _master_by_id(ctx, m.party, before["customer_id"]))
    item = None
    if inp.item:
        item = _item(ctx, inp.item)
    elif inp.item is None and before.get("item_id"):
        item = _master_by_id(ctx, m.item, before["item_id"])
    serial = (before.get("serial") if inp.serial is None else inp.serial) or None
    active = inp.active if isinstance(inp, ChangeEquipment) and inp.active is not None else before.get("active", True)
    note = (before.get("note") if inp.note is None else inp.note) or None

    rows = [("party", customer["id"])]
    if before:
        rows.append((equipment.name, before["id"]))
    if item:
        rows.append(("item", item["id"]))
    if serial:
        if item is None:
            raise Refusal("Name the item that has this serial number.", "maint_serial_no_item", field="item")
        if not item["serial_tracked"]:
            raise Refusal(f"{item['name']} is not tracked by serial number.", "maint_item_not_serial_tracked",
                          field="serial")
        match = select(equipment.c.id).where(
            equipment.c.company_id == ctx.company_id, equipment.c.item_id == item["id"],
            equipment.c.serial == serial, equipment.c.active.is_(True))
        if before:
            match = match.where(equipment.c.id != before["id"])
        other = ctx.conn.execute(match).scalar_one_or_none()
        if other is not None:
            if active:
                raise _duplicate(item["name"], serial)
            rows.append((equipment.name, other))

    values = {"name": inp.name if inp.name is not None else before["name"], "customer_id": customer["id"],
              "item_id": item["id"] if item else None, "serial": serial, "note": note, "active": active}
    return before, values, customer, item, rows


def _view(number, values, customer, item) -> dict:
    return {"number": number, "name": values["name"], "customer": customer["name"],
            "item": item["name"] if item else None, "serial": values["serial"], "active": values["active"]}


def _received(ctx: Ctx, item_id: str, serial: str) -> bool:
    """Whether stock holds a unit of the item with that number; true when stock is off, which says nothing."""
    try:
        return call_service(ctx, "maintenance", "stock.serial_status",
                            {"item_id": item_id, "serial": serial})["known"]
    except Refusal as refusal:
        if refusal.code != "plugin_not_enabled":
            raise
        return True


def _preview(ctx: Ctx, inp: AddEquipment | ChangeEquipment) -> Preview:
    before, values, customer, item, rows = _plan(ctx, inp)
    sh = Shown(ctx.currency)
    sh.title("Change an equipment record" if before else "Add an equipment record")
    if before:
        sh.line("Equipment", before["number"])
    sh.line("Name", values["name"])
    sh.line("Customer", customer_label(ctx, customer))
    sh.line("Item", item["name"] if item else "None")
    sh.line("Serial", values["serial"] or "None")
    if values["serial"] and item and not _received(ctx, item["id"], values["serial"]):
        sh.warning(f"No unit of {item['name']} was ever received with serial {values['serial']}. "
                   "Check the number; the record is saved as you wrote it.")
    sh.line("Status", "Active" if values["active"] else "Inactive")
    if values["note"] is not None or inp.note is not None:
        sh.line("Note", values["note"] or "None")
    sh.book("Nothing is posted.")
    return Preview(sh.card(), state_token(before, values, rows))


def _read_set(ctx: Ctx, inp: AddEquipment | ChangeEquipment) -> list[tuple[str, str]]:
    return _plan(ctx, inp)[-1]


@contextmanager
def _check_serial_at_save(item: dict | None, serial: str | None):
    # The unique index also covers a serial taken after the read-set check.
    try:
        yield
    except IntegrityError as exc:
        if getattr(getattr(exc.orig, "diag", None), "constraint_name", None) != ACTIVE_SERIAL_INDEX:
            raise
        raise _duplicate(item["name"], serial) from None


def _commit_add(ctx: Ctx, inp: AddEquipment, key: str) -> Result:
    _, values, customer, item, _ = _plan(ctx, inp)
    number = next_number(ctx, "EQ", ctx.today)
    with _check_serial_at_save(item, values["serial"]):
        ctx.conn.execute(equipment.insert().values(
            id=new_id(), company_id=ctx.company_id, number=number, created_at=now(), **values))
    return Result(f"Added equipment {number} for {customer['name']}.", _view(number, values, customer, item))


def _commit_change(ctx: Ctx, inp: ChangeEquipment, key: str) -> Result:
    before, values, customer, item, _ = _plan(ctx, inp)
    with _check_serial_at_save(item, values["serial"]):
        ctx.conn.execute(equipment.update().where(
            equipment.c.company_id == ctx.company_id, equipment.c.id == before["id"]).values(
                name=values["name"], customer_id=values["customer_id"], item_id=values["item_id"],
                serial=values["serial"], note=values["note"], active=values["active"]))
    number = before["number"]
    return Result(f"Changed equipment {number}.", _view(number, values, customer, item))


def _run_list(ctx: Ctx, inp: ListEquipment) -> Result:
    e = equipment.c
    p, i = m.party.c, m.item.c
    query = select(e.number, e.name, p.name.label("customer"), i.name.label("item"), e.serial, e.active).join(
        m.party, (p.company_id == e.company_id) & (p.id == e.customer_id)).outerjoin(
        m.item, (i.company_id == e.company_id) & (i.id == e.item_id)).where(
        e.company_id == ctx.company_id).order_by(e.number)
    if inp.customer is not None:
        query = query.where(p.name == inp.customer)
    if inp.active is not None:
        query = query.where(e.active == inp.active)
    rows = [dict(row) for row in ctx.conn.execute(query).mappings()]
    lines = []
    for row in rows:
        details = [row["customer"], row["item"], row["serial"], "active" if row["active"] else "inactive"]
        lines.append(f"{row['number']} {row['name']} ({', '.join(detail for detail in details if detail)})")
    return Result("\n".join(lines) or "No equipment records match.", {"count": len(rows), "rows": rows})


CONTRACTS = [
    WriteContract(ADD, "maintenance", "write", "Add equipment for a customer, with its item and serial if known.",
                  AddEquipment, preview=_preview, commit=_commit_add, read_set=_read_set,
                  find_by_operation_key=lambda ctx, key: committed_result(ctx, key, contract=ADD),
                  policy_class="ask", moves_money=False, no_date_reason=NO_DATE),
    Contract("list_equipment", "maintenance", "read", "List equipment records by customer and active status.",
             ListEquipment, run=_run_list),
    WriteContract(CHANGE, "maintenance", "write",
                  "Change an equipment record by EQ number, including taking it out of service or reactivating it.",
                  ChangeEquipment, preview=_preview, commit=_commit_change, read_set=_read_set,
                  find_by_operation_key=lambda ctx, key: committed_result(ctx, key, contract=CHANGE),
                  policy_class="ask", moves_money=False, no_date_reason=NO_DATE),
]
