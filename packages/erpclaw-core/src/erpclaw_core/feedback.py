"""Feedback about the app: off until the owner switches it on by a card, kept in the books, taken as a file.

Feedback is off in every company until the owner approves the consent card; the card's own commit writes the live
consent record (`feedback_consent`). While a record is live, a person's feedback is saved by a card (`give_feedback`)
with its date (`feedback_answer`), and each save makes the feedback file again. The withdraw card flips the record to
withdrawn: from then on the capture and the file refuse, and the saved answers stay in the books.

The feedback file is made in one place only (`make_file`), and the whole of its content passes the scan (`scan`)
before any byte is made. It masks recognized keys and named credential values, links, mail addresses, ids, amounts
and phone numbers in known shapes, and matching names from the books. It can miss names or mask an entire answer,
so the words ask the owner to read the file before sending it. The file is stored and
read back through the core file store, as JSON text that only the feedback voucher takes. The owner downloads it from
the books server; the engine sends it nowhere itself, and the read `get_feedback_file` answers the chat with it as
any read does.
"""
from __future__ import annotations

import hashlib
import json
import re
from typing import Annotated

from pydantic import Field
from sqlalchemy import inspect, select, text
from sqlalchemy.engine import Connection, RowMapping

from . import credentials, db, dialect, files as file_store, models as m, principals
from .common import Ctx, Refusal, audit, company_ctx, new_id, now
from .company_contracts import resolution_field
from .contracts import Contract, Input, Preview, Result, Shown, WriteContract, state_token
from .declarations import ToolPlace
from .money import MINOR_UNITS
from .outcomes import committed_result
from .plugin_text import say

CONSENT = "consent_feedback"
GIVE = "give_feedback"
FILE = "get_feedback_file"
WITHDRAW = "withdraw_feedback_consent"

#: The version of the consent words below. A record given under other words is not live: the owner is asked again.
WORDING_VERSION = "3"
FORMAT = "erpclaw-feedback/1"
FILE_NAME = "erpclaw-feedback.json"
DOWNLOAD_PATH = "/feedback/file"  # the books server's route for the file
ANSWER_MAX = 500  # one piece of feedback, as a card line shows it whole
LOCK_CLASS = 7_303_621  # the advisory lock class of a company's feedback switch; the key comes from its id

SEND_NOTICE = ("ERPClaw itself sends no feedback anywhere. What you send in chat goes to the model's provider. "
               "If you ask for the file there, the provider can see it unless the app's key check withholds the reply.")

