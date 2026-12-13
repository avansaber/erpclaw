"""Rows of a chart file, checked and written for another plugin.

Another plugin reads a held chart file, types its cells and calls here with
the mode and the rows. The preview runs every check and answers what the
caller's card shows; the write runs the same checks again under the caller's
approved commit and inserts the new rows, parents first. Another plugin also
sends an account the owner names through the chart's own role check here.
"""
from __future__ import annotations

from typing import Literal

from pydantic import Field
from sqlalchemy import select

from erpclaw_core import accounts as shared
from erpclaw_core import models as m
from erpclaw_core.common import Ctx, Refusal, audit, new_id
from erpclaw_core.contracts import Service, ServiceModel

from .chart import MULTI_ACCOUNT_ROLES
from .roles import check_role

ROOTS = ("asset", "liability", "equity", "income", "expense")


class ChartFileRow(ServiceModel):
    """One typed row of the file: `row` is the file's line, for the texts."""

    row: int = Field(ge=1)
    number: str = Field(max_length=20)
    name: str = Field(max_length=200)
    root: str = Field(max_length=10)
    role: str | None = Field(default=None, max_length=40)
    group: bool
    parent: str | None = Field(default=None, max_length=20)
    frozen: bool


class ChartFileIn(ServiceModel):
    mode: Literal["add", "replace"]
    rows: list[ChartFileRow] = Field(min_length=1, max_length=500)


class ChartFileOut(ServiceModel):
    added: int
    groups: int
    leaves: int
    kept: int
    lines: list[str]
    read_set: list[list[str]]


class InsertRow(ServiceModel):
    number: str = Field(min_length=1, max_length=20)
    name: str = Field(min_length=1, max_length=200)
    parent: str = Field(min_length=1, max_length=200)
    role: str | None = Field(default=None, max_length=40)
    is_group: bool = False


class InsertIn(ServiceModel):
    rows: list[InsertRow] = Field(min_length=1, max_length=500)


class InsertOut(ServiceModel):
    added: int
    lines: list[str]
    read_set: list[list[str]]


class CheckRoleIn(ServiceModel):
    account: str = Field(min_length=1, max_length=200)
    role: str = Field(min_length=1, max_length=40)


class CheckRoleOut(ServiceModel):
    number: str
    name: str
    role: str


def _norm_name(value: str) -> str:
    """Lower-case and single-space: the only normalising a name check uses."""
    return " ".join(value.lower().split())


def _books(ctx: Ctx) -> list[dict]:
    return [dict(r) for r in ctx.conn.execute(select(m.account).where(
        m.account.c.company_id == ctx.company_id)).mappings()]


def _has_postings(ctx: Ctx) -> bool:
    return ctx.conn.execute(select(m.posting.c.id).where(
        m.posting.c.company_id == ctx.company_id).limit(1)).first() is not None


def _catalogue(ctx: Ctx) -> dict[str, tuple[str | None, str | None]]:
    """Each known role with its declared root and side; both None when the role takes any."""
    return {entry["name"]: (entry["root_type"], entry["normal_side"])
            for entry in ctx.conn.execute(select(m.account_role)).mappings()}


def _books_holder(books: list[dict], role: str) -> dict | None:
    """The first leaf of the books holding the role, by number, if any."""
    for row in sorted(books, key=lambda b: b["number"]):
        if not row["is_group"] and (row["account_type"] or "") == role:
            return row
    return None


