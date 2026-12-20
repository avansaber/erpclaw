"""Validation and the owner-approved sender settings write."""
from __future__ import annotations

import ipaddress
import json
import re
from typing import Literal

from pydantic import ConfigDict, Field, field_validator
from sqlalchemy import select

from erpclaw_core import approvals, models as m, principals, secrets
from erpclaw_core.common import Ctx, Refusal
from erpclaw_core.contracts import Card, Input, Preview, Result, WriteContract
from erpclaw_core.outbox import ReadCtx, SenderSnapshot

from . import smtp, tables

NAME = "update_email_sender"
# Why a sender card that another person prepared cannot be approved: the commit
# below refuses any card the owner did not both prepare and approve. Every
# sender card says so, for the preview cannot know who prepares it; the page
# and the waiting list then show such a card as not approvable.
ONLY_OWNER = "Only the owner can approve this, and only on a card the owner prepared."
# The submission port with STARTTLS, the usual pair; port 465 is the one that speaks TLS from the start.
STANDARD_PORT, STANDARD_SECURITY = 587, "starttls"
TLS_PORT = 465
LEAVE_OUT = "Leave this out unless the person names it; the books use "
_LABEL = re.compile(r"[a-zA-Z0-9](?:[a-zA-Z0-9-]{0,61}[a-zA-Z0-9])?")
_LOCAL = re.compile(r"[a-zA-Z0-9!#$%&'*+/=?^_`{|}~-]+(?:\.[a-zA-Z0-9!#$%&'*+/=?^_`{|}~-]+)*")


def _hostname(value: str) -> str:
    if not value.isprintable() or any(c.isspace() for c in value):
        raise ValueError("a host must be a hostname")
    try:
        host = value.encode("idna").decode("ascii")
    except UnicodeError:
        raise ValueError("a host must be a hostname") from None
    if len(host) > 253 or not all(_LABEL.fullmatch(label) for label in host.split(".")):
        raise ValueError("a host must be a hostname")
    try:
        ipaddress.ip_address(host)
    except ValueError:
        return host
    raise ValueError("a host must be a hostname")


def _address(value: str) -> str:
    if not value.isprintable() or value.count("@") != 1:
        raise ValueError("give one plain email address")
    local, domain = value.rsplit("@", 1)
    if not _LOCAL.fullmatch(local) or len(local) > 64:
        raise ValueError("give one plain email address")
    # Store SMTP's IDNA form so core also builds an ASCII Message-ID.
    address = local + "@" + _hostname(domain)
    # IDNA can expand the input beyond the frozen outbox header columns.
    if len(address) > 200:
        raise ValueError("the email address is too long")
    return address


class UpdateEmailSender(Input):
    # Reject CR/LF before any whitespace normalization could hide them.
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=False)
    # Match core's frozen outbox header columns before approving settings.
    from_address: str = Field(min_length=3, max_length=200,
                              description="The email address mail is sent from, e.g. books@example.com.")
    display_name: str | None = Field(default=None, max_length=200, description=(
        "The name shown beside the from address. " + LEAVE_OUT + "the company name."))
    smtp_host: str = Field(min_length=1, max_length=253,
                           description="The host name of the mail server that sends the mail, e.g. smtp.example.com.")
    port: int | None = Field(default=None, strict=True, ge=1, le=65535, description=(
        "The mail server's port. " + LEAVE_OUT + "587, or 465 when security is tls."))
    security: Literal["starttls", "tls"] | None = Field(default=None, description=(
        "starttls or tls. " + LEAVE_OUT + "starttls, or tls when the port is 465."))
    username: str | None = Field(default=None, min_length=1, max_length=200, description=(
        "The login name on the mail server. " + LEAVE_OUT + "the from address."))
    reply_to: str | None = Field(default=None, max_length=200,
                                 description="The address replies go to, only if the person named one.")

    @field_validator("from_address", "reply_to")
    @classmethod
    def address(cls, value):
        return None if value is None else _address(value)

    @field_validator("smtp_host")
    @classmethod
    def hostname(cls, value):
        return _hostname(value)

    @field_validator("display_name", "username")
    @classmethod
    def one_line(cls, value):
        if value and not value.isprintable():
            raise ValueError("use one line without control characters")
        return value

    def takes_no_date(self, ctx):
        return True