TEXT = {
    "consent_title": "Switch on feedback",
    "withdraw_title": "Switch off feedback",
    "give_title": "Save feedback",
    "answer": "Feedback",
    "in_file": "In the file",
    # the consent card's words, in this order
    "purpose": "Feedback helps us improve the app. It stays off until you approve this card.",
    "kept": "When it is on, the assistant saves the feedback you give, with its date, in these books. "
            "Nothing else is collected.",
    "scan": "When the app makes the file, it masks keys, passwords, ids, amounts, mail addresses, phone numbers and "
            "links in the shapes it knows, and the names of this company, its customers, suppliers, items and people "
            "written exactly as these books hold them,",
    "scan_tail": "except the owner principal's name and names under two letters. "
                 "Other text stays, so read the file before you send it.",
    "scan_keys": "The key shapes include Stripe live secret keys, Stripe live restricted keys, Stripe webhook signing "
                 "secrets, Google AIza API keys, Anthropic API keys, GitLab access tokens and Hugging Face access "
                 "tokens. The scan can mask a whole answer.",
    "send": SEND_NOTICE + " You download the feedback file on the books page. You choose whether to send the file to us.",
    "training": "We use what you send to improve the app only, never to train AI models.",
    "undo": "You can switch feedback off at any time with a card. Your saved feedback stays in these books; "
            "a file you already sent can't be recalled.",
    # the withdraw card's words
    "stops": "The assistant stops saving feedback, and the feedback file can't be taken from now on.",
    "stays": "Your saved feedback stays in these books.",
    "sent": "A file you already sent can't be recalled.",
    # the capture card's words
    "dated": "Saved in these books with today's date.",
    "names_gap": "Only names written as these books hold them are taken out, so read the line In the file before "
                 "you approve.",
    "nothing_posted": "Nothing is posted.",
    # refusals
    "off_capture": "Feedback is switched off for these books, so nothing was saved. "
                   "The owner can switch it on with a card.",
    "off_file": "Feedback is switched off for these books, so there is no feedback file to take.",
    "already_on": "Feedback is already switched on for these books; nothing was changed.",
    "already_off": "Feedback is already switched off for these books; nothing was changed.",
    "file_forbidden": "You may not take this company's feedback file.",
    # results
    "switched_on": "Switched feedback on. " + SEND_NOTICE + " You choose whether to send the file to us.",
    "saved": "Saved your feedback in these books and in the feedback file.",
    "switched_off": "Switched feedback off. Your saved feedback stays in these books.",
    "file": "This is the feedback file. When the app makes the file, it masks keys, passwords, ids, amounts, mail "
            "addresses, phone numbers and links in the shapes it knows, and the names of the company, its customers, "
            "suppliers, items and people written exactly as these books hold them, except the owner principal's name "
            "and names under two letters; other text stays. The key shapes include Stripe live secret keys, Stripe "
            "live restricted keys, Stripe webhook signing secrets, Google AIza API keys, Anthropic API keys, GitLab "
            "access tokens and Hugging Face access tokens. The scan can mask a whole answer. The owner downloads it "
            "on the books page at /feedback/file, reads it and decides whether to send it.",
}
CONSENT_WORDS = ("purpose", "kept", "scan", "scan_tail", "scan_keys", "send", "training", "undo", "nothing_posted")
WITHDRAW_WORDS = ("stops", "stays", "sent", "nothing_posted")
GIVE_WORDS = ("dated", "names_gap", "nothing_posted")


# --- the switch ------------------------------------------------------------------------------------------------------

def live_row(conn: Connection, company_id: str) -> RowMapping | None:
    """The company's record marked live, its evidence unchecked: what the switch cards read."""
    fc = m.feedback_consent
    return conn.execute(select(fc).where(fc.c.company_id == company_id, fc.c.status == "live")).mappings().first()


def live(conn: Connection, company_id: str) -> RowMapping | None:
    """The live record, only while its consent card still shows it: the approval consumed, its outcome committed,
    the stored card unchanged, and the consent words the ones in force. Every capture and every file checks this."""
    from .approvals import _fields, digest

    row = live_row(conn, company_id)
    if row is None or row["wording_version"] != WORDING_VERSION:
        return None
    grant = conn.execute(select(m.approval).where(
        m.approval.c.id == row["approval_id"], m.approval.c.company_id == company_id,
        m.approval.c.operation_key == row["id"], m.approval.c.contract == CONSENT,
        m.approval.c.status == "consumed")).mappings().first()
    if grant is None:
        return None
    outcome = conn.execute(select(m.operation_outcome.c.key).where(
        m.operation_outcome.c.key == row["id"], m.operation_outcome.c.company_id == company_id,
        m.operation_outcome.c.approval_id == row["approval_id"],
        m.operation_outcome.c.card_digest == grant["digest"], m.operation_outcome.c.status == "committed")).first()
    if outcome is None:
        return None
    try:
        args, read_set, card = (json.loads(grant[name]) for name in ("args_json", "read_set_json", "card_json"))
        if digest(_fields(grant, args, read_set, card)) != grant["digest"]:
            return None
    except (AttributeError, KeyError, TypeError, ValueError):
        return None
    return row


