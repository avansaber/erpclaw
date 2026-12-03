"""Files on sales orders and delivery notes: routing by number prefix, the
unknown-number refusals, a bare number resolving as before, the cancelled
order refusal, and the full attach, list and remove flow."""
from __future__ import annotations

import pytest
from sqlalchemy import select

from erpclaw_core import door
from erpclaw_core import models as m
from erpclaw_core.common import Refusal, company_ctx

from erpclaw_sales import attachments as at
from erpclaw_sales.attachments import (AttachFiles, ListAttachments, RemoveAttachment, find_delivery,
                                        refuse_if_order_cancelled)

from file_samples import PDF

from ship_books import hold, make_delivery, make_order, owner, play, refuse, rows


def test_order_and_delivery_resolve_by_prefix(engine):
    who = owner(engine)
    number = make_order(engine, who)
    note = make_delivery(engine, who, number)
    read = door.act(engine, "list_attachments", {"document": number}, who)
    assert read["kind"] == "read", read
    assert read["text"] == f"Sales order {number} has no files."
    assert read["data"] == {"number": number, "kind": "sales order", "count": 0, "files": []}
    read = door.act(engine, "list_attachments", {"document": note}, who)
    assert read["kind"] == "read", read
    assert read["text"] == f"Delivery note {note} has no files."
    assert read["data"] == {"number": note, "kind": "delivery note", "count": 0, "files": []}


def test_unknown_order_and_delivery_refuse_with_the_number(engine):
    who = owner(engine)
    refused = refuse(engine, who, "list_attachments", {"document": "SO-2026-00999"})
    assert refused["code"] == "order_unknown", refused
    refused = refuse(engine, who, "list_attachments", {"document": "DN-2026-00999"})
    assert refused["code"] == "delivery_unknown", refused
    assert "DN-2026-00999" in refused["text"], refused


def test_bare_number_resolves_as_before_orders_and_deliveries(engine):
    who = owner(engine)
    before = door.act(engine, "list_attachments", {"document": "1"}, who)
    number = make_order(engine, who)
    make_delivery(engine, who, number)
    after = door.act(engine, "list_attachments", {"document": "1"}, who)
    assert after == before


def test_find_delivery_by_tail_and_unknown(engine):
    who = owner(engine)
    number = make_order(engine, who)
    note = make_delivery(engine, who, number)
    with engine.connect() as conn:
        ctx = company_ctx(conn)
        assert find_delivery(ctx, note)["number"] == note
        assert find_delivery(ctx, note.lower())["number"] == note
        assert find_delivery(ctx, str(int(note.rsplit("-", 1)[-1])))["number"] == note
        with pytest.raises(Refusal) as caught:
            find_delivery(ctx, "DN-2026-00999")
    assert caught.value.code == "delivery_unknown"
    assert "DN-2026-00999" in caught.value.message


def test_cancelled_order_refuses_a_new_file_in_todays_words():
    with pytest.raises(Refusal) as caught:
        refuse_if_order_cancelled("SO-2026-00001", "cancelled")
    assert caught.value.code == "document_cancelled"
    assert caught.value.message == ("Sales order SO-2026-00001 is cancelled, so no file can be "
                                    "attached to it; nothing was changed.")
    for status in ("submitted", "partly_delivered", "delivered", "completed"):
        assert refuse_if_order_cancelled("SO-2026-00001", status) is None


def test_check_attachable_passes_a_live_order_and_delivery(engine):
    who = owner(engine)
    number = make_order(engine, who)
    note = make_delivery(engine, who, number)
    with engine.connect() as conn:
        ctx = company_ctx(conn)
        assert at.check_attachable(ctx, at.resolve_document(ctx, number)) is None
        assert at.check_attachable(ctx, at.resolve_document(ctx, note)) is None