def sender_row(ctx: Ctx) -> dict | None:
    settings = ReadCtx(ctx.conn.engine, ctx.company_id, "email")
    try:
        return settings.one("email_sender")
    finally:
        settings.close()


def message_sender(ctx: Ctx) -> SenderSnapshot:
    row = sender_row(ctx)
    if row is None:
        raise Refusal("No email account is set up for this company.", "no_email_sender")
    return SenderSnapshot(row["from_address"], row["display_name"], row["reply_to"],
                          ("email_sender", row["id"]))


def _settings(ctx: Ctx, inp: UpdateEmailSender) -> tuple[dict, list[dict]]:
    """The settings the card shows and the commit stores: each value sent as sent, and each one left out filled
    in, with why. Port and security follow each other when only one is sent."""
    values = inp.model_dump()
    filled = []
    if inp.port is None:
        values["port"] = TLS_PORT if inp.security == "tls" else STANDARD_PORT
        if inp.security == "tls":
            filled.append({"field": "port", "value": str(TLS_PORT), "why": "security",
                           "text": f"{TLS_PORT}: you did not send port, and tls uses port {TLS_PORT}."})
        else:
            filled.append({"field": "port", "value": str(STANDARD_PORT), "why": "standard",
                           "text": f"{STANDARD_PORT}: you did not send port, and the standard value is "
                                   f"{STANDARD_PORT}."})
    if inp.security is None:
        values["security"] = "tls" if inp.port == TLS_PORT else STANDARD_SECURITY
        if inp.port == TLS_PORT:
            filled.append({"field": "security", "value": "tls", "why": "port",
                           "text": f"tls: you did not send security, and port {TLS_PORT} uses tls."})
        else:
            filled.append({"field": "security", "value": STANDARD_SECURITY, "why": "standard",
                           "text": f"{STANDARD_SECURITY}: you did not send security, and the standard value is "
                                   f"{STANDARD_SECURITY}."})
    if inp.display_name is None:
        values["display_name"] = ctx.company_name
        filled.append({"field": "display_name", "value": ctx.company_name, "why": "company_name",
                       "text": f"{ctx.company_name}: you did not send display_name, so the company name is used."})
    if inp.username is None:
        values["username"] = inp.from_address
        filled.append({"field": "username", "value": inp.from_address, "why": "from_address",
                       "text": f"{inp.from_address}: you did not send username, so the from address is used."})
    return values, filled


def preview_sender(ctx: Ctx, inp: UpdateEmailSender) -> Preview:
    # Read through the same company-scoped read interface as the connector.
    old = sender_row(ctx)
    values, filled = _settings(ctx, inp)
    lines = [
        ("From address", values["from_address"]), ("Display name", values["display_name"]),
        ("SMTP host", values["smtp_host"]), ("Port", str(values["port"])), ("Security", values["security"]),
        ("Username", values["username"]), ("Reply-To", values["reply_to"] or "Not set"),
        ("Password", "set" if smtp.company_password(ctx.company_id) else "not set"),
    ]
    if old is not None and (old["smtp_host"] != values["smtp_host"] or old["username"] != values["username"]):
        lines.append(("Password after save",
                      "Cleared because the host or user changed. Enter it again."))
    card = Card("Update email sender", lines, [], warnings=[ONLY_OWNER], currency=ctx.currency, filled_in=filled)
    return Preview(card, approvals.digest(card.as_dict()))


def sender_read_set(ctx: Ctx, inp: UpdateEmailSender) -> list[tuple[str, str]]:
    # A stable company-derived key binds both absence and an existing row.
    return [("company", ctx.company_id), ("email_sender", ctx.company_id)]