def _lock_switch(ctx: Ctx) -> None:
    """One switch change of a company at a time, to the end of the transaction."""
    key = int.from_bytes(hashlib.sha256(ctx.company_id.encode()).digest()[:4], "big", signed=True)
    dialect.advisory_lock(ctx.conn, key, LOCK_CLASS)


# --- the scan --------------------------------------------------------------------------------------------------------

MASKS = {"key": "[key]", "link": "[link]", "mail": "[mail]", "id": "[id]", "name": "[name]", "amount": "[amount]",
         "phone": "[phone]"}

_PRIVATE_KEY = re.compile(r"-----BEGIN [A-Z0-9 ]*PRIVATE KEY-----.*?(?:-----END [A-Z0-9 ]*PRIVATE KEY-----|\Z)", re.S)
_LINK = re.compile(r"(?i)\b(?:https?|ftp)://[^\s<>\"']+|\bwww\.[^\s<>\"']+")
_LINK_TAIL = ".,;:!?)]}"
_MAIL = re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)*\.[A-Za-z]{2,}")
_IDS = (re.compile(r"\b[0-9A-Fa-f]{8}-[0-9A-Fa-f]{4}-[0-9A-Fa-f]{4}-[0-9A-Fa-f]{4}-[0-9A-Fa-f]{12}\b"),
        re.compile(r"\b[0-9A-Fa-f]{32,}\b"))
_NUMBER = r"\d{1,3}(?:,\d{3})+(?:\.\d+)?|\d+(?:\.\d+)?"
_CODES = "|".join(sorted(MINOR_UNITS, key=lambda code: (-len(code), code)))
_AMOUNT = re.compile(
    rf"[$€£¥₹]\s?(?:{_NUMBER})"  # a currency sign, then the figure
    rf"|(?<![A-Za-z])(?:{_CODES})\s?(?:{_NUMBER})(?!\d)"  # a currency code, then the figure
    rf"|(?<![\w.,])(?:{_NUMBER})\s?(?:{_CODES})(?![A-Za-z])"  # the figure, then a currency code
    rf"|(?<![\w.,])\d{{1,3}}(?:,\d{{3}})+(?:\.\d+)?(?!\d|[.,]\d)"  # a figure with thousands marks
    r"|(?<![\w.,])\d+\.\d{2}(?!\d|\.\d)")  # a figure with two decimals, as money is written
_PHONE = re.compile(r"(?<![\w+\[])\+?\(?\d[\d ().-]{5,}\d(?![\w\]])")
_DATE = re.compile(r"\d{4}-\d{2}-\d{2}")


def _key_spans(text: str, offsets, field_ends: dict[int, int]) -> list[tuple[int, int]]:
    """Offsets in the original answer of credentials visible in this text, including their full values."""
    spans = [(*found.span(), "private_key") for found in _PRIVATE_KEY.finditer(text)]
    for label, shape in credentials.CREDENTIAL_SHAPES:
        if label == "private_key":  # its span already includes the body
            continue
        pos = 0
        while (found := shape.search(text, pos)) is not None:
            start, end = found.span()
            spans.append((start, end, label))
            if end == len(text):
                break
            # Provider shapes can overlap even another match of the same shape.
            pos = end if label == "password_assignment" else start + 1

    expanded = []
    block_end = 0
    for start, end, label in sorted(spans):
        left, right = offsets[start], offsets[end]
        if label == "password_assignment":
            # A name inside a private-key block belongs to that block. One inside a quoted value is still read:
            # its own value may end later than the quoted one, and the merged mask must reach that end.
            if left < block_end:
                continue
            if right in field_ends:
                right = field_ends[right]
            else:
                right = offsets[credentials.value_end(text, end)]
        if label == "private_key":
            block_end = max(block_end, right)
        expanded.append((left, right))
    return expanded


def _merge_spans(spans):
    """An assignment, block or group of overlapping provider shapes counts as one mask."""
    merged = []
    for start, end in sorted(spans):
        if merged and start < merged[-1][1]:
            merged[-1] = (merged[-1][0], max(merged[-1][1], end))
        else:
            merged.append((start, end))
    return merged