def _check_kept(book: dict, filed: dict, book_parent: str) -> None:
    """A books account against its file row: same name, root, role, group, parent and mark."""
    line, number = filed["line"], filed["number"]
    tail = "replace keeps every account as it is, so write the row as the books hold it."
    if book["name"] != filed["name"]:
        raise Refusal(f"Row {line}: {number} is {book['name']} in the books, not {filed['name']}; {tail}",
                      "chart_replace_keeps")
    if book["root_type"] != filed["root"]:
        raise Refusal(f"Row {line}: {number} is {book['root_type']} in the books, not {filed['root']}; {tail}",
                      "chart_replace_keeps")
    book_role, file_role = book["account_type"] or "", filed["role"] or ""
    if book_role != file_role:
        if book_role and file_role:
            raise Refusal(f"Row {line}: {number} holds role {book_role} in the books, not {file_role}; {tail}",
                          "chart_replace_keeps")
        if book_role:
            raise Refusal(f"Row {line}: {number} holds role {book_role} in the books, not in the file; {tail}",
                          "chart_replace_keeps")
        raise Refusal(f"Row {line}: {number} holds role {file_role} in the file, not in the books; {tail}",
                      "chart_replace_keeps")
    if bool(book["is_group"]) != bool(filed["group"]):
        if book["is_group"]:
            raise Refusal(f"Row {line}: {number} is a group in the books, not a leaf; {tail}",
                          "chart_replace_keeps")
        raise Refusal(f"Row {line}: {number} is a leaf in the books, not a group; {tail}",
                      "chart_replace_keeps")
    file_parent = filed["parent"] or ""
    if book_parent != file_parent:
        if book_parent and file_parent:
            raise Refusal(f"Row {line}: {number} is under {book_parent} in the books, not {file_parent}; {tail}",
                          "chart_replace_keeps")
        if file_parent:
            raise Refusal(f"Row {line}: {number} sits at the top in the books, not under {file_parent}; {tail}",
                          "chart_replace_keeps")
        raise Refusal(f"Row {line}: {number} is under {book_parent} in the books, not at the top; {tail}",
                      "chart_replace_keeps")
    if bool(book["frozen"]) != bool(filed["frozen"]):
        if book["frozen"]:
            raise Refusal(f"Row {line}: {number} is frozen in the books and not in the file; {tail}",
                          "chart_replace_keeps")
        raise Refusal(f"Row {line}: {number} is frozen in the file and not in the books; {tail}",
                      "chart_replace_keeps")


def _typed(rows: list[ChartFileRow]) -> list[dict]:
    out = [{
        "line": entry.row, "number": (entry.number or "").strip(), "name": (entry.name or "").strip(),
        "root": (entry.root or "").strip(), "role": (entry.role or "").strip() or None,
        "group": bool(entry.group), "parent": (entry.parent or "").strip() or None,
        "frozen": bool(entry.frozen)} for entry in rows]
    out.sort(key=lambda item: item["line"])
    return out


def _side_for(role: str | None, root: str, catalogue: dict[str, tuple[str | None, str | None]]) -> str:
    """A new row's normal side: its role's side when the role has one, else its root's."""
    if role:
        declared = catalogue.get(role)
        if declared and declared[1]:
            return declared[1]
        if role in m.ROLE_SIDES:
            return m.ROLE_SIDES[role][1]
    return "debit" if root in m.DEBIT_ROOTS else "credit"


