"""Preview and save immutable bills of materials, each revision with its optional operations list, and the
operations the list and the read of the bills of materials show, priced at today's rates."""
import dataclasses
import hashlib
import json
import re
from collections import Counter, defaultdict
from typing import Literal

from pydantic import Field
from sqlalchemy import select

from erpclaw_core import masters, models as m
from erpclaw_core.common import Refusal, new_id, now
from erpclaw_core.contracts import Contract, Input, Preview, Result, Shown, WriteContract
from erpclaw_core.plugins import call_service
from erpclaw_manufacturing import tables as t
from erpclaw_manufacturing.contracts.operation import center_of, find_operation, minutes as parse_minutes
from erpclaw_manufacturing.contracts.work_center import ExactText, usable_center
from erpclaw_manufacturing.operation_price import revision_operations

LANGUAGE = "en"
TEXT = {"en": {
    "empty": "Add at least one component to the bill of materials.",
    "self": "The finished item cannot also be a component.",
    "duplicate": "A component appears more than once. Which quantity should I keep?",
    "quantity": "The qty {value} is not a valid positive quantity with at most four decimal places. What quantity should I use?",
    "conflict": "This save key was already used for a different bill of materials.",
    "title": "Save bill of materials", "finished": "Finished item", "warehouse": "Warehouse",
    "component": "Component", "stock": "On hand", "book": "Saving this bill moves no stock and posts nothing.",
    "saved": "Saved the bill of materials.", "change": "Change",
    "change_detail": "{name}: {before} to {after}", "none": "none",
    "cycle": "{loop} would make a loop: {finished} is already inside {component}.",
    "operation": "Operation",
    "per_unit": "{sequence}. {operation} on {work_center}: {minutes} minutes for one unit",
    "per_order": "{sequence}. {operation} on {work_center}: {minutes} minutes once per order",
    "operations_head": "Operations ({count}), at today's rates:",
    "cost_unit": "{sequence}. {operation} on {work_center}: {minutes} minutes, {cost} {currency} a unit",
    "cost_order": "{sequence}. {operation} on {work_center}: {minutes} minutes, {cost} {currency} once per order",
    "with_mode": "{line}, {mode}",
    "mode_change": "{line} costing: {before} to {after}",
    "removed_operation": "Removed {line}",
    "operation_line": "{sequence}. {operation} on {work_center} (line {line_no})",
    "ambiguous_operation": "Give operation {sequence}, {operation}, a distinct sequence or name.",
}}


def say(key, **values):
    return TEXT[LANGUAGE][key].format(**values)


class Component(Input):
    component: str
    qty: str


class BomOperation(Input):
    operation: str = Field(min_length=1, max_length=100,
                           description="The operation's name: a saved operation, or a step named only here.")
    sequence: int | None = Field(default=None, ge=1, le=9999,
                                 description="Its place in the order of work. Leave out to keep the order sent.")
    work_center: str | None = Field(default=None, max_length=100,
                                    description="The work center it runs on. Leave out to take the saved "
                                                "operation's own.")
    minutes: ExactText | None = Field(default=None, max_length=40,
                                      description="Its minutes for one unit, or for the whole order when it is "
                                                  "fixed-time, as exact text. Leave out to take the saved "
                                                  "operation's own.")
    fixed_time: bool = Field(default=False,
                             description="true when its time is taken once for an order whatever the quantity, as "
                                         "a setup is.")
    mode: Literal["planned", "actual"] = Field(
        default="planned", description="Take planned cost into finished goods by default. Use actual to take logged cost.")


class Bom(Input):
    finished_item: str
    warehouse: str
    lines: list[Component]
    operations: list[BomOperation] = Field(
        default_factory=list,
        description="The operations that make one unit, in order, only if the owner named any.")

    def takes_no_date(self, ctx):
        return True


QTY = r'(?:0|[1-9][0-9]{0,13})(?:\.[0-9]{1,4})?'


def item_id(ctx, said: str) -> str:
    """The company's item the text names: its id as given, or its name as the books match names. A text that names
    no item stays as it was said, so the stock check refuses it in its own words; two items that fit are asked."""
    if ctx.conn.execute(select(m.item.c.id).where(m.item.c.company_id == ctx.company_id,
                                                  m.item.c.id == said)).first() is not None:
        return said
    try:
        return masters.find_item(ctx, said)["id"]
    except Refusal as refused:
        if refused.code == "item_unknown":
            return said
        raise