_JSON_STRING = re.compile(r'"(?:[^"\\]|\\.)*"')
# Each decoded character occupies one offset, including a pair of UTF-16 surrogate escapes.
_JSON_CHAR = re.compile(r'\\u[dD][89aAbB][0-9a-fA-F]{2}\\u[dD][c-fC-F][0-9a-fA-F]{2}|\\u[0-9a-fA-F]{4}|\\.|[^\\]')
_FIELD_COLON = re.compile(r"\s*:\s*")


def _decoded_spans(text: str, offsets, field_ends: dict[int, int]):
    """Read each JSON string in its original context. Map nested hits back to the same source offsets."""
    for start, end, _ in credentials._json_parts(text):
        for token in _JSON_STRING.finditer(text, start, end):
            value = json.loads(token.group())
            colon = _FIELD_COLON.match(text, token.end())
            if colon and credentials.CREDENTIAL_FIELD.fullmatch(value):
                # Compact JSON may have no whitespace between a numeric value and the next field.
                field_value, value_end = json.JSONDecoder().raw_decode(text, colon.end())
                field_ends[offsets[colon.end()]] = offsets[value_end]
                if credentials.named_credential(value, field_value):
                    yield offsets[token.start()], offsets[value_end]
            if not credentials.JSON_START.search(value) and not credentials.scan_text(value):
                continue
            inner = [offsets[c.start()] for c in _JSON_CHAR.finditer(text, token.start() + 1, token.end() - 1)]
            inner.append(offsets[token.end() - 1])
            yield from _decoded_spans(value, inner, field_ends)
            yield from _key_spans(value, inner, field_ends)


def _read_key_spans(text: str, offsets, field_ends):
    """Read intact JSON first. A quoted credential can itself exhaust the search for embedded JSON."""
    try:
        yield from _decoded_spans(text, offsets, field_ends)
    except (credentials._Unreadable, RecursionError):
        visible = _merge_spans(_key_spans(text, offsets, field_ends))
        first = credentials.JSON_START.search(text)
        last = max(text.rfind("]"), text.rfind("}"))
        if first and any(left <= first.start() and right > max(first.start(), last) for left, right in visible):
            # Every possible complete object or array is inside a value that is already going away.
            return
        # Keep the surrounding JSON intact so a later encoded key remains discoverable.
        retry = list(text)
        for label, shape in credentials.CREDENTIAL_SHAPES:
            if label != "password_assignment":
                continue
            for left, right in visible:
                found = shape.match(text, left, right)
                if found and text.startswith(('"', "'", '\\"', "\\'"), found.end()):
                    end = min(credentials.value_end(text, found.end()), right)
                    for bracket in credentials.JSON_START.finditer(text, found.end(), end):
                        retry[bracket.start()] = " "
        source = "".join(retry)
        if source == text:
            raise
        yield from _decoded_spans(source, offsets, field_ends)


def _keys(text: str) -> tuple[str, int]:
    mask = MASKS["key"]
    offsets = range(len(text) + 1)
    field_ends = {}
    # Inspect the intact JSON before a visible assignment can remove its delimiters.
    decoded = []
    unreadable = False
    try:
        decoded.extend(_read_key_spans(text, offsets, field_ends))
    except (credentials._Unreadable, RecursionError):
        unreadable = True
    visible = _merge_spans(_key_spans(text, offsets, field_ends))
    if decoded or unreadable:
        all_spans = _merge_spans([*visible, *decoded])
        if unreadable or all_spans != visible:
            return mask, len(all_spans)

    count = len(visible)
    words = []
    at = 0
    for start, end in visible:
        words.extend((text[at:start], mask))
        at = end
    masked = "".join(words) + text[at:]
    remaining = credentials.check(masked)
    if remaining == credentials.UNREADABLE:
        return mask, count
    if remaining:
        return mask, count + 1
    return masked, count