def _plan(ctx: Ctx, mode: str, rows: list[ChartFileRow]) -> dict:
    """Every check in order; the first that fails refuses and nothing is written."""
    books = _books(ctx)
    by_number = {row["number"]: row for row in books}
    by_id = {row["id"]: row for row in books}
    books_parent = {row["number"]: (by_id[row["parent_id"]]["number"] if row["parent_id"] in by_id else "")
                    for row in books}
    filed = _typed(rows)
    if mode == "replace" and _has_postings(ctx):
        raise Refusal("Postings exist; replace needs empty books. Use add mode.", "chart_replace_with_postings")
    for item in filed:
        if not item["number"] or not item["name"]:
            raise Refusal(f"Row {item['line']} names no account.", "chart_no_name")
    seen_numbers: set[str] = set()
    for item in filed:
        if item["number"] in seen_numbers:
            raise Refusal(f"Row {item['line']}: number {item['number']} appears twice in this file.",
                          "chart_duplicate")
        seen_numbers.add(item["number"])
    seen_names: set[tuple[str, str]] = set()
    for item in filed:
        key = (item["parent"] or "", _norm_name(item["name"]))
        if key in seen_names:
            if item["parent"]:
                raise Refusal(f"Row {item['line']}: {item['name']} appears twice under {item['parent']}.",
                              "chart_duplicate")
            raise Refusal(f"Row {item['line']}: {item['name']} appears twice at the top.", "chart_duplicate")
        seen_names.add(key)
    file_by_number = {item["number"]: item for item in filed}
    for item in filed:
        parent = item["parent"]
        if parent and parent not in by_number and parent not in file_by_number:
            raise Refusal(f"Row {item['line']}: parent {parent} is not in the books or the file.",
                          "chart_parent_missing")
    for item in filed:
        parent = item["parent"]
        if not parent:
            continue
        if parent in by_number:
            holder, is_group = by_number[parent]["name"], by_number[parent]["is_group"]
        else:
            holder, is_group = file_by_number[parent]["name"], file_by_number[parent]["group"]
        if not is_group:
            raise Refusal(f"Row {item['line']}: {parent} {holder} is not a group; pick a group.",
                          "parent_not_group")
    for item in filed:
        parent = item["parent"]
        if not parent:
            continue
        want = by_number[parent]["root_type"] if parent in by_number else file_by_number[parent]["root"]
        if item["root"] != want:
            raise Refusal(f"Row {item['line']}: {item['root']} is not the root of {parent}.",
                          "account_root_mismatch")
    file_parent = {item["number"]: item["parent"] for item in filed}
    for item in filed:
        seen: set[str] = set()
        current: str | None = item["number"]
        while current in file_parent:
            if current in seen:
                holder = file_by_number[current]
                raise Refusal(f"The parents loop back on themselves at {current} {holder['name']}.",
                              "chart_cycle")
            seen.add(current)
            nxt = file_parent[current]
            if not nxt or nxt not in file_parent:
                break
            current = nxt
    for item in filed:
        if not item["parent"] and not item["group"]:
            raise Refusal(f"Row {item['line']}: {item['number']} {item['name']} is at the top and is not a group.",
                          "chart_roots")
    if mode == "replace":
        present = {item["root"] for item in filed if not item["parent"] and item["group"]}
    else:
        present = {row["root_type"] for row in books if not row["parent_id"] and row["is_group"]}
        present |= {item["root"] for item in filed if not item["parent"] and item["group"]}
    missing = [root for root in ROOTS if root not in present]
    if missing:
        raise Refusal(f"Add a top account for: {', '.join(missing)}.", "chart_roots")
    catalogue = _catalogue(ctx)
    for item in filed:
        role = item["role"]
        if not role:
            continue
        if role not in catalogue:
            raise Refusal(f"Row {item['line']}: role {role} is unknown.", "chart_role")
        if item["group"]:
            raise Refusal(f"Row {item['line']}: role {role} sits on a group.", "chart_role")
        declared_root = catalogue[role][0]
        if declared_root and item["root"] != declared_root:
            raise Refusal(f"Row {item['line']}: role {role} sits under the wrong root.", "chart_role")
    file_roles: dict[str, dict] = {}
    for item in filed:
        role = item["role"]
        if not role or role in MULTI_ACCOUNT_ROLES:
            continue
        if role in file_roles:
            first = file_roles[role]
            raise Refusal(f"Row {item['line']}: role {role} is already held by "
                          f"{first['number']} {first['name']}.", "chart_role")
        file_roles[role] = item
        if mode == "add":
            holder = _books_holder(books, role)
            if holder is not None:
                raise Refusal(f"Row {item['line']}: role {role} is already held by "
                              f"{holder['number']} {holder['name']}.", "chart_role")
    if mode == "add":
        for item in filed:
            if item["number"] in by_number:
                holder = by_number[item["number"]]
                raise Refusal(f"Row {item['line']}: number {item['number']} is already used by "
                              f"{holder['name']}.", "account_number_used")
        for item in filed:
            want = _norm_name(item["name"])
            pnum = item["parent"] or ""
            for row in books:
                if _norm_name(row["name"]) == want and books_parent[row["number"]] == pnum:
                    if pnum:
                        where = f"{pnum} {by_number[pnum]['name']}"
                        raise Refusal(f"Row {item['line']}: {item['name']} already exists under {where}.",
                                      "account_exists")
                    raise Refusal(f"Row {item['line']}: {item['name']} already exists at the top.",
                                  "account_exists")
        new, kept = list(filed), 0
    else:
        for row in sorted(books, key=lambda entry: entry["number"]):
            match = file_by_number.get(row["number"])
            if match is None:
                raise Refusal(f"{row['number']} {row['name']} is in the books and not in the file; "
                              "replace keeps every account, so add its row to the file.", "chart_replace_keeps")
            _check_kept(row, match, books_parent[row["number"]])
        new = [item for item in filed if item["number"] not in by_number]
        kept = len(books)
    for item in new:
        item["side"] = _side_for(item["role"], item["root"], catalogue)
    groups = sum(1 for item in new if item["group"])
    lines = []
    for item in new[:20]:
        parent = item["parent"]
        if parent:
            pname = by_number[parent]["name"] if parent in by_number else file_by_number[parent]["name"]
            lines.append(f"{item['number']} {item['name']} under {parent} {pname}")
        else:
            lines.append(f"{item['number']} {item['name']}")
    read_set = [("company", ctx.company_id)] + [("account", row["id"]) for row in books]
    if mode == "replace":
        read_set.append(("posting_chain_head", ctx.company_id))
    return {"added": len(new), "groups": groups, "leaves": len(new) - groups, "kept": kept,
            "lines": lines, "read_set": read_set, "new": new, "by_number": by_number,
            "file_by_number": file_by_number}


