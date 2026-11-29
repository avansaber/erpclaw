"""Preview and save immutable bills of materials."""
import hashlib
import json
import re

from sqlalchemy import select

from erpclaw_core import models as m
from erpclaw_core.common import Refusal, new_id, now
from erpclaw_core.contracts import Input, Preview, Result, Shown, WriteContract
from erpclaw_core.plugins import call_service
from erpclaw_manufacturing import tables as t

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
}}


def say(key, **values):
    return TEXT[LANGUAGE][key].format(**values)


class Component(Input):
    component: str
    qty: str


class Bom(Input):
    finished_item: str
    warehouse: str
    lines: list[Component]

    def takes_no_date(self, ctx):
        return True


def plan(ctx, inp):
    if not inp.lines:
        raise Refusal(say("empty"), "mfg_bom_empty")
    if any(x.component == inp.finished_item for x in inp.lines):
        raise Refusal(say("self"), "mfg_self_component")
    if len({x.component for x in inp.lines}) != len(inp.lines):
        raise Refusal(say("duplicate"), "mfg_duplicate_component")
    for x in inp.lines:
        if not re.fullmatch(r'(?:0|[1-9][0-9]{0,13})(?:\.[0-9]{1,4})?', x.qty) or not any(c in '123456789' for c in x.qty):
            raise Refusal(say("quantity", value=x.qty), "bad_quantity", field="qty", value=x.qty)
    items = [inp.finished_item, *(x.component for x in inp.lines)]
    on_hand = [call_service(ctx, "manufacturing", "stock.stock_on_hand", {"item": item, "warehouse": inp.warehouse})
               for item in items]
    names = dict(ctx.conn.execute(select(m.item.c.id, m.item.c.name).where(
        m.item.c.company_id == ctx.company_id, m.item.c.id.in_(items))).all())
    prior = ctx.conn.execute(select(t.revision).where(t.revision.c.company_id == ctx.company_id,
        t.revision.c.finished_item_id == inp.finished_item).order_by(t.revision.c.rev_no.desc()).limit(1)).mappings().first()
    old = [] if prior is None else ctx.conn.execute(select(t.line).where(t.line.c.company_id == ctx.company_id,
        t.line.c.rev_id == prior['id']).order_by(t.line.c.line_no)).mappings().all()
    return names, on_hand, prior, old


def preview(ctx, inp):
    names, hand, prior, old = plan(ctx, inp)
    sh = Shown(ctx.currency)
    sh.title(say("title"))
    sh.line(say("finished"), names[inp.finished_item])
    sh.line(say("warehouse"), hand[0]['warehouses'][0]['name'])
    sh.line(say("stock"), hand[0]['warehouses'][0]['qty'])
    for part, held in zip(inp.lines, hand[1:]):
        sh.line(say("component"), f"{names[part.component]}: {part.qty}")
        sh.line(say("stock"), held['warehouses'][0]['qty'])
    if prior:
        previous = {r['component_item_id']: r['qty'] for r in old}
        current = {x.component: x.qty for x in inp.lines}
        for item in sorted(previous.keys() | current.keys()):
            if previous.get(item) != current.get(item):
                name = ctx.conn.execute(select(m.item.c.name).where(m.item.c.id == item)).scalar_one()
                sh.line(say("change"), say("change_detail", name=name, before=previous.get(item, say("none")),
                                           after=current.get(item, say("none"))))
    sh.book(say("book"))
    return Preview(sh.card(), json.dumps(hand, sort_keys=True))


def read_set(ctx, inp):
    _, hand, prior, old = plan(ctx, inp)
    result = [("company", ctx.company_id), ("stock_warehouse", inp.warehouse),
              *(('item', x) for x in [inp.finished_item, *(p.component for p in inp.lines)]),
              *(tuple(row) for h in hand for row in h['read_set'])]
    if prior:
        result += [('mfg_bom_rev', prior['id']), *(('mfg_bom_line', x['id']) for x in old),
                   *(('item', x['component_item_id']) for x in old)]
    return result


def payload(inp):
    return hashlib.sha256(json.dumps(inp.model_dump(mode='json'), sort_keys=True, separators=(',', ':')).encode()).hexdigest()


def by_key(ctx, key):
    r = ctx.conn.execute(select(t.revision).join(t.operation, t.operation.c.rev_id == t.revision.c.id).where(
        t.operation.c.company_id == ctx.company_id, t.operation.c.operation_key == key)).mappings().first()
    if r is None:
        return None
    lines = ctx.conn.execute(select(t.line.c.component_item_id, t.line.c.qty).where(
        t.line.c.company_id == ctx.company_id, t.line.c.rev_id == r['id']).order_by(t.line.c.line_no)).all()
    return Result(say('saved'), {'revision_id': r['id'], 'rev_no': r['rev_no'],
                                'finished_item': r['finished_item_id'], 'warehouse': r['warehouse_id'],
                                'lines': [{'component': item, 'qty': qty} for item, qty in lines]})


def commit_bom_revision(ctx, inp, key):
    existing = ctx.conn.execute(select(t.operation).where(t.operation.c.company_id == ctx.company_id,
        t.operation.c.operation_key == key)).mappings().first()
    if existing:
        if existing['payload_hash'] != payload(inp):
            raise Refusal(say('conflict'), 'operation_key_conflict')
        return by_key(ctx, key)
    _, _, prior, _ = plan(ctx, inp)
    rid = new_id()
    rev_no = 1 if prior is None else prior['rev_no'] + 1
    ctx.conn.execute(t.revision.insert().values(id=rid, company_id=ctx.company_id,
        finished_item_id=inp.finished_item, warehouse_id=inp.warehouse, rev_no=rev_no, created_at=now()))
    for i, part in enumerate(inp.lines, 1):
        ctx.conn.execute(t.line.insert().values(id=new_id(), company_id=ctx.company_id, rev_id=rid,
            line_no=i, component_item_id=part.component, qty=part.qty))
    ctx.conn.execute(t.operation.insert().values(id=new_id(), company_id=ctx.company_id, operation_key=key,
        payload_hash=payload(inp), rev_id=rid))
    return by_key(ctx, key)


CONTRACT = WriteContract('mfg_bom_save', 'manufacturing', 'write', 'Save a bill of materials.', Bom,
    preview=preview, commit=commit_bom_revision, find_by_operation_key=by_key, read_set=read_set,
    planned='Core',
    moves_money=False, no_date_reason={'en': 'saving a bill of materials posts nothing.'})
