"""Withdraw the live grant selected on a hosted-model consent card."""
from __future__ import annotations

from datetime import timezone

from pydantic import Field
from sqlalchemy import select

from . import dialect, models as m
from . import principals
from .common import Ctx, Refusal
from .contracts import Input, Preview, Result, Shown, WriteContract
from .outcomes import committed_result

NAME = "withdraw_hosted_consent"
CONSENT = "consent_hosted_model"

TEXT = {
    "title": "Withdraw a hosted model consent",
    "provider": "Provider",
    "model": "Model",
    "given_by": "Given by",
    "given_on": "Given on",
    "asks_again": "Once you approve, the assistant asks again at the next consent check for {model} from "
                  "{provider} on this connection.",
    "marked": "These test or demo books skip the hosted model consent check.",
    "no_address": "This consent names no address, so it no longer counts. Withdrawing it takes it off this list.",
    "withdrawn_no_address": "Withdrawn. This consent named no address, so it no longer counted. What was already "
                            "sent can't be recalled.",
    "on_its_way": "Withdrawing consent does not cancel a request that has already passed the check.",
    "recall": "What was already sent can't be recalled.",
    "withdrawn": "Withdrawn. The assistant asks again at the next consent check for {model} from {provider} "
                 "on this connection. What was already sent can't be recalled.",
    "not_live": "No consent for {model} from {provider} is live in these books, so there is nothing to withdraw.",
    "none_live": "No hosted model consent is live in these books, so there is nothing to withdraw.",
    "forbidden": "Only a person who may approve a hosted model consent may withdraw one.",
    "upgrade": "Update these books before withdrawing a hosted model consent.",
    "card_ended": "The consent for this model was withdrawn, so this card can no longer be approved; nothing was "
                  "saved.",
}


class WithdrawHostedConsent(Input):
    provider: str = Field(min_length=1, max_length=60,
                          description="The provider of the live consent, as the chat program names it, such as "
                                      "anthropic.")
    model: str = Field(min_length=1, max_length=200,
                       description="The model of the live consent, as the chat program names it, such as "
                                   "claude-sonnet-5-5.")

    consent_id: str | None = Field(default=None, max_length=36,
                                   description="The consent selected from the live choices for this model.")

    def takes_no_date(self, ctx: Ctx) -> bool:
        return True


def _names(provider: str, model: str) -> tuple[str, str]:
    """The provider's and the model's display names, as the consent card shows them."""
    from .hosted_consent import MODELS, PROVIDERS

    return (PROVIDERS.get(provider) or {}).get("name", provider), MODELS.get(model, model)


def _stamp(value) -> str:
    """When a consent was given, in UTC to the minute."""
    aware = value if value.tzinfo else value.replace(tzinfo=timezone.utc)
    return aware.astimezone(timezone.utc).strftime("%Y-%m-%d %H:%M UTC")


def live_rows(conn, company_id: str, provider: str | None = None, model: str | None = None) -> list[dict]:
    """The live consent rows of a company, oldest first; with a provider and a model, only theirs."""
    c = m.hosted_books_consent
    query = select(c).where(c.c.company_id == company_id, c.c.status == "live")
    if provider is not None:
        query = query.where(c.c.provider == provider, c.c.model_id == model)
    return [dict(row) for row in conn.execute(query.order_by(c.c.consented_at, c.c.operation_key)).mappings()]


def live_consents(conn, company_id: str) -> list[dict]:
    """Return one labeled choice for each live grant, including its connection and grant ID."""
    return [_choice(conn, row) for row in live_rows(conn, company_id)]


def _choice(conn, row) -> dict:
    try:
        given_by = principals.by_id(conn, row["consented_by"])["name"]
    except Refusal:
        given_by = row["consented_by"]
    provider, model = _names(row["provider"], row["model_id"])
    connection = row["profile_name"]
    if row["endpoint_host"]:
        connection += f" at {row['endpoint_host']}"
    return {"label": f"{model} from {provider} ({connection})", "connection": connection,
            "provider_name": provider, "model_name": model, "given_by": given_by, "given_on": _stamp(row["consented_at"]),
            "fields": {"provider": row["provider"], "model": row["model_id"], "consent_id": row["approval_id"]}}


def may_withdraw(conn, principal_id: str, company_id: str) -> bool:
    """Whether a person holds every right that approving a consent needs, so a withdrawal they approve counts."""
    return principals.holds(conn, principal_id, company_id, *principals.rights_to_approve(CONSENT))