def warehouse_id(ctx, item: str, said: str) -> str:
    """The company's warehouse the text names, by id or by name, from the warehouses stock lists for the item; a
    text that names none stays as it was said, so the stock check refuses it in its own words."""
    found = call_service(ctx, "manufacturing", "stock.stock_on_hand", {"item": item})
    rows = [{"id": w["warehouse"], "name": w["name"]} for w in found["warehouses"]]
    if any(r["id"] == said for r in rows):
        return said
    try:
        return masters.match_noted(ctx, rows, said, "warehouse")["id"]
    except Refusal as refused:
        if refused.code == "warehouse_unknown":
            return said
        raise


def latest_revision(ctx, finished: str, *, before: int | None = None):
    """The finished item's latest revision (or its latest below `before`), or None."""
    q = select(t.revision).where(t.revision.c.company_id == ctx.company_id, t.revision.c.finished_item_id == finished)
    if before is not None:
        q = q.where(t.revision.c.rev_no < before)
    return ctx.conn.execute(q.order_by(t.revision.c.rev_no.desc()).limit(1)).mappings().first()


def revision_lines(ctx, rev_id: str) -> list:
    return ctx.conn.execute(select(t.line).where(t.line.c.company_id == ctx.company_id,
        t.line.c.rev_id == rev_id).order_by(t.line.c.line_no)).mappings().all()


def find_loop(ctx, finished: str, components: list[str]) -> list[str] | None:
    """The chain of items that leads from the finished item through a component's own bills of materials (each
    item's latest revision) back to the finished item, or None. Each item is walked once, so a loop already in the
    books cannot make the walk run forever."""
    seen: set[str] = set()

    def walk(item: str, path: list[str]) -> list[str] | None:
        if item in seen:
            return None
        seen.add(item)
        rev = latest_revision(ctx, item)
        for part in [] if rev is None else [r["component_item_id"] for r in revision_lines(ctx, rev["id"])]:
            if part == finished:
                return [*path, part]
            found = walk(part, [*path, part])
            if found:
                return found
        return None

    for component in components:
        found = walk(component, [finished, component])
        if found:
            return found
    return None


def item_names(ctx, ids) -> dict[str, str]:
    return dict(ctx.conn.execute(select(m.item.c.id, m.item.c.name).where(
        m.item.c.company_id == ctx.company_id, m.item.c.id.in_(list(ids)))).all())


def resolved(ctx, inp) -> tuple[str, str, list[tuple[str, str]]]:
    """The finished item, the warehouse and each line's component as ids, each named by id or by name."""
    finished = item_id(ctx, inp.finished_item)
    parts = [(item_id(ctx, x.component), x.qty) for x in inp.lines]
    return finished, warehouse_id(ctx, finished, inp.warehouse), parts


def resolved_operations(ctx, said: list[BomOperation]) -> list[dict]:
    """Each operation line as it will be stored: its work center (the line's own, else its saved operation's),
    which a new revision may use, and its minutes (the line's own, else its saved operation's)."""
    out = []
    for n, x in enumerate(said, 1):
        saved = find_operation(ctx, x.operation)
        center = center_of(ctx, x.work_center or (saved["default_work_center_id"] if saved else None),
                           find=usable_center)
        given = x.minutes if x.minutes is not None else (saved["default_minutes"] if saved else None)
        out.append({"line_no": n, "sequence": x.sequence or n,
                    "operation": saved["name"] if saved else x.operation,
                    "operation_id": saved["id"] if saved else None, "work_center_id": center["id"],
                    "work_center": center["name"], "minutes": parse_minutes(given), "fixed_time": x.fixed_time,
                    "mode": x.mode})
    return out


def _operation_key(row):
    return row["sequence"], row["operation"], row["work_center_id"]


def _check_selectors(steps, previous):
    sequences = Counter(x["sequence"] for x in steps)
    names = Counter(x["operation"] for x in steps)
    carried = Counter(_operation_key(x) for x in previous)
    for x in steps:
        key = _operation_key(x)
        sequence, name = x["sequence"], x["operation"]
        if sequences[sequence] > 1 and names[name] > 1:
            if carried[key] == 0:
                raise Refusal(say("ambiguous_operation", sequence=sequence, operation=name), "mfg_operation_ambiguous")
            carried[key] -= 1


