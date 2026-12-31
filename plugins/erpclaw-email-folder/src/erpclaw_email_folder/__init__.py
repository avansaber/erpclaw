"""Folder email connector: fills the core `deliver_message` slot by
writing a standards-shaped .eml file to var/mail/ instead of sending it.
A real SMTP connector fills the same slot with the same signature."""
from __future__ import annotations

import os
from email.message import EmailMessage
from pathlib import Path

from erpclaw_core.db import data_root
from erpclaw_core.manifest import PUBLISHER, Capabilities, Manifest, SlotDecl, Source
from erpclaw_core.plugins import Plugin


def mail_dir() -> Path:
    return Path(os.environ.get("ERPCLAW_MAIL_DIR") or data_root() / "mail")


def deliver_message(row: dict, attachments: tuple | None = None) -> str:
    """Write the message as one .eml file, its approved parts as MIME parts; without parts, the text alone, as
    before. `attachments` names the parts outright; left out or empty, only the text is written."""
    parts = () if attachments is None else tuple(attachments)
    msg = EmailMessage()
    msg["To"] = row["recipient"]
    msg["From"] = "books@stark.example"
    msg["Subject"] = row["subject"]
    msg.set_content(row["body"])
    for part in parts:
        maintype, _, subtype = part.media_type.partition("/")
        msg.add_attachment(part.data, maintype=maintype, subtype=subtype, filename=part.name)
    d = mail_dir()
    d.mkdir(parents=True, exist_ok=True)
    path = d / f"{row['id']}.eml"
    path.write_bytes(bytes(msg))
    return str(path)


MANIFEST = Manifest(
    name="email_folder", version="0.0.1", publisher=PUBLISHER, distribution="erpclaw-email-folder",
    licence="GPL-3.0-only", source=Source(repository="workspace", commit="workspace"), engine=">=0.0.1",
    after_core_revision="0001", depends={}, conflicts=[], owned_tables=[], contracts={}, calls=[],
    slots={"deliver_message": SlotDecl(cardinality="one", selection="the only message connector in the books")},
    voucher_types=[], capabilities=Capabilities(network=[], files=["mail"]), metrics=[],
    plugin_contract="plugin/6",
)

PLUGIN = Plugin(manifest=MANIFEST, kind="connector", slots={"deliver_message": deliver_message})
PLUGIN.title, PLUGIN.adds, PLUGIN.sends = "Email to a folder", "Writing each email as a file on this computer: invoices, quotes, payment reminders, repeating invoices and purchase orders. Nothing is sent.", ""