def _parents_first(new: list[dict], by_number: dict[str, dict]) -> list[dict]:
    """New rows with each parent before its children."""
    ordered, done, remaining = [], set(), list(new)
    while remaining:
        progressed = False
        for item in list(remaining):
            parent = item["parent"]
            if not parent or parent in by_number or parent in done:
                ordered.append(item)
                done.add(item["number"])
                remaining.remove(item)
                progressed = True
        if not progressed:
            ordered.extend(remaining)
            break
    return ordered


def _answer(plan: dict) -> dict:
    return {"added": plan["added"], "groups": plan["groups"], "leaves": plan["leaves"],
            "kept": plan["kept"], "lines": plan["lines"],
            "read_set": [[table, key] for table, key in plan["read_set"]]}


def preview_chart_file(ctx: Ctx, inp: ChartFileIn) -> dict:
    """Check the file's rows and answer what the caller's card shows."""
    return _answer(_plan(ctx, inp.mode, inp.rows))


def write_chart_file(ctx: Ctx, inp: ChartFileIn) -> dict:
    """Check again under the caller's approved commit, then insert the new rows."""
    plan = _plan(ctx, inp.mode, inp.rows)
    ids = {number: row["id"] for number, row in plan["by_number"].items()}
    for item in _parents_first(plan["new"], plan["by_number"]):
        aid = new_id()
        ctx.conn.execute(m.account.insert().values(
            id=aid, company_id=ctx.company_id, number=item["number"], name=item["name"],
            root_type=item["root"], account_type=item["role"], is_group=item["group"],
            parent_id=ids.get(item["parent"]) if item["parent"] else None,
            frozen=item["frozen"], normal_side=item["side"]))
        ids[item["number"]] = aid
    audit(ctx, "import_chart", detail={"mode": inp.mode, "added": plan["added"],
                                       "groups": plan["groups"], "leaves": plan["leaves"],
                                       "kept": plan["kept"]})
    books = _books(ctx)
    read_set: list[tuple[str, str]] = ([("company", ctx.company_id)]
                                       + [("account", row["id"]) for row in books])
    if inp.mode == "replace":
        read_set.append(("posting_chain_head", ctx.company_id))
    plan["read_set"] = read_set
    return _answer(plan)