def test_attach_preview_names_the_order_and_the_delivery(engine):
    who = owner(engine)
    number = make_order(engine, who)
    note = make_delivery(engine, who, number)
    hold(engine, "contract.pdf", PDF)
    card = door.act(engine, "attach_files", {"document": number}, who)
    assert card["kind"] == "card", card
    assert ("Document", f"Sales order {number}") in rows(card)
    assert card["title"] == f"Attach 1 file to sales order {number}"
    card = door.act(engine, "attach_files", {"document": note}, who)
    assert card["kind"] == "card", card
    assert ("Document", f"Delivery note {note}") in rows(card)


def _attach_key(eng, voucher_type, voucher_id):
    with eng.connect() as conn:
        return conn.execute(select(m.attachment.c.operation_key).where(
            m.attachment.c.voucher_type == voucher_type,
            m.attachment.c.voucher_id == voucher_id,
            m.attachment.c.removed_at.is_(None))).scalar_one()


def _remove_key(eng, voucher_type, voucher_id, name):
    with eng.connect() as conn:
        return conn.execute(select(m.attachment.c.removed_operation_key).where(
            m.attachment.c.voucher_type == voucher_type,
            m.attachment.c.voucher_id == voucher_id, m.attachment.c.name == name)).scalar_one()


def _voucher_id(eng, number):
    with eng.connect() as conn:
        ctx = company_ctx(conn)
        return at.resolve_document(ctx, number).id


def test_attach_list_and_remove_on_an_order(engine):
    who = owner(engine)
    number = make_order(engine, who)
    hold(engine, "contract.pdf", PDF)
    card, posted = play(engine, who, "attach_files", {"document": number})
    assert ("Document", f"Sales order {number}") in rows(card)
    assert posted["data"] == {"number": number, "files": ["contract.pdf"]}
    read = door.act(engine, "list_attachments", {"document": number}, who)
    assert read["data"]["count"] == 1
    assert read["data"]["files"][0]["name"] == "contract.pdf"
    assert read["data"]["kind"] == "sales order"
    with engine.connect() as conn:
        again = at.attach_by_key(company_ctx(conn), _attach_key(
            engine, "sales_order", _voucher_id(engine, number)))
    assert again is not None and again.data == {"number": number, "files": ["contract.pdf"]}
    _, removed = play(engine, who, "remove_attachment", {"document": number, "file": "contract.pdf"})
    assert removed["data"] == {"number": number, "file": "contract.pdf"}
    read = door.act(engine, "list_attachments", {"document": number}, who)
    assert read["data"]["count"] == 0
    with engine.connect() as conn:
        gone = at.remove_by_key(company_ctx(conn), _remove_key(
            engine, "sales_order", _voucher_id(engine, number), "contract.pdf"))
    assert gone is not None and gone.data == {"number": number, "file": "contract.pdf"}


def test_attach_list_and_remove_on_a_delivery(engine):
    who = owner(engine)
    note = make_delivery(engine, who, make_order(engine, who))
    hold(engine, "proof.pdf", PDF)
    _, posted = play(engine, who, "attach_files", {"document": note})
    assert posted["data"] == {"number": note, "files": ["proof.pdf"]}
    read = door.act(engine, "list_attachments", {"document": note}, who)
    assert read["data"]["count"] == 1 and read["data"]["kind"] == "delivery note"
    with engine.connect() as conn:
        again = at.attach_by_key(company_ctx(conn), _attach_key(
            engine, "sales_delivery", _voucher_id(engine, note)))
    assert again is not None and again.data == {"number": note, "files": ["proof.pdf"]}
    play(engine, who, "remove_attachment", {"document": note, "file": "proof.pdf"})
    read = door.act(engine, "list_attachments", {"document": note}, who)
    assert read["data"]["count"] == 0


def test_document_field_names_orders_and_deliveries():
    for model in (AttachFiles, ListAttachments, RemoveAttachment):
        text = model.model_fields["document"].description
        assert "sales order" in text and "delivery note" in text, text


def test_declared_attachment_types_and_kind_words():
    assert at.DECLARES == {"attachment_types": ["sales_order", "sales_delivery"]}
    assert at.KINDS["sales_order"] == "sales order"
    assert at.KINDS["sales_delivery"] == "delivery note"