def _links(text: str) -> tuple[str, int]:
    count = 0

    def one(found) -> str:
        nonlocal count
        count += 1
        link = found.group(0)
        tail = link[len(link.rstrip(_LINK_TAIL)):]
        return MASKS["link"] + tail

    return _LINK.sub(one, text), count


def _phones(text: str) -> tuple[str, int]:
    """Runs of seven to fifteen digits written as a phone number is (a leading +, or a group of three digits); an
    ISO date is never one."""
    count = 0

    def one(found) -> str:
        nonlocal count
        run = found.group(0)
        digits = sum(c.isdigit() for c in run)
        if not 7 <= digits <= 15 or not (run.startswith("+") or re.search(r"\d{3}", run)):
            return run
        count += 1
        return MASKS["phone"]

    out, at = [], 0
    for date in _DATE.finditer(text):
        out += [_PHONE.sub(one, text[at:date.start()]), date.group(0)]
        at = date.end()
    out.append(_PHONE.sub(one, text[at:]))
    return "".join(out), count


def _names(ctx: Ctx) -> re.Pattern | None:
    """The names these books hold: the company's, its customers' and suppliers', its items', every person's but
    the owner principal's (that name is a role's word), and those in the columns an app declares as holding names,
    switched on or off. Matched whole, in any case, the longest first."""
    from .plugins import name_columns

    names = {ctx.company_name}
    names.update(ctx.conn.execute(select(m.party.c.name).where(m.party.c.company_id == ctx.company_id)).scalars())
    names.update(ctx.conn.execute(select(m.item.c.name).where(m.item.c.company_id == ctx.company_id)).scalars())
    names.update(ctx.conn.execute(select(m.principal.c.name).where(m.principal.c.name != principals.OWNER)).scalars())
    present = set(inspect(ctx.conn).get_table_names())  # an app that was never installed has no table here
    for table, column in name_columns():
        if table in present:
            columns = db.metadata.tables[table].c
            names.update(ctx.conn.execute(
                select(columns[column]).where(columns.company_id == ctx.company_id).distinct()).scalars())
    names = sorted({n.strip() for n in names if n and len(n.strip()) >= 2}, key=lambda n: (-len(n), n))
    if not names:
        return None
    return re.compile(rf"(?<![\w\[])(?:{'|'.join(re.escape(n) for n in names)})(?![\w\]])", re.IGNORECASE)


def _mask(text: str, names: re.Pattern | None, counts: dict[str, int]) -> str:
    text, n = _keys(text)
    counts["key"] += n
    after_keys = text
    text, n = _links(text)
    counts["link"] += n
    for kind, shapes in (("mail", (_MAIL,)), ("id", _IDS), ("name", (names,) if names else ()),
                         ("amount", (_AMOUNT,))):
        for shape in shapes:
            text, n = shape.subn(MASKS[kind], text)
            counts[kind] += n
    text, n = _phones(text)
    counts["phone"] += n
    # Replacing an amount or another value can expose the boundary of a key.
    if text != after_keys and credentials.check(text):
        text, n = _keys(text)
        counts["key"] += n
    return text


def scan(ctx: Ctx, content):
    """The one scan before a feedback file is made: every text in `content`, a text or the whole file content at
    any depth, with keys in the credential check's shapes and the value after a credential's name, links, mail
    addresses, ids, amounts and phone numbers in their shapes, and the names `_names` reads, taken out. Returns the
    content in the same shape and how many of each kind were taken out."""
    names = _names(ctx)
    counts = dict.fromkeys(MASKS, 0)

    def walk(value):
        if isinstance(value, str):
            return _mask(value, names, counts)
        if isinstance(value, dict):
            return {k: walk(v) for k, v in value.items()}
        if isinstance(value, (list, tuple)):
            return [walk(v) for v in value]
        return value

    return walk(content), counts


