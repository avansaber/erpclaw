"""Mail a purchase order to the supplier on file.

The first mail queues one message with the order's PDF, stamps the order
and moves it to sent; the mailed order's document carries the copy mark.
Mailing again queues a second message and moves nothing. A supplier with
no email address refuses, and nothing queues.
"""
from __future__ import annotations

import json
import os
from email import policy
from email.parser import BytesParser
from pathlib import Path

from sqlalchemy import select

from erpclaw_core import door, outbox
from erpclaw_core import models as m
from conftest import PG_URL

TODAY = "2026-11-15"


def _play(eng, owner, action, fields):
    card = door.act(eng, action, dict(fields), owner)
    assert card["kind"] == "card", card
    posted = door.approve(eng, card["card_id"], card["digest"], owner)
    assert posted["kind"] == "posted", posted
    return card, posted


def _owner(eng):
    return door.person(eng)


def _stock(eng, *names) -> None:
    """The named goods as stocked items, as the goods seeds keep them."""
    from erpclaw_core.common import company_ctx
    from erpclaw_core.masters import find_item, mark_stock_item

    with eng.begin() as conn:
        ctx = company_ctx(conn)
        for name in names:
            item = find_item(ctx, name)
            if item["kind"] != "stock":
                mark_stock_item(ctx, item["id"])


def _order(eng, owner, **over):
    fields = {"supplier": "City Power", "delivery_date": "2026-11-20",
              "lines": [{"item": "Copper Wire", "quantity": "4"}]}
    fields.update(over)
    _, posted = _play(eng, owner, "create_purchase_order", fields)
    return posted["data"]["number"]


def _body_amounts(card) -> list:
    return [value for row in card["rows"] if row["label"] == "Email body"
            for value in row["amounts"]]


def _row(card, label: str) -> list:
    return [row["value"] for row in card["rows"] if row["label"] == label]


def _mail_rows(eng):
    with eng.connect() as conn:
        return [dict(r) for r in conn.execute(select(m.outbox).order_by(
            m.outbox.c.created_at)).mappings()]


def _parts(eng, number):
    with eng.connect() as conn:
        ids = conn.execute(select(m.outbox.c.id).where(
            m.outbox.c.subject.like(f"%{number}%")).order_by(m.outbox.c.created_at)).scalars().all()
        found = conn.execute(select(m.outbox_attachment).where(
            m.outbox_attachment.c.outbox_id.in_(ids))).mappings().all() if ids else []
    return [dict(p) for p in found]


def _file_rows(eng, voucher_id):
    with eng.connect() as conn:
        return [dict(r) for r in conn.execute(select(m.file_object).where(
            m.file_object.c.voucher_type == "purchase_order",
            m.file_object.c.voucher_id == voucher_id)).mappings().all()]


def _order_id(eng, number):
    from erpclaw_core.db import metadata

    with eng.connect() as conn:
        company = conn.execute(select(m.company.c.id)).scalar_one()
        table = metadata.tables["purchase_order"]
        return conn.execute(select(table.c.id).where(
            table.c.company_id == company, table.c.number == number)).scalar_one()


def _state(eng, number):
    """The order's status and sent date, straight from its row, so these
    tests do not depend on the order's own read."""
    from erpclaw_core.db import metadata

    with eng.connect() as conn:
        company = conn.execute(select(m.company.c.id)).scalar_one()
        table = metadata.tables["purchase_order"]
        row = dict(conn.execute(select(table).where(
            table.c.company_id == company, table.c.number == number)).mappings().one())
    return {"status": row["status"],
            "sent_at": row["sent_at"].isoformat() if row["sent_at"] is not None else None}


def _cancel(eng, number, today=TODAY):
    """Cancel the order straight on its row, so these tests do not depend
    on the cancel card."""
    from datetime import date

    from erpclaw_core.db import metadata

    with eng.begin() as conn:
        company = conn.execute(select(m.company.c.id)).scalar_one()
        table = metadata.tables["purchase_order"]
        conn.execute(table.update().where(
            table.c.company_id == company, table.c.number == number).values(
                status="cancelled", cancelled_at=date.fromisoformat(today)))