def operation_text(x: dict) -> str:
    return say("per_order" if x["fixed_time"] else "per_unit", sequence=x["sequence"], operation=x["operation"],
               work_center=x["work_center"], minutes=x["minutes"])


def plan(ctx, inp):
    if not inp.lines:
        raise Refusal(say("empty"), "mfg_bom_empty")
    finished, warehouse, parts = resolved(ctx, inp)
    if any(x == finished for x, _ in parts):
        raise Refusal(say("self"), "mfg_self_component")
    if len({x for x, _ in parts}) != len(parts):
        raise Refusal(say("duplicate"), "mfg_duplicate_component")
    for x in inp.lines:
        if not re.fullmatch(QTY, x.qty) or not any(c in '123456789' for c in x.qty):
            raise Refusal(say("quantity", value=x.qty), "bad_quantity", field="qty", value=x.qty)
    items = [finished, *(x for x, _ in parts)]
    on_hand = [call_service(ctx, "manufacturing", "stock.stock_on_hand", {"item": item, "warehouse": warehouse})
               for item in items]
    names = item_names(ctx, items)
    loop = find_loop(ctx, finished, [x for x, _ in parts])
    if loop is not None:
        called = item_names(ctx, loop)
        raise Refusal(say("cycle", loop=" > ".join(called[i] for i in loop), finished=called[finished],
                          component=called[loop[1]]), "mfg_bom_cycle", loop=[called[i] for i in loop])
    steps = resolved_operations(ctx, inp.operations)
    prior = latest_revision(ctx, finished)
    old = [] if prior is None else revision_lines(ctx, prior['id'])
    op, wc = t.bom_operation_line, t.work_center
    previous = [] if prior is None else ctx.conn.execute(select(op, wc.c.name.label("work_center"))
        .join(wc, wc.c.id == op.c.work_center_id)
        .where(op.c.company_id == ctx.company_id, op.c.rev_id == prior["id"])
        .order_by(op.c.sequence, op.c.line_no)).mappings().all()
    _check_selectors(steps, previous)
    return (finished, warehouse, parts), names, on_hand, prior, old, steps, previous


def _show_operation_changes(sh, previous, current):
    def group(rows):
        grouped = defaultdict(list)
        for row in rows:
            grouped[_operation_key(row)].append((row["minutes"], row["fixed_time"], row["mode"]))
        return grouped

    before, after = group(previous), group(current)
    changed = {key for key in before if before[key] != after[key]}
    names = Counter((x["sequence"], x["operation"]) for x in previous)
    for row in previous:
        key = _operation_key(row)
        if key not in changed:
            continue
        was, now = before[key], after[key]
        line = say("operation_line", **row)
        if not now:
            sh.line(say("change"), say("removed_operation", line=line))
        elif len(was) > 1 or len(now) > 1:
            # Several old lines even share the center. Show their saved terms beside the proposed operations.
            sh.line(f"Previous line {row['line_no']}", say("with_mode", line=operation_text(row), mode=row["mode"]))
        elif row["mode"] != now[0][2]:
            if names[row["sequence"], row["operation"]] == 1:
                line = f"{row['sequence']}. {row['operation']}"
            sh.line(say("change"), say("mode_change", line=line, before=row["mode"], after=now[0][2]))


def preview(ctx, inp):
    (finished, _, parts), names, hand, prior, old, steps, old_steps = plan(ctx, inp)
    sh = Shown(ctx.currency)
    sh.title(say("title"))
    sh.line(say("finished"), names[finished])
    sh.line(say("warehouse"), hand[0]['warehouses'][0]['name'])
    sh.line(say("stock"), hand[0]['warehouses'][0]['qty'])
    for (part, qty), held in zip(parts, hand[1:]):
        sh.line(say("component"), f"{names[part]}: {qty}")
        sh.line(say("stock"), held['warehouses'][0]['qty'])
    show_modes = any(x["mode"] == "actual" for x in steps)
    for x in sorted(steps, key=lambda x: (x["sequence"], x["line_no"])):
        line = operation_text(x)
        sh.line(say("operation"), say("with_mode", line=line, mode=x["mode"]) if show_modes else line)
    if prior:
        previous = {r['component_item_id']: r['qty'] for r in old}
        current = dict(parts)
        for item in sorted(previous.keys() | current.keys()):
            if previous.get(item) != current.get(item):
                name = ctx.conn.execute(select(m.item.c.name).where(m.item.c.id == item)).scalar_one()
                sh.line(say("change"), say("change_detail", name=name, before=previous.get(item, say("none")),
                                           after=current.get(item, say("none"))))
        _show_operation_changes(sh, old_steps, steps)
    sh.book(say("book"))
    state = hand if not steps else {"stock": hand, "operations": steps}
    return Preview(sh.card(), json.dumps(state, sort_keys=True))


