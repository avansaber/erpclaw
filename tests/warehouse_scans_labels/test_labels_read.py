"""Labels: a goods receipt's labels from the item's barcode (the worked example: 20 widgets received under EAN-13
5901234123457 give one row of 20 labels, in no bin), the copies, an item alone, an item with no code, and the
refusals. The rows render through the label definition on the documents hub, as text and as a PDF. The packed box
of the same example gets its own barcode, and a code an item holds is refused for it."""
from __future__ import annotations

from scan_label_books import (amounts, coded, confirm, fresh, labels, order, pack, pick, read, received, refused,
                              slip, with_gizmo)

from erpclaw_core.common import company_ctx
from erpclaw_core.documents import branding, render_pdf
from erpclaw_core.plugins import REGISTRY
from erpclaw_warehouse import labels as lb

EAN = "5901234123457"


def _labelled(engine):
    b = with_gizmo(fresh(engine))
    coded(b, EAN, "Widget", type="EAN-13")
    return b, received(b, "Widget", "20")


def test_a_receipt_gives_one_label_for_each_piece(engine):
    b, number = _labelled(engine)
    assert number == "GR-2026-00001"
    out = read(b, "get_labels", receipt=number)
    assert out.data == {"count": 1, "copies": 1, "receipt": number}
    assert amounts(out) == [("label", f"Widget | {EAN} | ", "20")]
    assert "Labels for goods receipt GR-2026-00001." in out.text
    assert f"Item Widget; Barcode {EAN}; Bin ; Labels 20." in out.text
    assert labels(b, receipt=number.lower(), copies=2) == [("label", f"Widget | {EAN} | ", "40")]
    assert labels(b, receipt=number, item="Widget") == [("label", f"Widget | {EAN} | ", "20")]


def test_an_item_alone_and_an_item_with_no_code(engine):
    b, _ = _labelled(engine)
    assert labels(b, item="Widget") == [("label", f"Widget | {EAN} | ", "1")]
    assert labels(b, item="Gizmo", copies=3) == [("label", "Gizmo |  | ", "3")]


def test_what_labels_refuse(engine):
    b, number = _labelled(engine)
    contract = REGISTRY.contracts["get_labels"]
    with b.engine.connect() as conn:
        ctx = company_ctx(conn, company_id=b.company)
        for fields, code in (({}, "labels_need_receipt_or_item"),
                             ({"receipt": "GR-2026-00009"}, "receipt_unknown"),
                             ({"receipt": number, "item": "Gizmo"}, "labels_item_not_on_receipt")):
            try:
                contract.run(ctx, contract.input_model.model_validate(fields))
            except Exception as exc:  # noqa: BLE001  (each refusal is checked by its code)
                assert getattr(exc, "code", None) == code, (fields, exc)
            else:
                raise AssertionError(f"{fields} was not refused")


def test_the_label_definition_renders_on_the_hub(engine):
    b, number = _labelled(engine)
    with b.engine.connect() as conn:
        ctx = company_ctx(conn, company_id=b.company)
        rows, receipt = lb.label_rows(ctx, lb.GetLabels(receipt=number))
        model = lb.label_document(ctx, rows, receipt)
        pdf, _ = render_pdf(model, branding(ctx))
    assert (model.kind, model.number, model.file_word) == ("labels", number, "Labels")
    assert model.table.rows == [{"item": "Widget", "barcode": EAN, "bin": "", "quantity": "20"}]
    assert [c.key for c in model.table.columns] == ["item", "barcode", "bin", "quantity"]
    assert model.money is None and model.lines is None
    assert pdf.startswith(b"%PDF")


def test_the_packed_box_gets_its_own_barcode(engine):
    b, _ = _labelled(engine)
    number = pick(b, order(b, "Acme Corporation", ("Widget", "10")))[1].data["number"]
    confirm(b, number)
    fields = {"pick": number, "lines": [{"item": "Widget", "quantity": "10"}]}
    assert refused(b, "pack_pick", {**fields, "barcode": EAN}).code == "barcode_exists"
    _, done = pack(b, number, ("Widget", "10"), barcode="BOX-1")
    assert done.data == {"number": "PKG-2026-00001"}
    shown = slip(b, number)
    assert shown.data == {"pick": number, "count": 1}
    assert amounts(shown) == [("packed", "PKG-2026-00001 | Widget", "10")]
    assert "barcode BOX-1" in shown.text