def test_first_mail_queues_one_message_and_moves_the_order_to_sent(engine, monkeypatch):
    monkeypatch.setenv("ERPCLAW_TODAY", TODAY)
    owner = _owner(engine)
    _stock(engine, "Copper Wire")
    _play(engine, owner, "add_supplier",
          {"name": "City Power", "email": "billing@citypower.example"})
    number = _order(engine, owner)
    assert number == "PO-2026-00001"
    card, posted = _play(engine, owner, "email_purchase_order", {"order": number})
    assert card["title"] == "Email a purchase order"
    assert _row(card, "To") == ["billing@citypower.example"]
    assert _body_amounts(card) == ["28.00", "112.00", "112.00"]
    pdf_rows = _row(card, "PDF")
    assert len(pdf_rows) == 1
    assert pdf_rows[0].startswith(f"Purchase-Order-{number}.pdf (") and ", PDF, sha " in pdf_rows[0]
    assert _row(card, "Note") == ["This first send moves the order to sent."]
    assert [b["text"] for b in card["books"]] == ["Nothing is posted."]
    assert posted["data"] == {"number": number, "to": "billing@citypower.example"}
    assert posted["ledger"] == []
    rows = _mail_rows(engine)
    assert len(rows) == 1
    assert rows[0]["recipient"] == "billing@citypower.example"
    assert rows[0]["subject"] == f"Purchase order {number} from Stark Manufacturing"
    assert "4 x Copper Wire @ 28.00 = 112.00" in rows[0]["body"]
    assert "Total: 112.00 USD" in rows[0]["body"]
    assert "Delivery by: 20 Nov 2026" in rows[0]["body"]
    stored = _file_rows(engine, _order_id(engine, number))
    assert len(stored) == 1
    assert stored[0]["media_type"] == "application/pdf"
    inputs = json.loads(stored[0]["render_inputs"])
    assert inputs["template"] == "purchase-order-pdf/1" and inputs["fpdf2"] == "2.9.0"
    assert len(inputs["font"]) == 64 and inputs["document"]
    assert "Copy" not in inputs["document"]
    parts = _parts(engine, number)
    assert len(parts) == 1
    assert parts[0]["name"] == f"Purchase-Order-{number}.pdf"
    assert parts[0]["sha256"] == stored[0]["sha256"]
    assert parts[0]["file_id"] == stored[0]["id"]
    assert _state(engine, number) == {"status": "sent", "sent_at": TODAY}
    document = door.act(engine, "get_purchase_order_document", {"order": number}, owner)
    assert document["data"]["copy"] is True, document
    monkeypatch.setenv("ERPCLAW_DATABASE_URL", PG_URL)
    assert outbox.deliver_pending(engine)[0]["status"] == "accepted"
    raw = Path(os.environ["ERPCLAW_MAIL_DIR"], f"{rows[0]['id']}.eml").read_bytes()
    mail = BytesParser(policy=policy.default).parsebytes(raw)
    assert mail.is_multipart()
    assert [p.get_filename() for p in mail.iter_attachments()] == [f"Purchase-Order-{number}.pdf"]


def test_second_mail_queues_again_and_moves_nothing(engine, monkeypatch):
    monkeypatch.setenv("ERPCLAW_TODAY", TODAY)
    owner = _owner(engine)
    _stock(engine, "Copper Wire")
    _play(engine, owner, "add_supplier",
          {"name": "City Power", "email": "billing@citypower.example"})
    number = _order(engine, owner)
    _play(engine, owner, "email_purchase_order", {"order": number})
    card, posted = _play(engine, owner, "email_purchase_order", {"order": number})
    assert _row(card, "Note") == []
    assert _body_amounts(card) == ["28.00", "112.00", "112.00"]
    assert posted["data"] == {"number": number, "to": "billing@citypower.example"}
    assert len(_mail_rows(engine)) == 2
    assert _state(engine, number) == {"status": "sent", "sent_at": TODAY}


def test_order_never_mailed_carries_no_mark(engine, monkeypatch):
    monkeypatch.setenv("ERPCLAW_TODAY", TODAY)
    owner = _owner(engine)
    _stock(engine, "Copper Wire", "Circuit Board")
    _play(engine, owner, "add_supplier",
          {"name": "City Power", "email": "billing@citypower.example"})
    _play(engine, owner, "add_supplier", {"name": "Elm Bearing Foundry"})
    mailed = _order(engine, owner)
    _play(engine, owner, "email_purchase_order", {"order": mailed})
    quiet = _order(engine, owner, supplier="Elm Bearing Foundry",
                   lines=[{"item": "Circuit Board", "quantity": "2", "rate": "30.00"}])
    assert door.act(engine, "get_purchase_order_document", {"order": mailed},
                    owner)["data"]["copy"] is True
    document = door.act(engine, "get_purchase_order_document", {"order": quiet}, owner)
    assert document["data"]["copy"] is False, document
    assert document["data"]["status"] == "submitted", document