def commit_sender(ctx: Ctx, inp: UpdateEmailSender, key: str) -> Result:
    aid = approvals.committing(ctx)
    card = ctx.conn.execute(select(m.approval).where(
        m.approval.c.id == aid, m.approval.c.company_id == ctx.company_id,
        m.approval.c.contract == NAME, m.approval.c.operation_key == key,
        m.approval.c.status == "consumed",
    )).mappings().first() if aid else None
    if card is None:
        raise Refusal("Sender settings need an approved settings card.", "not_approved")
    # There is no sender-settings permission in PERMISSIONS. Require the actual
    # owner as both drafter and approver, never ctx.actor or a caller-supplied ID.
    owner = principals.owner(ctx.conn)
    if owner["disabled"] or card["principal_id"] != owner["id"] or card["approved_by"] != owner["id"]:
        raise Refusal("Only the owner may change email sender settings.", "forbidden")
    values, _filled = _settings(ctx, UpdateEmailSender.model_validate(inp.model_dump()))
    old = ctx.conn.execute(select(tables.email_sender).where(
        tables.email_sender.c.company_id == ctx.company_id)).mappings().first()
    old = dict(old) if old else None
    clears = old is not None and (old["smtp_host"] != values["smtp_host"]
                                  or old["username"] != values["username"])
    # Approval holds the company's read-set/chain locks, including when no
    # sender exists yet. Name each updated column so the runtime-policy audit
    # can derive exactly the privileges this write needs.
    changed = ctx.conn.execute(tables.email_sender.update().where(
        tables.email_sender.c.id == ctx.company_id,
        tables.email_sender.c.company_id == ctx.company_id,
    ).values(from_address=values["from_address"], display_name=values["display_name"],
             smtp_host=values["smtp_host"], port=values["port"], security=values["security"],
             username=values["username"], reply_to=values["reply_to"]))
    if changed.rowcount == 0:
        ctx.conn.execute(tables.email_sender.insert().values(
            id=ctx.company_id, company_id=ctx.company_id, **values))
    if clears:
        # A new host or user never gets the old password: the owner enters it again.
        secrets.remove_secret_in_commit(ctx.conn, owner["id"], "smtp_password", ctx.company_id)
    # The host and user the password belongs to, after any clearing: the password
    # the next send would use. Without this binding the send refuses.
    try:
        mail_secret = smtp.company_password(ctx.company_id)
    except Exception:
        mail_secret = None
    bound = smtp.bind_saved_sender(ctx.company_id, values["smtp_host"], values["username"],
                                   (old["smtp_host"], old["username"]) if old else None, mail_secret)
    text = "Email sender settings updated."
    if not bound:
        text += (" The record of the host and user the mail password belongs to could not be written,"
                 " so no mail is sent until a save of these settings writes it.")
    # Core stores this result under its minted key in this same transaction.
    return Result(text, {"company_id": ctx.company_id})


def find_sender(ctx: Ctx, key: str) -> Result | None:
    o, a = m.operation_outcome, m.approval
    raw = ctx.conn.execute(select(o.c.result_json).join(a, a.c.id == o.c.approval_id).where(
        o.c.company_id == ctx.company_id, o.c.key == key, o.c.status == "committed", a.c.contract == NAME
    )).scalar_one_or_none()
    if raw is None:
        return None
    result = json.loads(raw)
    return Result(result["text"], result.get("data", {}))


UPDATE_EMAIL_SENDER = WriteContract(
    NAME, "email", "write", "Update the company's email sender settings, with the owner's approval.",
    UpdateEmailSender, preview=preview_sender, commit=commit_sender, find_by_operation_key=find_sender,
    read_set=sender_read_set,
    moves_money=False, policy_class="ask", no_date_reason={"en": "Changing email settings posts nothing to the books."},
)