# --- the file --------------------------------------------------------------------------------------------------------

def _canonical(value) -> str:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False)


def make_file(ctx: Ctx, consent) -> bytes:
    """The feedback file of one consent: every answer saved under it, oldest first. The only builder of the file: its
    whole content passes the scan before any byte is made. `digest` is the SHA-256 of the canonical JSON (sorted
    keys, no blank space) of every other field, so a receiver can check the file arrived whole."""
    a = m.feedback_answer
    rows = ctx.conn.execute(select(a.c.answered_on, a.c.answer).where(
        a.c.company_id == ctx.company_id, a.c.consent_id == consent["id"]).order_by(a.c.created_at, a.c.id)).all()
    content = {"format": FORMAT, "made_on": ctx.today.isoformat(), "wording_version": consent["wording_version"],
               "training": False,
               "answers": [{"date": day.isoformat(), "answer": words} for day, words in rows]}
    content, counts = scan(ctx, content)
    content["masked"] = counts
    content["digest"] = hashlib.sha256(_canonical(content).encode("utf-8")).hexdigest()
    return (json.dumps(content, indent=2, ensure_ascii=False) + "\n").encode("utf-8")


def _store_file(ctx: Ctx, consent) -> str:
    return file_store.put(ctx, make_file(ctx, consent), file_store.FEEDBACK_TYPE,
                          (file_store.FEEDBACK_VOUCHER, consent["id"]))


def read_file(ctx: Ctx) -> bytes:
    """The live consent's newest feedback file, read back through the file store while its bytes still match."""
    consent = live(ctx.conn, ctx.company_id)
    if consent is None:
        raise Refusal(TEXT["off_file"], "feedback_off")
    f = m.file_object
    file_id = ctx.conn.execute(select(f.c.id).where(
        f.c.company_id == ctx.company_id, f.c.voucher_type == file_store.FEEDBACK_VOUCHER,
        f.c.voucher_id == consent["id"]).order_by(f.c.created_at.desc(), f.c.id.desc())).scalar()
    if file_id is None:
        raise Refusal(say("file_not_found"), "file_not_found")
    return file_store.get(ctx, file_id)


def download(engine, person: dict | None) -> bytes:
    """The file's bytes for the books server's download: only for a person holding manage_secrets (the owner's
    right, as for the consent), and only while feedback is on. `person` is None in the page's open mode."""
    with db.read_only(engine) as conn:
        ctx = company_ctx(conn)
        if person is not None:
            principals.require(conn, person, ctx.company_id, "manage_secrets")
        return read_file(ctx)


# --- the cards and the read ------------------------------------------------------------------------------------------

class SwitchFeedback(Input):
    def takes_no_date(self, ctx: Ctx) -> bool:
        return True


class GiveFeedback(Input):
    answer: Annotated[str, resolution_field("text")] = Field(
        min_length=1, max_length=ANSWER_MAX,
        description="The person's feedback about the app, in their own words, as they gave it.")

    def takes_no_date(self, ctx: Ctx) -> bool:
        return True


class GetFeedbackFile(Input):
    pass


def _shown(ctx: Ctx, title: str, words: tuple[str, ...], lines: list[tuple[str, str]]):
    sh = Shown(ctx.currency)
    sh.title(title)
    for label, value in lines:
        sh.line(label, value)
    for word in words:
        sh.book(TEXT[word])
    return sh.card()


def _previous_consent(ctx: Ctx) -> RowMapping | None:
    row = live_row(ctx.conn, ctx.company_id)
    if row is not None and row["wording_version"] == WORDING_VERSION:
        raise Refusal(TEXT["already_on"], "feedback_on")
    return row


def preview_consent(ctx: Ctx, inp: SwitchFeedback) -> Preview:
    previous = _previous_consent(ctx)
    card = _shown(ctx, TEXT["consent_title"], CONSENT_WORDS, [])
    return Preview(card, state_token(ctx.company_id, previous["id"] if previous else "off", WORDING_VERSION))