def test_supplier_without_email_refuses_and_queues_nothing(engine, monkeypatch):
    monkeypatch.setenv("ERPCLAW_TODAY", TODAY)
    owner = _owner(engine)
    _stock(engine, "Circuit Board")
    _play(engine, owner, "add_supplier", {"name": "Elm Bearing Foundry"})
    number = _order(engine, owner, supplier="Elm Bearing Foundry",
                    lines=[{"item": "Circuit Board", "quantity": "2", "rate": "30.00"}])
    refused = door.act(engine, "email_purchase_order", {"order": number}, owner)
    assert refused["kind"] == "refusal", refused
    assert refused["code"] == "email_missing", refused
    assert "Elm Bearing Foundry" in refused["text"], refused
    assert refused["next_action"] == "change_supplier", refused
    assert _mail_rows(engine) == []
    assert _state(engine, number) == {"status": "submitted", "sent_at": None}


def test_first_two_steps_on_20_oct(engine, monkeypatch):
    monkeypatch.setenv("ERPCLAW_TODAY", "2026-10-20")
    owner = _owner(engine)
    _stock(engine, "Copper Wire")
    _play(engine, owner, "add_supplier",
          {"name": "City Power", "email": "billing@citypower.example"})
    number = _order(engine, owner, delivery_date="2026-11-25",
                    lines=[{"item": "Copper Wire", "quantity": "4", "rate": "18.00"}])
    card, posted = _play(engine, owner, "email_purchase_order", {"order": number})
    assert _body_amounts(card) == ["18.00", "72.00", "72.00"]
    assert posted["data"] == {"number": number, "to": "billing@citypower.example"}
    assert _state(engine, number) == {"status": "sent", "sent_at": "2026-10-20"}


def test_cancelled_order_refuses(engine, monkeypatch):
    monkeypatch.setenv("ERPCLAW_TODAY", TODAY)
    owner = _owner(engine)
    _stock(engine, "Copper Wire")
    _play(engine, owner, "add_supplier",
          {"name": "City Power", "email": "billing@citypower.example"})
    number = _order(engine, owner)
    _cancel(engine, number)
    refused = door.act(engine, "email_purchase_order", {"order": number}, owner)
    assert refused["kind"] == "refusal", refused
    assert refused["code"] == "order_cancelled", refused
    assert _mail_rows(engine) == []


def test_mail_not_set_up_refuses(engine, monkeypatch):
    from erpclaw_core.plugins import disable_plugin

    monkeypatch.setenv("ERPCLAW_TODAY", TODAY)
    owner = _owner(engine)
    _stock(engine, "Copper Wire")
    _play(engine, owner, "add_supplier",
          {"name": "City Power", "email": "billing@citypower.example"})
    number = _order(engine, owner)
    with engine.begin() as conn:
        disable_plugin(conn, "email_folder")
    refused = door.act(engine, "email_purchase_order", {"order": number}, owner)
    assert refused["kind"] == "refusal", refused
    assert refused["code"] == "email_not_set_up", refused
    assert refused["next_action"] == "switch_on_plugin", refused
    assert _mail_rows(engine) == []


def test_mail_without_the_pdf_sends_no_part(engine, monkeypatch):
    monkeypatch.setenv("ERPCLAW_TODAY", TODAY)
    owner = _owner(engine)
    _stock(engine, "Copper Wire")
    _play(engine, owner, "add_supplier",
          {"name": "City Power", "email": "billing@citypower.example"})
    number = _order(engine, owner)
    card, posted = _play(engine, owner, "email_purchase_order",
                         {"order": number, "attach_pdf": False})
    assert [row["label"] for row in card["rows"] if row["label"] == "PDF"] == []
    assert posted["data"] == {"number": number, "to": "billing@citypower.example"}
    assert _parts(engine, number) == []
    assert _file_rows(engine, _order_id(engine, number)) == []
    assert _state(engine, number)["status"] == "sent"
