"""General ledger: every posted line on chosen accounts in a period."""
from __future__ import annotations

from decimal import Decimal

from sqlalchemy import select

from erpclaw_core import masters
from erpclaw_core import models as m
from erpclaw_core.common import Ctx, Refusal
from erpclaw_core.contracts import Result, Shown
from erpclaw_core.manifest import parse_use
from erpclaw_core.money import fmt, quantize
from erpclaw_core.periods import fiscal_year_bounds, fiscal_year_of
from erpclaw_core.plugins import REGISTRY, call_service

from erpclaw_reports import shared

REPORT_NAME = "general_ledger"
TITLE = "General ledger"

ZERO = Decimal("0")
PAGE_SIZE = 500
PL_ROOTS = ("income", "expense")


def _within(leaf: dict, group: dict, by_id: dict) -> bool:
    current = leaf
    while current.get("parent_id"):
        if current["parent_id"] == group["id"]:
            return True
        current = by_id.get(current["parent_id"], {})
        if not current:
            return False
    return False


def _resolve_parties(ctx: Ctx, said: str) -> list[dict]:
    rows = masters.customers(ctx) + masters.suppliers(ctx)
    exact = [r for r in rows if r["name"] == said]
    if exact:
        return exact
    try:
        return [masters._match(rows, said, "party")]
    except Refusal as exc:
        if exc.code == "party_ambiguous":
            opts = list(exc.options or [])
            if len(opts) > 1 and len(set(opts)) == 1:
                same = [r for r in rows if r["name"] == opts[0]]
                if len(same) > 1:
                    return same
            raise
        if exc.code == "party_unknown":
            labels = sorted({r["name"] for r in rows})
            raise Refusal(exc.message, "party_unknown", options=labels, field="party",
                          choices=[{"label": n, "ref": n} for n in labels]) from None
        raise


CALLER = "reports"
SERVICE = "voucher_numbers"


def _owners() -> dict[str, str]:
    """Each voucher type's number lookup, from the registry's manifests: only a
    type its own plugin lists in voucher_types is ever asked. A journal
    posting already carries its number and lists no type, so it is never
    asked; transfer and tax_payment postings already carry their numbers too,
    but their lookups are asked and stay silent on pairs. The core's own
    types are answered beside this map, through the core's lookup."""
    uses = {use for use, _ in map(parse_use, REGISTRY.plugins[CALLER].manifest.uses)}
    declared = {n for n in uses if n in REGISTRY.services}
    out: dict[str, str] = {}
    for plugin in REGISTRY.order:
        name = f"{plugin}.{SERVICE}"
        if name not in declared:
            continue
        for voucher_type in REGISTRY.plugins[plugin].manifest.voucher_types:
            out.setdefault(voucher_type, name)
    return out


def _voucher_map(ctx: Ctx, pairs: set[tuple[str, str]]) -> tuple[dict[tuple[str, str], str], str | None]:
    """The voucher label per (type, id): the core's own types through the
    core's lookup, the rest through each owning plugin's number lookup, and
    the one line the report says when a lookup's plugin is switched off (else
    no line).

    A sales invoice, payment or credit note, a supplier bill or payment, the
    opening position, a stock movement and an expense show the owning row's
    number. A journal, transfer or tax payment posts under its number itself
    and shows the whole number. A document with no row, and every other
    voucher with only an internal id, shows the type plus the first 8 of the
    id: never a bare id, and the report never fails for a missing row."""
    out: dict[tuple[str, str], str] = {}
    if not pairs:
        return out, None
    from erpclaw_core import voucher_numbers as core_numbers
    core_wanted = {p for p in pairs if p[0] in core_numbers.VOUCHER_TYPES}
    if core_wanted:
        out.update(core_numbers.numbers_for_pairs(ctx, core_wanted))
    owners = _owners()
    by_service: dict[str, list[tuple[str, str]]] = {}
    for voucher_type, voucher_id in pairs:
        name = owners.get(voucher_type)
        if name is not None:
            by_service.setdefault(name, []).append((voucher_type, voucher_id))
    off: list[str] = []
    for name, wanted in by_service.items():
        try:
            found = call_service(ctx, CALLER, name, {"pairs": [
                {"voucher_type": t, "voucher_id": i} for t, i in sorted(wanted)]})
        except Refusal as exc:
            if exc.code != "plugin_not_enabled":
                raise
            off.append(name.partition(".")[0])
            continue
        for hit in found.get("numbers", []):
            out[(hit["voucher_type"], hit["voucher_id"])] = hit["number"]
    import uuid as _uuid
    for typ, vid in pairs:
        if (typ, vid) in out:
            continue
        try:
            _uuid.UUID(vid)
        except ValueError:
            out[(typ, vid)] = vid
        else:
            out[(typ, vid)] = f"{typ} {vid[:8]}"
    note = None
    if off:
        names = sorted(set(off))
        verb = "plugin is" if len(names) == 1 else "plugins are"
        note = f"Document numbers are not shown: the {', '.join(names)} {verb} switched off."
    return out, note