def _selected(ctx: Ctx, inp: WithdrawHostedConsent) -> dict:
    rows = live_rows(ctx.conn, ctx.company_id, inp.provider, inp.model)
    if inp.consent_id is not None:
        rows = [row for row in rows if row["approval_id"] == inp.consent_id]
    if len(rows) == 1:
        return rows[0]
    if rows:
        options = [_choice(ctx.conn, row) for row in rows]
        message = "This model has more than one live consent. Choose the connection to withdraw."
    else:
        options = live_consents(ctx.conn, ctx.company_id)
        if not options:
            raise Refusal(TEXT["none_live"], "consent_not_live")
        provider, model = _names(inp.provider, inp.model)
        message = ("That consent is no longer live. Choose a live consent to withdraw." if inp.consent_id
                   else TEXT["not_live"].format(provider=provider, model=model))
    raise Refusal(message, "consent_not_live" if not rows else "choose_consent",
                  choices=[{"label": opt["label"], "ref": opt["fields"]} for opt in options])


def bind_selection(ctx: Ctx, inp: WithdrawHostedConsent) -> WithdrawHostedConsent:
    """Keep the reviewed grant ID even when the person picked the only consent for a model."""
    row = _selected(ctx, inp)
    return inp.model_copy(update={"consent_id": row["approval_id"]})


def preview_withdrawal(ctx: Ctx, inp: WithdrawHostedConsent) -> Preview:
    row = _selected(ctx, inp)
    choice = _choice(ctx.conn, row)
    sh = Shown(ctx.currency)
    sh.title(TEXT["title"])
    sh.line(TEXT["provider"], choice["provider_name"])
    sh.line(TEXT["model"], choice["model_name"])
    sh.line("Connection", choice["connection"])
    sh.line(TEXT["given_by"], choice["given_by"])
    sh.line(TEXT["given_on"], choice["given_on"])
    from .door import _marked

    if _marked(ctx.conn):
        sh.book(TEXT["marked"])
    elif not row["endpoint_host"]:
        sh.book(TEXT["no_address"])
    else:
        sh.book(TEXT["asks_again"].format(provider=choice["provider_name"], model=choice["model_name"]))
    sh.book(TEXT["on_its_way"])
    sh.book(TEXT["recall"])
    return Preview(sh.card(), row["operation_key"])


def read_set_withdrawal(ctx: Ctx, inp: WithdrawHostedConsent):
    return [("approval", _selected(ctx, inp)["approval_id"])]


def commit_withdrawal(ctx: Ctx, inp: WithdrawHostedConsent, key: str) -> Result:
    """Check the approver and end the waiting cards before recording the outcome."""
    from . import approvals

    who = approvals.approver(ctx)
    if who is None or who["disabled"] or not may_withdraw(ctx.conn, who["id"], ctx.company_id):
        raise Refusal(TEXT["forbidden"], "forbidden")
    row = _selected(ctx, inp)
    approvals.end_waiting_consent_cards(ctx.conn, ctx.company_id, row, TEXT["card_ended"])
    from .door import _marked

    provider_name, model_name = _names(inp.provider, inp.model)
    words = ("Withdrawn. " + TEXT["marked"] if _marked(ctx.conn)
             else TEXT["withdrawn_no_address"] if not row["endpoint_host"]
             else TEXT["withdrawn"].format(provider=provider_name, model=model_name))
    return Result(words, {"provider": inp.provider, "model": inp.model})


def finish_withdrawal(conn, approval_id: str) -> None:
    """Apply the selected grant change with its matching outcome in the same transaction."""
    dialect.hosted_consent_withdraw(conn, approval_id)


def _committed(ctx: Ctx, key: str) -> Result | None:
    return committed_result(ctx, key, contract=NAME)


CONTRACT = WriteContract(
    NAME, "core", "write",
    "Withdraw a live hosted model consent of these books, picked by its provider, model and connection.",
    WithdrawHostedConsent, preview=preview_withdrawal, commit=commit_withdrawal,
    find_by_operation_key=_committed, read_set=read_set_withdrawal,
    plain="withdraw a hosted model consent", planned_name="withdrawing a hosted model consent",
    moves_money=False, policy_class="ask",
    no_date_reason={"en": "Withdrawing a hosted model consent posts nothing."})