def read_set(ctx, inp):
    (finished, warehouse, parts), _, hand, prior, old, steps, old_steps = plan(ctx, inp)
    result = [("company", ctx.company_id), ("stock_warehouse", warehouse),
              *(('item', x) for x in [finished, *(p for p, _ in parts)]),
              *(tuple(row) for h in hand for row in h['read_set']),
              *(('mfg_work_center', x['work_center_id']) for x in steps),
              *(('mfg_operation', x['operation_id']) for x in steps if x['operation_id'])]
    if prior:
        result += [('mfg_bom_rev', prior['id']), *(('mfg_bom_line', x['id']) for x in old),
                   *(('item', x['component_item_id']) for x in old),
                   *(('mfg_bom_operation_line', x['id']) for x in old_steps),
                   *(('mfg_work_center', x['work_center_id']) for x in old_steps)]
    return result


def payload(inp):
    said = inp.model_dump(mode='json')
    if not said['operations']:  # a bill with no operations keeps the key it had before operations were added
        del said['operations']
    else:
        for op in said['operations']:
            if op['mode'] == 'planned':
                del op['mode']  # existing planned bills keep their save keys
    return hashlib.sha256(json.dumps(said, sort_keys=True, separators=(',', ':')).encode()).hexdigest()


def by_key(ctx, key):
    r = ctx.conn.execute(select(t.revision).join(t.operation, t.operation.c.rev_id == t.revision.c.id).where(
        t.operation.c.company_id == ctx.company_id, t.operation.c.operation_key == key)).mappings().first()
    if r is None:
        return None
    lines = ctx.conn.execute(select(t.line.c.component_item_id, t.line.c.qty).where(
        t.line.c.company_id == ctx.company_id, t.line.c.rev_id == r['id']).order_by(t.line.c.line_no)).all()
    data = {'revision_id': r['id'], 'rev_no': r['rev_no'], 'finished_item': r['finished_item_id'],
            'warehouse': r['warehouse_id'], 'lines': [{'component': item, 'qty': qty} for item, qty in lines]}
    steps = _operations_with_modes(ctx, [r['id']])[r['id']]
    if steps:  # a bill with no operations answers as it did before operations were added
        data['operations'] = _operation_rows(steps)
    return Result(say('saved'), data)


def commit_bom_revision(ctx, inp, key):
    existing = ctx.conn.execute(select(t.operation).where(t.operation.c.company_id == ctx.company_id,
        t.operation.c.operation_key == key)).mappings().first()
    if existing:
        if existing['payload_hash'] != payload(inp):
            raise Refusal(say('conflict'), 'operation_key_conflict')
        return by_key(ctx, key)
    (finished, warehouse, parts), _, _, prior, _, steps, _ = plan(ctx, inp)
    rid = new_id()
    rev_no = 1 if prior is None else prior['rev_no'] + 1
    ctx.conn.execute(t.revision.insert().values(id=rid, company_id=ctx.company_id,
        finished_item_id=finished, warehouse_id=warehouse, rev_no=rev_no, created_at=now()))
    for i, (part, qty) in enumerate(parts, 1):
        ctx.conn.execute(t.line.insert().values(id=new_id(), company_id=ctx.company_id, rev_id=rid,
            line_no=i, component_item_id=part, qty=qty))
    for x in steps:
        ctx.conn.execute(t.bom_operation_line.insert().values(
            id=new_id(), company_id=ctx.company_id, rev_id=rid, line_no=x['line_no'], sequence=x['sequence'],
            operation=x['operation'], operation_id=x['operation_id'], work_center_id=x['work_center_id'],
            minutes=x['minutes'], fixed_time=x['fixed_time'], mode=x['mode']))
    ctx.conn.execute(t.operation.insert().values(id=new_id(), company_id=ctx.company_id, operation_key=key,
        payload_hash=payload(inp), rev_id=rid))
    return by_key(ctx, key)