def build(ctx: Ctx, inp) -> Result:
    period = shared.resolve_period(ctx, inp)
    page = inp.page if inp.page is not None else 1
    rows = shared.load_accounts(ctx, None)
    by_id = {a["id"]: a for a in rows}
    all_by_id = {a["id"]: a for a in shared.load_all_accounts(ctx)}

    target = None
    merged_source = None
    if inp.account is not None:
        target, merged_source = shared.resolve_account(ctx, inp.account)

    party_ids: set[str] | None = None
    if inp.party is not None:
        party_ids = {p["id"] for p in _resolve_parties(ctx, inp.party)}

    co = shared.fy_start_month(ctx)
    fy_start, _ = fiscal_year_bounds(fiscal_year_of(period.start, co), co)

    if target is None:
        leaves = [a for a in rows if not a["is_group"]]
    elif not target["is_group"]:
        leaves = [target]
    else:
        leaves = [a for a in rows if not a["is_group"] and _within(a, target, by_id)]
    leaves = sorted(leaves, key=lambda a: a["number"])
    chosen_ids = [a["id"] for a in leaves]
    targets = shared.merge_targets(ctx)
    read_ids = shared.with_merged(chosen_ids, targets)
    if not chosen_ids:
        data = {"report": REPORT_NAME, "from": period.start.isoformat(), "to": period.end.isoformat(),
                "currency": ctx.currency, "accounts": [], "lines": [], "page": page, "pages": 1, "line_count": 0}
        return Result(shared.zero_text(), data)

    le, p = m.ledger_entry, m.posting
    opening_q = (select(le.c.account_id, le.c.functional_debit, le.c.functional_credit,
                        le.c.party_id, p.c.posting_date)
                 .join(p, p.c.id == le.c.posting_id)
                 .where(le.c.company_id == ctx.company_id, le.c.account_id.in_(read_ids),
                        p.c.posting_date < period.start))
    opening_net: dict[str, Decimal] = {aid: ZERO for aid in chosen_ids}
    for r in ctx.conn.execute(opening_q).all():
        if party_ids is not None and r.party_id not in party_ids:
            continue
        key = targets.get(r.account_id, r.account_id)
        if key not in opening_net:
            continue
        acc = all_by_id.get(key)
        if acc is not None and acc["root_type"] in PL_ROOTS and r.posting_date < fy_start:
            continue
        opening_net[key] = opening_net[key] + r.functional_debit - r.functional_credit

    period_q = (select(le.c.account_id, le.c.functional_debit, le.c.functional_credit, le.c.party_id,
                       le.c.line_no, p.c.posting_date, p.c.seq, p.c.voucher_type, p.c.voucher_id, p.c.memo)
                .join(p, p.c.id == le.c.posting_id)
                .where(le.c.company_id == ctx.company_id, le.c.account_id.in_(read_ids),
                       p.c.posting_date >= period.start, p.c.posting_date <= period.end))
    grouped: dict[str, list[dict]] = {aid: [] for aid in chosen_ids}
    for r in ctx.conn.execute(period_q).all():
        if party_ids is not None and r.party_id not in party_ids:
            continue
        key = targets.get(r.account_id, r.account_id)
        if key not in grouped:
            continue
        own = all_by_id.get(r.account_id, {})
        grouped[key].append({
            "posting_date": r.posting_date, "seq": r.seq, "line_no": r.line_no,
            "voucher_type": r.voucher_type, "voucher_id": r.voucher_id, "memo": r.memo,
            "party_id": r.party_id, "debit": r.functional_debit, "credit": r.functional_credit,
            "own_number": own.get("number"), "own_name": own.get("name"),
        })

    summaries: dict[str, dict] = {}
    for acc in leaves:
        aid = acc["id"]
        items = sorted(grouped.get(aid, []),
                       key=lambda x: (x["posting_date"], x["seq"], x["line_no"]))
        total_debit = sum((x["debit"] for x in items), ZERO)
        total_credit = sum((x["credit"] for x in items), ZERO)
        opening = opening_net.get(aid, ZERO)
        closing = opening + total_debit - total_credit
        running = opening
        for x in items:
            running = running + x["debit"] - x["credit"]
            x["balance"] = running
            x["summary_number"] = acc["number"]
            x["account_number"] = x.get("own_number") or acc["number"]
            x["account_name"] = x.get("own_name") or acc["name"]
        summaries[aid] = {"account": acc, "opening": opening, "total_debit": total_debit,
                          "total_credit": total_credit, "closing": closing, "items": items}

    if target is not None and not target["is_group"]:
        picked = [summaries[target["id"]]]
    else:
        picked = [s for s in (summaries[a["id"]] for a in leaves)
                  if s["opening"] != 0 or s["total_debit"] != 0 or s["total_credit"] != 0]
        picked = sorted(picked, key=lambda s: s["account"]["number"])

    all_lines: list[dict] = []
    for s in picked:
        all_lines.extend(s["items"])
    # Flat order is account number, then date, seq, line: per-account items are
    # already in date order and picked is in number order.
    line_count = len(all_lines)
    pages = max(1, (line_count + PAGE_SIZE - 1) // PAGE_SIZE) if line_count else 1
    start = (page - 1) * PAGE_SIZE
    page_items = all_lines[start:start + PAGE_SIZE] if start < line_count else []

    if not picked and not all_lines:
        data = {"report": REPORT_NAME, "from": period.start.isoformat(), "to": period.end.isoformat(),
                "currency": ctx.currency, "accounts": [], "lines": [], "page": page, "pages": pages,
                "line_count": 0}
        return Result(shared.zero_text(), data)

    vmap, off_note = _voucher_map(ctx, {(x["voucher_type"], x["voucher_id"]) for x in page_items})
    want_parties = {x["party_id"] for x in page_items if x["party_id"] is not None}
    pmap: dict[str, str] = {}
    if want_parties:
        for r in ctx.conn.execute(select(m.party.c.id, m.party.c.name).where(
                m.party.c.company_id == ctx.company_id, m.party.c.id.in_(list(want_parties)))).all():
            pmap[r.id] = r.name

    def _money(d: Decimal) -> str:
        return format(quantize(d, ctx.currency), "f")

    accounts_data = [{"number": s["account"]["number"], "name": s["account"]["name"],
                      "opening": _money(s["opening"]), "total_debit": _money(s["total_debit"]),
                      "total_credit": _money(s["total_credit"]), "closing": _money(s["closing"]),
                      "currency": ctx.currency} for s in picked]
    lines_data = [{"date": x["posting_date"].isoformat(),
                   "voucher": vmap[(x["voucher_type"], x["voucher_id"])],
                   "memo": x["memo"], "party": pmap.get(x["party_id"]),
                   "debit": _money(x["debit"]), "credit": _money(x["credit"]),
                   "balance": _money(x["balance"]),
                   "account": x["account_number"], "account_name": x["account_name"]}
                  for x in page_items]
    data = {"report": REPORT_NAME, "from": period.start.isoformat(), "to": period.end.isoformat(),
            "currency": ctx.currency, "accounts": accounts_data, "lines": lines_data,
            "page": page, "pages": pages, "line_count": line_count}

    # Single leaf with no period lines still answers its headline.
    sh = Shown(ctx.currency)
    figures: list[str] = []
    text_lines: list[str] = []
    span = f"{period.start:%d %b %Y} to {period.end:%d %b %Y}"
    for s in picked:
        acc = s["account"]
        o = sh.amount(s["opening"], "total", f"{acc['number']} opening")
        d = sh.amount(s["total_debit"], "total", f"{acc['number']} debit")
        c = sh.amount(s["total_credit"], "total", f"{acc['number']} credit")
        e = sh.amount(s["closing"], "total", f"{acc['number']} closing")
        figures.extend([o, d, c, e])
        text_lines.append(f"{acc['number']} {acc['name']} {span}: opening {o}, "
                          f"debit {d}, credit {c}, closing {e}.")
    multi = len(picked) > 1
    visible = page_items[:8]
    for x in visible:
        voucher = vmap[(x["voucher_type"], x["voucher_id"])]
        if x["debit"] != 0:
            plain = f"{fmt(x['debit'], ctx.currency)} Dr"
        else:
            plain = f"{fmt(x['credit'], ctx.currency)} Cr"
        bal = sh.amount(x["balance"], "row", voucher)
        figures.append(bal)
        parts = [f"  {x['posting_date']:%d %b %Y}"]
        if multi or x["account_number"] != x["summary_number"]:
            parts.append(x["account_number"])
        parts.append(voucher)
        party_name = pmap.get(x["party_id"])
        if party_name:
            parts.append(party_name)
        if x["memo"]:
            parts.append(" ".join(str(x["memo"]).split()))
        parts.append(plain)
        parts.append(f"balance {bal}")
        text_lines.append(" ".join(parts))
    if off_note is not None:
        text_lines.append(off_note)
    if merged_source is not None and target is not None and target["id"] != merged_source["id"]:
        text_lines.append(shared.merge_line(merged_source, target))
    tail = shared.tail(line_count, start + len(visible))
    if tail:
        text_lines.append(tail)
    return Result("\n".join(text_lines), data, figures, sh.amounts)
