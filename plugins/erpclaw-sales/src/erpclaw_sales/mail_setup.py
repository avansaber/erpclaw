"""When mail is not set up, the refusal names the step that sets it up.

Mail goes out through the SMTP app `email` (its send slot plus a saved
sender) or through the folder app `email_folder` (its deliver slot). The
state is core's read, `outbox.mail_state`: the send slot, the sender and the
folder slot. When neither path is ready, the refusal `email_not_set_up` names
the action that makes one ready:

- `email` is on but no sender is saved: `update_email_sender`, which the
  tool list offers to the owner only, so the text says so;
- no mail app is on: `switch_on_plugin` with the mail app that these books
  record and keep off (`email` when both are, as the owner installed it);
- no mail app is recorded in these books: no next action, since installing
  an app is not a chat action, and the text says so.
"""
from __future__ import annotations

from sqlalchemy import select

from erpclaw_core import models as m
from erpclaw_core import outbox
from erpclaw_core.common import Ctx, Refusal

NOT_SET_UP = "Email isn't set up."
NO_SENDER = ("Email isn't set up: the email sender is not saved. "
             "Only the owner can set up the email sender.")
NO_MAIL_APP = "Email isn't set up: no mail app is installed in these books."
REMINDER_NOT_SENT = "The reminder is not sent and nothing is recorded: these books have no email sender."
# The order to name an off mail app in: the SMTP app first, since only the owner installs it.
MAIL_APPS = ("email", "email_folder")


def mail_ready(state) -> bool:
    """Whether the mail state sends: the SMTP path with a sender, or the folder path."""
    smtp_ok, sender, folder_ok = state
    return bool((smtp_ok and sender is not None) or folder_ok)


def _recorded_off(ctx: Ctx) -> set[str]:
    rows = ctx.conn.execute(select(m.plugin_install.c.name, m.plugin_install.c.status).where(
        m.plugin_install.c.name.in_(MAIL_APPS)))
    return {name for name, status in rows if status == "disabled"}


def not_set_up(ctx: Ctx, state) -> Refusal:
    """The refusal for a mail state that does not send, naming the action that fixes it."""
    smtp_ok, sender, _ = state
    if smtp_ok and sender is None:
        return Refusal(NO_SENDER, "email_not_set_up", next_action="update_email_sender")
    off = _recorded_off(ctx)
    for name in MAIL_APPS:
        if name in off:
            return Refusal(NOT_SET_UP, "email_not_set_up", next_action="switch_on_plugin",
                           next_fields={"plugin": name})
    return Refusal(NO_MAIL_APP, "email_not_set_up")


def check_reminder_sendable(ctx: Ctx, state) -> None:
    """A reminder is recorded as sent, so one these books would store as not sent is refused: before a card offers
    it, and again at the commit. The next step switches the folder app off, since one mail app is on at a time."""
    smtp_ok, sender, _ = state
    if not outbox.never_sent(ctx.conn, sender if smtp_ok else None):
        return
    if smtp_ok:
        raise not_set_up(ctx, state)
    if "email" in _recorded_off(ctx):
        raise Refusal(f"{REMINDER_NOT_SENT} {outbox.SWITCH_TO_EMAIL}, then ask again.", "email_not_set_up",
                      next_action="switch_off_plugin", next_fields={"plugin": "email_folder"})
    raise Refusal(f"{REMINDER_NOT_SENT} {outbox.NO_EMAIL_APP}.", "email_not_set_up")


def check_mail(ctx: Ctx, state) -> None:
    """Refuse `email_not_set_up` unless the mail state sends."""
    if not mail_ready(state):
        raise not_set_up(ctx, state)