def insert_accounts(ctx: Ctx, inp: InsertIn) -> dict:
    """Insert the caller's rows, parents first, with one audit row.

    Each row with a role goes through the chart's own role check; this
    service holds no role check of its own.
    """
    wanted = [{
        "number": entry.number.strip(), "name": entry.name.strip(), "parent": entry.parent.strip(),
        "role": (entry.role or "").strip() or None, "is_group": bool(entry.is_group)} for entry in inp.rows]
    books = _books(ctx)
    by_number = {row["number"]: row for row in books}
    seen: set[str] = set()
    for item in wanted:
        if item["number"] in seen:
            raise Refusal(f"Account number {item['number']} appears twice.", "chart_duplicate")
        seen.add(item["number"])
    planned: list[dict] = []
    catalogue = _catalogue(ctx)
    for item in wanted:
        parent = shared.find_account(ctx, item["parent"])
        if not parent["is_group"]:
            raise Refusal(f"{parent['number']} {parent['name']} is not a group; pick a group.",
                          "parent_not_group")
        if parent["frozen"]:
            raise Refusal(f"{parent['number']} {parent['name']} is frozen.", "frozen_account")
        if item["number"] in by_number:
            held = by_number[item["number"]]
            raise Refusal(f"Account number {item['number']} is already used by {held['name']}.",
                          "account_number_used")
        want = _norm_name(item["name"])
        for row in books:
            if row["parent_id"] == parent["id"] and _norm_name(row["name"]) == want:
                raise Refusal(f"{item['name']} already exists under {parent['number']} {parent['name']}.",
                              "account_exists")
        for done in planned:
            if done["parent_id"] == parent["id"] and _norm_name(done["name"]) == want:
                raise Refusal(f"{item['name']} already exists under {parent['number']} {parent['name']}.",
                              "account_exists")
        if item["role"]:
            check_role(ctx, {"id": None, "company_id": ctx.company_id, "number": item["number"],
                             "name": item["name"], "root_type": parent["root_type"],
                             "is_group": item["is_group"]}, item["role"])
        planned.append({**item, "root": parent["root_type"], "parent_id": parent["id"],
                        "side": _side_for(item["role"], parent["root_type"], catalogue)})
    ordered = _insert_order(planned, by_number)
    for item in ordered:
        aid = new_id()
        ctx.conn.execute(m.account.insert().values(
            id=aid, company_id=ctx.company_id, number=item["number"], name=item["name"],
            root_type=item["root"], account_type=item["role"], is_group=item["is_group"],
            parent_id=item["parent_id"], frozen=False, normal_side=item["side"]))
    audit(ctx, "insert_accounts", detail={"added": len(ordered)})
    books = _books(ctx)
    lines = []
    for item in ordered:
        prow = next(row for row in books if row["id"] == item["parent_id"])
        lines.append(f"{item['number']} {item['name']} under {prow['number']} {prow['name']}")
    return {"added": len(ordered), "lines": lines,
            "read_set": [["company", ctx.company_id]] + [["account", row["id"]] for row in books]}


def _insert_order(planned: list[dict], by_number: dict[str, dict]) -> list[dict]:
    """Planned rows with each parent before its children."""
    numbers = {item["number"] for item in planned}
    parent_of = {}
    for item in planned:
        found = next((row for row in by_number.values() if row["id"] == item["parent_id"]), None)
        parent_of[item["number"]] = None
        for cand in planned:
            if cand["number"] == (found["number"] if found else None) and cand["number"] in numbers:
                parent_of[item["number"]] = cand["number"]
    ordered, done, remaining = [], set(), list(planned)
    while remaining:
        progressed = False
        for item in list(remaining):
            parent = parent_of[item["number"]]
            if not parent or parent in done:
                ordered.append(item)
                done.add(item["number"])
                remaining.remove(item)
                progressed = True
        if not progressed:
            ordered.extend(remaining)
            break
    return ordered


def check_named_role(ctx: Ctx, inp: CheckRoleIn) -> dict:
    """The account the owner names, sent through the chart's own role check."""
    account = shared.find_account(ctx, inp.account)
    return {"number": account["number"], "name": account["name"], "role": check_role(ctx, account, inp.role)}


PREVIEW_CHART_FILE = Service("preview_chart_file", "read", ChartFileIn, ChartFileOut, preview_chart_file)
WRITE_CHART_FILE = Service("write_chart_file", "write", ChartFileIn, ChartFileOut, write_chart_file)
INSERT_ACCOUNTS = Service("insert_accounts", "write", InsertIn, InsertOut, insert_accounts)
CHECK_ROLE = Service("check_role", "read", CheckRoleIn, CheckRoleOut, check_named_role)
SERVICES = [PREVIEW_CHART_FILE, WRITE_CHART_FILE, INSERT_ACCOUNTS, CHECK_ROLE]