def commit_consent(ctx: Ctx, inp: SwitchFeedback, key: str) -> Result:
    """The live record, in this card's own commit, and the feedback file with no answer yet."""
    _lock_switch(ctx)
    previous = _previous_consent(ctx)
    detail = {"wording_version": WORDING_VERSION}
    if previous is not None:
        _end_consent(ctx, previous, key)
        detail["supersedes"] = previous["id"]
    record = {"id": key, "company_id": ctx.company_id, "wording_version": WORDING_VERSION, "status": "live",
              "consented_at": now(), "consented_by": ctx.actor, "approval_id": ctx.extra["commit"]}
    ctx.conn.execute(m.feedback_consent.insert().values(**record))
    _store_file(ctx, record)
    audit(ctx, CONSENT, "feedback_consent", key, approval_id=record["approval_id"], detail=detail)
    return Result(TEXT["switched_on"], {"status": "live"})


def _withdraw_plan(ctx: Ctx) -> RowMapping:
    row = live_row(ctx.conn, ctx.company_id)
    if row is None:
        raise Refusal(TEXT["already_off"], "feedback_off")
    return row


def preview_withdraw(ctx: Ctx, inp: SwitchFeedback) -> Preview:
    row = _withdraw_plan(ctx)
    card = _shown(ctx, TEXT["withdraw_title"], WITHDRAW_WORDS, [])
    return Preview(card, state_token(row["id"], row["status"]))


def _end_consent(ctx: Ctx, row: RowMapping, key: str) -> None:
    """Keep the operation that ended this grant, whether the owner switched off or approved new words."""
    fc = m.feedback_consent
    ctx.conn.execute(fc.update().where(fc.c.id == row["id"], fc.c.status == "live").values(
        status="withdrawn", withdrawn_at=now(), withdrawn_by=ctx.actor, withdrawn_key=key))


def commit_withdraw(ctx: Ctx, inp: SwitchFeedback, key: str) -> Result:
    row = _withdraw_plan(ctx)
    _end_consent(ctx, row, key)
    audit(ctx, WITHDRAW, "feedback_consent", row["id"], approval_id=ctx.extra["commit"])
    return Result(TEXT["switched_off"], {"status": "withdrawn"})


def _give_plan(ctx: Ctx) -> RowMapping:
    consent = live(ctx.conn, ctx.company_id)
    if consent is None:
        raise Refusal(TEXT["off_capture"], "feedback_off")
    return consent


def preview_give(ctx: Ctx, inp: GiveFeedback) -> Preview:
    consent = _give_plan(ctx)
    masked, _ = scan(ctx, inp.answer)
    card = _shown(ctx, TEXT["give_title"], GIVE_WORDS, [(TEXT["answer"], inp.answer), (TEXT["in_file"], masked)])
    return Preview(card, state_token(consent["id"], ctx.today.isoformat(), inp.answer, masked))


def commit_give(ctx: Ctx, inp: GiveFeedback, key: str) -> Result:
    """One answer with today's date, then the feedback file made again with it."""
    consent = _give_plan(ctx)
    answer_id = new_id()
    ctx.conn.execute(m.feedback_answer.insert().values(
        id=answer_id, company_id=ctx.company_id, consent_id=consent["id"], answered_on=ctx.today,
        answer=inp.answer, created_at=now()))
    _store_file(ctx, consent)
    audit(ctx, GIVE, "feedback_answer", answer_id)
    return Result(TEXT["saved"], {"date": ctx.today.isoformat()})