CONTRACT = WriteContract('mfg_bom_save', 'manufacturing', 'write', 'Save a bill of materials.', Bom,
    preview=preview, commit=commit_bom_revision, find_by_operation_key=by_key, read_set=read_set,
    moves_money=False, policy_class='ask', no_date_reason={'en': 'saving a bill of materials posts nothing.'})


# ---------------------------------------------------------------- the operations the reads show

def _operations_with_modes(ctx, rev_ids: list[str]) -> dict[str, list[dict]]:
    """Pair each priced operation with the mode on its revision line, in the same line order."""
    operations = revision_operations(ctx, rev_ids)
    if rev_ids:
        x = t.bom_operation_line
        rows = ctx.conn.execute(select(x.c.rev_id, x.c.mode).where(
            x.c.company_id == ctx.company_id, x.c.rev_id.in_(rev_ids)
        ).order_by(x.c.rev_id, x.c.sequence, x.c.line_no))
        modes = {rev: [] for rev in rev_ids}
        for rev, mode in rows:
            modes[rev].append(mode)
        for rev, steps in operations.items():
            for step, mode in zip(steps, modes[rev], strict=True):
                step["mode"] = mode
    return operations


def _operation_rows(steps: list[dict]) -> list[dict]:
    """Keep the original planned-only rows. Every bill read also lists its saved operation modes in row order."""
    fields = ('sequence', 'operation', 'work_center', 'minutes', 'fixed_time')
    if any(x['mode'] == 'actual' for x in steps):
        fields += ('mode',)
    return [{key: x[key] for key in fields} for x in steps]


def priced(ctx, sh: Shown, steps: list[dict]) -> tuple[list[dict], list[str]]:
    """The operations as a read shows them, each at today's rate, and their text lines; each cost is a named
    figure of the read's text."""
    rows, text = _operation_rows(steps), []
    for row, step in zip(rows, steps):
        row['cost'] = format(step['cost'], 'f')
        line = say('cost_order' if step['fixed_time'] else 'cost_unit', sequence=step['sequence'],
                   operation=step['operation'], work_center=step['work_center'], minutes=step['minutes'],
                   cost=sh.amount(step['cost'], 'cost', of=step['operation']), currency=ctx.currency)
        text.append(say('with_mode', line=line, mode=row['mode']) if 'mode' in row else line)
    return rows, text


def _read_with_operations(run):
    def read(ctx, inp) -> Result:
        result = run(ctx, inp)
        if not result.data.get('found'):
            return result
        sh = Shown(ctx.currency)
        revision_id = result.data['revision_id']
        steps = _operations_with_modes(ctx, [revision_id])[revision_id]
        rows, text = priced(ctx, sh, steps)
        head = [say('operations_head', count=len(rows))] if rows else []
        data = {**result.data, 'operations': rows}
        if rows:
            data['operation_modes'] = [x['mode'] for x in steps]
        return Result('\n'.join([result.text, *head, *text]), data, result.figures,
                      [*result.amounts, *sh.amounts], result.source)
    return read


def _list_with_operations(run):
    def listed(ctx, inp) -> Result:
        result = run(ctx, inp)
        boms = result.data.get('boms') or []
        found = _operations_with_modes(ctx, [b['revision_id'] for b in boms])
        sh, lines, data = Shown(ctx.currency), result.text.split('\n'), []
        for bom in boms:
            steps = found[bom['revision_id']]
            rows, text = priced(ctx, sh, steps)
            if not rows:  # a bill with no operations lists as it did before operations were added
                data.append(bom)
                continue
            data.append({**bom, 'operations': rows, 'operation_modes': [x['mode'] for x in steps]})
            at = next((i for i, x in enumerate(lines) if x.startswith(f"{bom['number']}. {bom['item']}:")),
                      len(lines) - 1)
            lines[at + 1:at + 1] = [f'  {x}' for x in text]
        return Result('\n'.join(lines), {**result.data, 'boms': data} if boms else result.data, result.figures,
                      [*result.amounts, *sh.amounts], result.source)
    return listed


def with_operations(contracts: list[Contract]) -> list[Contract]:
    """The contracts given, with the list and the read of the bills of materials showing each revision's
    operations at today's rates."""
    wraps = {'get_bom': _read_with_operations, 'list_boms': _list_with_operations}
    return [dataclasses.replace(c, run=wraps[c.name](c.run), amounts=(*c.amounts, 'cost')) if c.name in wraps else c
            for c in contracts]