def run_file(ctx: Ctx, inp: GetFeedbackFile) -> Result:
    # The door checks only `view` on reads, so the file read checks the download right itself.
    caller = ctx.conn.execute(select(m.principal).where(m.principal.c.name == ctx.actor)).mappings().first()
    if caller is None or caller["disabled"] or not principals.holds(ctx.conn, caller["id"], ctx.company_id,
                                                                     "manage_secrets"):
        raise Refusal(TEXT["file_forbidden"], "forbidden")
    data = read_file(ctx)
    return Result(TEXT["file"], {"name": FILE_NAME, "path": DOWNLOAD_PATH, "content": data.decode("utf-8")})


def _committed(name: str):
    return lambda ctx, key: committed_result(ctx, key, contract=name)


def _read_set_consent(ctx: Ctx, inp: SwitchFeedback) -> list[tuple[str, str]]:
    previous = _previous_consent(ctx)
    return [("feedback_consent", previous["id"])] if previous is not None else []


def _read_set_give(ctx: Ctx, inp: GiveFeedback) -> list[tuple[str, str]]:
    return [("feedback_consent", _give_plan(ctx)["id"])]


def _read_set_withdraw(ctx: Ctx, inp: SwitchFeedback) -> list[tuple[str, str]]:
    return [("feedback_consent", _withdraw_plan(ctx)["id"])]


CONSENT_FEEDBACK = WriteContract(
    CONSENT, "core", "write",
    "Ask the owner to switch on feedback about the app. Once the owner approves, the person's feedback can be saved "
    "in these books for a file the owner downloads and may send. Off until then.",
    SwitchFeedback, preview=preview_consent, commit=commit_consent, find_by_operation_key=_committed(CONSENT),
    read_set=_read_set_consent, plain="switch feedback on", planned_name="switching feedback on",
    moves_money=False, no_date_reason={"en": "Switching feedback on posts nothing."}, policy_class="ask")

GIVE_FEEDBACK = WriteContract(
    GIVE, "core", "write",
    "Save the person's feedback about the app, in their own words, while feedback is switched on.",
    GiveFeedback, preview=preview_give, commit=commit_give, find_by_operation_key=_committed(GIVE),
    read_set=_read_set_give, plain="save feedback about the app", planned_name="saving feedback",
    moves_money=False, no_date_reason={"en": "Feedback is saved with today's date and posts nothing."}, policy_class="ask")

GET_FEEDBACK_FILE = Contract(
    FILE, "core", "read",
    "Give the feedback file: the saved feedback after its scan, which takes out keys, passwords, ids, amounts, mail "
    "addresses, phone numbers and links in the shapes it knows and the names of the company, its customers, "
    "suppliers, items and people written exactly as the books hold them (except the owner principal's name and "
    "names under two letters), for the owner to read, download and send.",
    GetFeedbackFile, run=run_file, plain="give the feedback file", planned_name="giving the feedback file")

WITHDRAW_FEEDBACK_CONSENT = WriteContract(
    WITHDRAW, "core", "write",
    "Ask the owner to switch feedback off. The feedback saved so far stays in these books.",
    SwitchFeedback, preview=preview_withdraw, commit=commit_withdraw, find_by_operation_key=_committed(WITHDRAW),
    read_set=_read_set_withdraw, plain="switch feedback off", planned_name="switching feedback off",
    moves_money=False, no_date_reason={"en": "Switching feedback off posts nothing."}, policy_class="ask")

CONTRACTS = [CONSENT_FEEDBACK, GIVE_FEEDBACK, GET_FEEDBACK_FILE, WITHDRAW_FEEDBACK_CONSENT]

# Where the four sit among the company tools, and the right that approves each switch card: the owner's, as for the
# hosted model consent. The core manifest merges both with its own (core_contracts.py).
TOOL_AREAS = {CONSENT: ToolPlace(area="company", place=510), GIVE: ToolPlace(area="company", place=520),
              FILE: ToolPlace(area="company", place=530), WITHDRAW: ToolPlace(area="company", place=540)}
RIGHTS = {CONSENT: "manage_secrets", WITHDRAW: "manage_secrets"}
