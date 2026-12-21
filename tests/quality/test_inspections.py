"""Inspection, verdict and certificate flows through the same door as their source cards."""
from __future__ import annotations

import ast
import hashlib
import json
import socket
from decimal import Decimal
from pathlib import Path
from unittest.mock import Mock

import pytest
from alembic import command
from sqlalchemy import func, inspect, select

from erpclaw_core import administration, approvals, door, files, models, outside, uploads
from erpclaw_core.catalogue import catalogue
from erpclaw_core.common import Refusal, company_ctx
from erpclaw_core.db import make_engine, metadata
from erpclaw_core.migrate import applied_revisions, config, upgrade_plugin
from erpclaw_core.plugins import REGISTRY, disable_plugin, is_enabled
from erpclaw_stock import service as stock
from erpclaw_stock.reservations import free_quantity
from tests.quality.scenarios import NO_MONEY_SCENARIOS

MAIN = "Main Warehouse"
EAST = "East Warehouse"
ELM = "Elm Bearing Foundry"
WIDGET = "Widget"
BRACKET = "Bracket"
TODAY = "2026-10-26"
CHECK = {"check": "Surface", "specification": "Smooth", "result": "fail"}
LOT = {"lot": "W-1", "warehouse": MAIN}
WARNING = ("A quarantine bin is a place, not a hold. A pick list never takes goods from it, "
           "but the free figure still counts them as free stock.")


class QualityBooks:
    """The demo company and its owner, with helpers for receiving and inspecting goods by card."""

    def __init__(self, engine, *, enable=True):
        self.engine = engine
        self.owner = door.person(engine)
        if enable:
            self.enable("quality")

    def enable(self, app):
        with self.engine.connect() as conn:
            enabled = is_enabled(conn, app)
        if not enabled:
            self.play("switch_on_plugin", plugin=app)

    def act(self, action, **fields):
        return door.act(self.engine, action, fields, self.owner)

    def card(self, action, **fields):
        out = self.act(action, **fields)
        assert out["kind"] == "card", out
        return out

    def approve(self, card):
        return door.approve(self.engine, card["card_id"], card["digest"], self.owner)

    def play(self, action, **fields):
        out = self.approve(self.card(action, **fields))
        assert out["kind"] == "posted", out
        return out["data"]

    def read(self, action, **fields):
        out = self.act(action, **fields)
        assert out["kind"] == "read", out
        return out["data"]

    def refuse(self, action, code, **fields):
        out = self.act(action, **fields)
        assert (out["kind"], out["code"]) == ("refusal", code), out
        return out

    def seed_stock(self):
        self.enable("warehouse")
        with self.engine.begin() as conn:
            ctx = company_ctx(conn)
            self.main = stock.create_warehouse(ctx, MAIN, default=True)
            self.east = stock.create_warehouse(ctx, EAST)
        self.play("add_supplier", name=ELM)
        self.item(WIDGET, lot_tracked=True, serial_tracked=True)
        self.item(BRACKET)
        self.stock_receipt = self.receive(WIDGET, "1", lot="W-1", serial="S-1")
        return self

    def item(self, name, **tracking):
        self.play("add_item", name=name, kind="stock", price="2.00", valuation_method="fifo", warehouse=MAIN, **tracking)

    def receive(self, item, quantity, warehouse=MAIN, **line):
        return self.play("record_goods_received", supplier=ELM, settlement="still_owed", warehouse=warehouse,
                         lines=[{"item": item, "quantity": quantity, "rate": "2.00", **line}])["number"]

    def purchase(self, rejected="2"):
        order = self.play("create_purchase_order", supplier=ELM, delivery_date="2026-10-30",
                          lines=[{"item": BRACKET, "quantity": "12", "rate": "2.00"}])["number"]
        return self.play("receive_purchase_order", order=order, warehouse=MAIN,
                         lines=[{"item": BRACKET, "received": "12", "rejected": rejected, "reason": "dented"}])["number"]

    def inspection(self, item=WIDGET, **link):
        return self.play("record_inspection", item=item, lines=[CHECK], **(link or LOT))["number"]

    def item_id(self, name):
        with self.engine.connect() as conn:
            company = company_ctx(conn).company_id
            return conn.execute(select(models.item.c.id).where(
                models.item.c.company_id == company, models.item.c.name == name)).scalar_one()

    def counts(self):
        with self.engine.connect() as conn:
            return tuple(conn.execute(select(func.count()).select_from(metadata.tables[name])).scalar_one()
                         for name in ("ledger_entry", "stock_ledger_entry"))

    def free(self, item, warehouse):
        item_id = self.item_id(item)
        with self.engine.connect() as conn:
            return free_quantity(company_ctx(conn), item_id, warehouse)["warehouses"][0]["free"]

    def bound_tables(self, card):
        with self.engine.connect() as conn:
            raw = conn.execute(select(models.approval.c.read_set_json).where(
                models.approval.c.id == card["card_id"])).scalar_one()
        return {row[0] for row in json.loads(raw)}


@pytest.fixture
def books(engine):
    return QualityBooks(engine).seed_stock()


def test_template_save_and_list_and_record_from_newest(books):
    """1 and 2. Save and list ordered checks, record from the newest, and accept once."""
    checks = [{"check": "Colour", "specification": "matches the sample"},
              {"check": "Size", "specification": "10 mm"}]
    template = {"item": books.item_id(WIDGET), "name": "Widget checks"}
    save = books.card("save_inspection_template", **template, lines=checks)
    assert "item" in books.bound_tables(save)
    first = books.approve(save)
    assert first["kind"] == "posted"
    assert books.approve(save)["data"] == first["data"]
    assert books.read("list_inspection_templates", item=WIDGET)["templates"][0]["lines"] == checks
    with books.engine.begin() as conn, pytest.raises(RuntimeError, match="would lose quality inspection or template data"):
        command.downgrade(config(conn), "quality@base")
    for invalid, code in [([], "quality_no_checks"), ([{"check": "Size", "specification": " "}], "quality_bad_check")]:
        books.refuse("save_inspection_template", code, **template, lines=invalid)
    newest = [checks[1], checks[0]]
    books.play("save_inspection_template", **template, lines=newest)
    assert [t["lines"] for t in books.read("list_inspection_templates", item=WIDGET)["templates"]] == [newest, checks]

    record = books.card("record_inspection", item=WIDGET, template=template["name"], results=["pass", "fail"], **LOT)
    assert {"item", "quality_template", "quality_template_line", "stock_lot"} <= books.bound_tables(record)
    before = books.counts()
    out = books.approve(record)
    assert out["kind"] == "posted", out
    assert books.approve(record)["data"] == out["data"]
    number = out["data"]["number"]
    assert number.startswith("QI-")
    pending = books.read("get_inspection", inspection=number)
    assert pending["state"] == "awaiting verdict"
    assert pending["warehouse"] == MAIN
    assert pending["lines"] == [{**check, "result": result} for check, result in zip(newest, ("pass", "fail"))]

    verdict = books.card("record_verdict", inspection=number, verdict="accept", note="Within tolerance")
    assert {"quality_inspection", "quality_inspection_line", "stock_lot"} <= books.bound_tables(verdict)
    out = books.approve(verdict)
    assert out["kind"] == "posted"
    assert books.approve(verdict)["data"] == out["data"]
    final = books.read("get_inspection", inspection=number)
    assert (final["state"], final["verdict"], final["note"]) == ("verdict recorded", "accept", "Within tolerance")
    assert final["verdict_actor"] == books.owner["name"]
    books.refuse("record_verdict", "quality_already_verdicted", inspection=number, verdict="accept")
    assert books.counts() == before
    assert len(books.read("list_inspections")["inspections"]) == 1


def test_inspect_purchase_reject_and_offer_supplier_return(books):
    """3 and 4. Keep arrival figures in purchases and offer a separate return only while units remain."""
    receipt = books.purchase()
    link = {"purchase_receipt": receipt, "line": 1}
    record = books.card("record_inspection", item=BRACKET, lines=[CHECK], **link)
    assert {"purchase_receipt", "purchase_receipt_line", "purchase_order_line", "party", "item",
            "stock_warehouse"} <= books.bound_tables(record)
    before = books.counts()
    stock_before = books.free(BRACKET, books.main)
    number = books.approve(record)["data"]["number"]
    info = books.read("get_inspection", inspection=number)
    assert (info["received"], info["rejected"], info["accepted"], info["reason"]) == ("12", "2", "10", "dented")
    assert {"received", "rejected", "accepted"}.isdisjoint(metadata.tables["quality_inspection"].c.keys())
    books.refuse("record_verdict", "quality_reject_note_required", inspection=number, verdict="reject")
    reject = books.card("record_verdict", inspection=number, verdict="reject", note="Surface damage")
    assert "dented" in str(reject["rows"])
    out = books.approve(reject)
    assert out["kind"] == "posted" and out["ledger"] == []
    assert books.counts() == before and books.free(BRACKET, books.main) == stock_before == 10
    assert out["data"]["next_fields"] == {"receipt": receipt, "lines": [{"line": 1, "item": BRACKET}]}
    assert out["data"]["next_action"] == "return_to_supplier"

    pending = books.inspection(BRACKET, **link)
    earlier = books.card("record_verdict", inspection=pending, verdict="reject", note="Still damaged")
    assert "return_to_supplier" in str(earlier["rows"])
    returned = books.card("return_to_supplier", receipt=receipt, lines=[{"line": 1, "item": BRACKET, "quantity": "10"}])
    assert books.approve(returned)["kind"] == "posted"
    after = books.counts()
    assert after[1] == before[1] + 1 and books.free(BRACKET, books.main) == 0
    assert books.approve(returned)["kind"] == "posted" and books.counts() == after
    full_return = books.approve(earlier)
    assert full_return["kind"] == "card" and full_return["replaces"], full_return
    assert "purchase_return_line" in books.bound_tables(full_return)
    assert "return_to_supplier" not in str(full_return["rows"])
    assert books.approve(full_return)["data"]["next_action"] is None

    zero = books.purchase(rejected="12")
    empty = books.inspection(BRACKET, purchase_receipt=zero, line=1)
    assert books.read("get_inspection", inspection=empty)["rejected"] == "12"
    out = books.play("record_verdict", inspection=empty, verdict="reject", note="All dented")
    assert out["next_action"] is None


def test_reject_names_quarantine_move_with_free_words(books):
    """5. The verdict leaves stock intact, offers a separate move to quarantine, and a pick naming that
    bin for the moved lot is refused while the free figure still counts the lot."""
    books.play("add_bin", warehouse=MAIN, code="Q-01", kind="quarantine")
    number = books.inspection()
    before = books.counts()
    free_before = books.free(WIDGET, books.main)
    bins_before = books.act("get_bin_stock", item=WIDGET, warehouse=MAIN)["text"]
    card = books.card("record_verdict", inspection=number, verdict="reject", note="Scratch")
    assert card["warnings"].count(WARNING) == 1
    assert "W-1" in str(card["rows"]) and MAIN in str(card["rows"])
    books.play("change_warehouse", warehouse=MAIN, name="Main Store")
    fresh = books.approve(card)
    assert fresh["kind"] == "card" and fresh["replaces"] and fresh["warnings"].count(WARNING) == 1
    out = books.approve(fresh)
    assert out["data"]["next_action"] == "move_between_bins"
    assert out["data"]["next_fields"] == {"warehouse": "Main Store", "item": WIDGET}
    assert books.counts() == before
    assert books.act("get_bin_stock", item=WIDGET, warehouse="Main Store")["text"] == bins_before.replace(
        MAIN, "Main Store")
    assert books.read("get_inspection", inspection=number)["warehouse"] == MAIN
    books.play("move_between_bins", **out["data"]["next_fields"], to_bin="Q-01", quantity="1")
    assert books.free(WIDGET, books.main) == free_before == 1
    order = books.play("create_sales_order", customer="Hooli", delivery_date="2026-10-30",
                       items=[{"item": WIDGET, "quantity": "1"}])["number"]
    rejected = books.refuse("make_pick_list", "pick_quarantine_bin", order=order, warehouse="Main Store",
                            lines=[{"item": WIDGET, "quantity": "1", "lot": "W-1", "bin": "Q-01"}])
    assert ("Bin Q-01 is a quarantine bin; a pick list never takes from it. Move the goods out with "
            "move_between_bins first, or name another bin.") in rejected["text"]
    assert books.free(WIDGET, books.main) == free_before == 1

    receipt = books.receive(BRACKET, "1", "Main Store")
    untracked = books.inspection(BRACKET, stock_receipt=receipt, line=1)
    offer = books.card("record_verdict", inspection=untracked, verdict="reject", note="Bent")
    assert "move_between_bins" in str(offer["rows"])
    books.play("move_stock", source="Main Store", target=EAST, lines=[{"item": BRACKET, "quantity": "1"}])
    assert books.free(BRACKET, books.main) == 0
    replacement = books.approve(offer)
    assert replacement["kind"] == "card" and replacement["replaces"], replacement
    assert "stock_head" in books.bound_tables(replacement)
    assert WARNING not in replacement["warnings"]
    assert books.approve(replacement)["data"]["next_action"] is None


def test_unknown_and_mismatched_pins_are_refused(books):
    """6. Refuse unknown, ambiguous and mismatched pins before writing any inspection."""
    samples = [
        ("receipt_unknown", {"purchase_receipt": "PRN-2026-99999", "line": 1}),
        ("quality_pin_mismatch", {"stock_receipt": books.stock_receipt, "line": 1, "item": BRACKET}),
        ("quality_pin_mismatch", {"lot": "W-1", "warehouse": EAST}),
        ("quality_bad_link", {**LOT, "stock_receipt": books.stock_receipt, "line": 1}),
        ("quality_bad_link", {"serial": "S-1"}),
    ]
    for code, fields in samples:
        out = books.refuse("record_inspection", code, **({"item": WIDGET, "lines": [CHECK]} | fields))
        if code == "receipt_unknown":
            assert "There is no purchase receipt PRN-2026-99999." in out["text"]
    assert books.read("list_inspections")["inspections"] == []


def test_reversed_and_cancelled_receipts_show_their_state(books):
    """7. Inspection and verdict stand for reversed and cancelled receipts without a next card."""
    lot_check = books.inspection()
    original = books.read("get_inspection", inspection=lot_check)
    books.play("reverse_goods_received", delivery=books.stock_receipt)
    gone = books.read("get_inspection", inspection=lot_check)
    assert gone["pin_id"] == original["pin_id"] and gone["linked_state"] == "no longer on hand"
    assert books.play("record_verdict", inspection=lot_check, verdict="reject", note="Scratch")["next_action"] is None
    purchase = books.purchase()
    books.play("cancel_purchase_receipt", receipt=purchase)
    for item, link, state in (
        (WIDGET, {"stock_receipt": books.stock_receipt, "line": 1}, "reversed"),
        (BRACKET, {"purchase_receipt": purchase, "line": 1}, "cancelled"),
    ):
        number = books.inspection(item, **link)
        assert books.read("get_inspection", inspection=number)["linked_state"] == state
        card = books.card("record_verdict", inspection=number, verdict="reject", note="Surface damage")
        rows = {row["label"]: row["value"] for row in card["rows"]}
        assert rows["Linked state"] == state
        assert "Next card" not in rows
        if state == "cancelled":
            assert (rows["Rejected on arrival"], rows["Arrival reject reason"]) == ("2", "dented")
        assert books.approve(card)["data"]["next_action"] is None


@pytest.fixture
def no_quality_outbound(engine, monkeypatch):
    queue = select(models.outbox).order_by(models.outbox.c.id)
    with engine.connect() as conn:
        before = conn.execute(queue).all()
    network = Mock(side_effect=AssertionError("Unexpected outbound network activity"))
    monkeypatch.delenv("ERPCLAW_OUTSIDE_REPLAY_DIR", raising=False)
    monkeypatch.setattr(outside, "_send", network)
    for method in ("connect", "connect_ex", "send", "sendall", "sendto", "sendmsg"):
        monkeypatch.setattr(socket.socket, method, network, raising=False)
    monkeypatch.setattr(socket, "getaddrinfo", network)

    yield

    network.assert_not_called()
    with engine.connect() as conn:
        assert conn.execute(queue).all() == before


@pytest.mark.parametrize("action", NO_MONEY_SCENARIOS)
def test_quality_switch_consent_and_write_scenarios(engine, request, no_quality_outbound, action):
    books = QualityBooks(engine, enable=False)
    off = books.card("switch_off_plugin", plugin="quality")
    assert off["title"] == "Switch off the Quality app"
    assert books.approve(off)["kind"] == "posted"
    switch = approvals.propose(engine, REGISTRY.contracts["switch_on_plugin"], {"plugin": "quality"},
                               principal=books.owner, date_source={"not_applicable": True})
    assert switch.status == "card"
    assert switch.card["title"] == "Switch on the Quality app"
    rows = dict(switch.card["lines"])
    assert rows["Date source"] == "No date applies: switching on an app posts nothing."
    assert rows["Connects to"] == "Nothing outside this computer."
    assert rows["What is sent"] == "Nothing."
    assert rows["Adds"] == ("Quality inspections, non-conformances and corrective actions. "
                            "Records only: nothing posts and no stock moves.")
    assert door.approve(engine, switch.approval_id, switch.digest, books.owner)["kind"] == "posted"
    fields, _ = NO_MONEY_SCENARIOS[action](request, engine)
    books.play(action, **fields)


@pytest.mark.postgres_only("more than one person in one books file")
def test_certificate_attach_list_and_remove(no_quality_outbound, books):
    """8. Attach a PDF prepared by Pat and approved by Jo, then remove it."""
    before = books.counts()
    number = books.inspection()
    name = "certificate.pdf"
    pdf = b"%PDF-1.4\n%%EOF\n"
    with books.engine.begin() as conn:
        ctx = company_ctx(conn)
        administration.add_principal(conn, "Pat", ["view", "draft"], [ctx.company_id])
        administration.add_principal(conn, "Jo", ["view", "approve", "post"], [ctx.company_id])
        uploads.hold(ctx, "Pat", name, pdf)
    pat = door.person(books.engine, "Pat")
    jo = door.person(books.engine, "Jo")
    for action, fields in (("attach_certificate", {"files": [name]}), ("list_certificates", {}),
                           ("remove_certificate", {"file": name})):
        books.refuse(action, "quality_unknown_inspection", inspection="QI-2026-99999", **fields)
    attach = door.act(books.engine, "attach_certificate", {"inspection": number, "files": [name]}, pat)
    assert attach["kind"] == "card", attach
    assert {"quality_inspection", "upload"} <= books.bound_tables(attach)
    added = door.approve(books.engine, attach["card_id"], attach["digest"], jo)
    assert added["kind"] == "posted" and added["data"]["files"] == [name]
    assert door.approve(books.engine, attach["card_id"], attach["digest"], jo)["data"] == added["data"]
    with books.engine.connect() as conn:
        prepared_by, approved_by = conn.execute(select(models.approval.c.principal_id, models.approval.c.approved_by)
                                               .where(models.approval.c.id == attach["card_id"])).one()
    assert (prepared_by, approved_by) == (pat["id"], jo["id"])
    live = books.read("list_certificates", inspection=number)["certificates"]
    assert len(live) == 1 and live[0]["name"] == name
    assert live[0]["added_by"] == jo["name"]
    assert live[0]["created_at"]
    assert books.read("get_inspection", inspection=number)["certificates"] == live
    remove = books.card("remove_certificate", inspection=number, file=name)
    assert {"quality_inspection", "attachment"} <= books.bound_tables(remove)
    removed = books.approve(remove)
    assert removed["kind"] == "posted"
    assert books.approve(remove)["data"] == removed["data"]
    assert door.approve(books.engine, attach["card_id"], attach["digest"], jo)["data"] == added["data"]
    assert books.read("list_certificates", inspection=number)["certificates"] == []
    with books.engine.connect() as conn:
        file_id, removed_at = conn.execute(select(models.attachment.c.file_id, models.attachment.c.removed_at)
                                           .where(models.attachment.c.name == name)).one()
        assert removed_at is not None
        assert files.get(company_ctx(conn), file_id) == pdf
    assert books.counts() == before


@pytest.mark.postgres_only("more than one person in one books file")
@pytest.mark.parametrize("change", ["add", "remove", "replace", "digest", "rename"])
@pytest.mark.parametrize("timing", ["before approval", "after digest check"])
def test_certificate_approval_refuses_changed_uploads(
    no_quality_outbound, books, runtime_login, monkeypatch, change, timing,
):
    """8. Changed file IDs, hashes or names never attach on the old approval. A change before approval ends the
    card: a new card where files are still held, else the upload refusal."""
    number = books.inspection()
    name, renamed = "first.pdf", "renamed.pdf"
    original = b"%PDF-1.4\n%%EOF\n"
    changed = b"%PDF-1.4\n% Updated certificate\n%%EOF\n"
    with books.engine.begin() as conn:
        ctx = company_ctx(conn)
        administration.add_principal(conn, "Pat", ["view", "draft"], [ctx.company_id])
        administration.add_principal(conn, "Jo", ["view", "approve", "post"], [ctx.company_id])
        held = uploads.hold(ctx, "Pat", name, original)
    pat = door.person(books.engine, "Pat")
    jo = door.person(books.engine, "Jo")
    card = door.act(books.engine, "attach_certificate", {"inspection": number}, pat)
    assert card["kind"] == "card", card
    assert [row["value"] for row in card["rows"] if row["label"] == "File"] == [name]
    assert not any(len(row["value"]) == 64 for row in card["rows"])

    def change_held_files():
        with books.engine.begin() as conn:
            ctx = company_ctx(conn)
            if change in ("remove", "replace"):
                uploads.consume(ctx, held["id"])
            if change in ("add", "replace"):
                uploads.hold(ctx, "Pat", "another.pdf" if change == "add" else name, changed)
            if change == "digest":
                conn.execute(models.upload.update().where(models.upload.c.id == held["id"]).values(
                    sha256=hashlib.sha256(changed).hexdigest()))
            if change == "rename":
                conn.execute(models.upload.update().where(models.upload.c.id == held["id"]).values(name=renamed))

    if timing == "before approval":
        change_held_files()
    else:
        digest = approvals.digest

        def digest_then_upload(fields):
            calculated = digest(fields)
            if calculated == card["digest"]:
                change_held_files()
            return calculated

        monkeypatch.setattr(approvals, "digest", digest_then_upload)

    runtime = make_engine(runtime_login)
    try:
        out = door.approve(runtime, card["card_id"], card["digest"], jo)
    finally:
        runtime.dispose()
    if timing == "after digest check":
        assert (out["kind"], out["code"]) == ("refusal", "quality_certificate_files_changed"), out
        assert "The files changed since this card; ask again." in out["text"]
    elif change == "remove":
        assert (out["kind"], out["code"]) == ("refusal", "upload_unknown"), out
    else:
        assert out["kind"] == "card" and out["replaces"], out
    assert books.read("list_certificates", inspection=number)["certificates"] == []
    with books.engine.connect() as conn:
        still_held = uploads.held(company_ctx(conn), "Pat")
        expected = {"add": [name, "another.pdf"], "remove": [], "replace": [name], "digest": [name],
                    "rename": [renamed]}[change]
        assert [file["name"] for file in still_held] == expected


@pytest.mark.parametrize("change", [False, True], ids=["unchanged", "sixth removed"])
def test_certificate_card_binds_every_held_file(no_quality_outbound, books, change):
    """8. The card lists five files by name and no hash. An unlisted held file still binds the approval."""
    number = books.inspection()
    with books.engine.begin() as conn:
        ctx = company_ctx(conn)
        held = [uploads.hold(ctx, books.owner["name"], f"certificate-{index}.pdf",
                             f"%PDF-1.4\n% Certificate {index}\n%%EOF\n".encode())
                for index in range(6)]
    card = books.card("attach_certificate", inspection=number)
    listed = [row["value"] for row in card["rows"] if row["label"] == "File"]
    assert listed == [file["name"] for file in held[:5]]
    assert not any(file["sha256"] in str(card) for file in held)
    if change:
        with books.engine.begin() as conn:
            uploads.consume(company_ctx(conn), held[-1]["id"])
        fresh = books.approve(card)
        assert fresh["kind"] == "card" and fresh["replaces"], fresh
        assert books.read("list_certificates", inspection=number)["certificates"] == []
    else:
        posted = books.approve(card)
        assert posted["kind"] == "posted" and posted["data"]["files"] == listed, posted
        live = books.read("list_certificates", inspection=number)["certificates"]
        assert [file["name"] for file in live] == listed
        with books.engine.connect() as conn:
            assert uploads.held(company_ctx(conn), books.owner["name"]) == held[-1:]


def test_open_inspections_report_and_list_filters(books, monkeypatch):
    """9. The report ages awaiting inspections and excludes verdicts."""
    args = {"report": "quality_open_inspections"}
    number = books.inspection()
    monkeypatch.setenv("ERPCLAW_TODAY", "2026-10-29")
    row, = books.read("get_report", **args)["rows"]
    assert row == {"number": number, "item": WIDGET, "link_kind": "lot", "target_number": "W-1",
                   "recorded_date": TODAY, "age_days": 3}
    assert books.read("list_inspections", state="awaiting verdict", item=WIDGET, link_kind="lot")["inspections"]
    assert books.read("list_inspections", item=BRACKET)["inspections"] == []
    assert books.read("list_inspections", link_kind="serial")["inspections"] == []
    books.play("record_verdict", inspection=number, verdict="accept")
    assert books.read("list_inspections", state="awaiting verdict")["inspections"] == []
    assert books.read("list_inspections", state="verdicted")["inspections"][0]["number"] == number
    assert books.read("get_report", **args)["rows"] == []
    books.refuse("get_report", "report_date_unsupported", **args, as_of="2026-10-25")


@pytest.mark.postgres_only("migration history")
@pytest.mark.parametrize(("tracking", "pin"), [("lot", "FIN-1"), ("serial", "FS-1")])
def test_finished_lot_of_a_work_order(books, tracking, pin):
    """10. Inspections pin finished lots and serials, including after an upgrade from time logs."""
    books.enable("manufacturing")
    books.item("Finished Widget", **{f"{tracking}_tracked": True})
    books.receive(BRACKET, "4")
    books.play("mfg_bom_save", finished_item="Finished Widget", warehouse=MAIN,
               lines=[{"component": BRACKET, "qty": "1"}])
    first, second = [books.play("create_work_order", item="Finished Widget", quantity="1")["number"] for _ in range(2)]
    books.play("release_work_order", order=first)
    books.play("complete_work_order", order=first, good="1", **{tracking: pin})
    fields = {"item": "Finished Widget", "lines": [CHECK], f"finished_{tracking}": pin}
    books.refuse("record_inspection", "quality_pin_mismatch", work_order=second, **fields)
    completion = metadata.tables["mfg_work_order_completion"]
    id_column = f"{tracking}_id"
    record = books.card("record_inspection", work_order=first, **fields)
    assert {"item", "stock_warehouse", "mfg_work_order", "mfg_work_order_completion"} <= books.bound_tables(record)
    result = books.approve(record)
    assert result["kind"] == "posted", result
    number = result["data"]["number"]
    linked = books.read("get_inspection", inspection=number)
    ledger = metadata.tables["stock_ledger_entry"]
    with books.engine.connect() as conn:
        stored_id, receipt_id = conn.execute(select(completion.c[id_column], ledger.c[id_column]).join(
            ledger, (ledger.c.company_id == completion.c.company_id) & (ledger.c.voucher_id == completion.c.id)
            & (ledger.c.line_no == completion.c.finished_line_no)).where(
                completion.c.id == linked["source_line_id"], ledger.c.direction == "in")).one()
    assert linked["pin_number"] == pin and linked["pin_id"] == stored_id == receipt_id and stored_id
    with books.engine.begin() as conn:
        command.downgrade(config(conn), "mfg_0008_time_logs")
        assert "mfg_0008_time_logs" in applied_revisions(conn)
        assert {"lot_id", "serial_id"}.isdisjoint(c["name"] for c in inspect(conn).get_columns(completion.name))
        assert conn.execute(select(completion.c[tracking]).where(
            completion.c.id == linked["source_line_id"])).scalar_one() == pin
        upgrade_plugin(conn, "manufacturing")
    upgraded = books.inspection("Finished Widget", work_order=first, **{f"finished_{tracking}": pin})
    restored = books.read("get_inspection", inspection=upgraded)
    assert (restored["pin_number"], restored["pin_id"]) == (pin, receipt_id)


def test_with_purchases_off_the_link_refuses(books):
    """11. Optional-use guard for a switched-off source."""
    books.play("switch_off_plugin", plugin="purchases")
    inputs = {"item": BRACKET, "lines": [CHECK], "purchase_receipt": "PRN-2026-00001", "line": 1}
    out = books.act("record_inspection", **inputs)
    assert out["kind"] == "switch_on" and out["next_fields"] == {"plugin": "purchases"}
    contract = REGISTRY.contracts["record_inspection"]
    with pytest.raises(Refusal, match="The purchases app is not enabled") as refused:
        approvals.propose(books.engine, contract, inputs)
    assert refused.value.code == "plugin_not_enabled"
    assert books.inspection().startswith("QI-")


def test_same_lot_number_in_two_warehouses_and_serial(books):
    """12. The same lot number is distinguished by warehouse, with a required warehouse for serials."""
    books.receive(WIDGET, "1", EAST, lot="W-1", serial="S-2")
    results = [books.read("get_inspection", inspection=books.inspection(lot="W-1", warehouse=warehouse))
               for warehouse in (MAIN, EAST)]
    assert [r["warehouse"] for r in results] == [MAIN, EAST]
    assert results[0]["warehouse_id"] != results[1]["warehouse_id"]
    number = books.inspection(serial="S-2", warehouse=EAST)
    info = books.read("get_inspection", inspection=number)
    assert (info["warehouse"], info["pin_number"]) == (EAST, "S-2")


def test_planned_entry_stands_with_app_off(engine):
    """13. Switching on the records app delivers its catalogue area."""
    b = QualityBooks(engine, enable=False)
    b.play("switch_off_plugin", plugin="quality")
    with engine.connect() as conn:
        assert "planned.quality" in {entry.id for entry in catalogue(conn)}
    b.play("switch_on_plugin", plugin="quality")
    with engine.connect() as conn:
        assert "planned.quality" not in {entry.id for entry in catalogue(conn)}
    app = REGISTRY.plugins["quality"]
    for declaration in ("services", "voucher_types", "posting_types", "approval_amounts", "account_roles"):
        assert not getattr(app.manifest, declaration)
    assert all(REGISTRY.services[use.removesuffix("?")].effect == "read" for use in app.manifest.uses)
    stock_write_services = {name for name, service in REGISTRY.services.items()
                            if name.startswith("stock.") and service.effect == "write"}
    for path in app.migrations.parent.parent.rglob("*.py"):
        tree = ast.parse(path.read_text())
        for node in ast.walk(tree):
            if isinstance(node, ast.Constant) and isinstance(node.value, str):
                assert node.value not in stock_write_services, (path, node.lineno, node.value)
            if isinstance(node, ast.ImportFrom):
                imports = [f"{node.module}.{alias.name}" for alias in node.names]
            elif isinstance(node, ast.Import):
                imports = [alias.name for alias in node.names]
            else:
                continue
            for name in imports:
                for forbidden in ("erpclaw_core.ledger", "erpclaw_stock"):
                    assert name != forbidden and not name.startswith(f"{forbidden}."), (path, node.lineno, name)
    for contract in app.contracts:
        if contract.effect == "write":
            assert not contract.moves_money and contract.amounts == ()
            assert contract.find_by_operation_key and contract.read_set


def test_a_serial_line_is_inspected_as_all_its_units(books):
    """A line of several serials keeps the move offer while any unit is on hand, and binds every entry."""
    receipt = books.receive(WIDGET, "3", lot="W-2", first_serial="S-11", serial_count="3")
    link = {"stock_receipt": receipt, "line": 1}
    record = books.card("record_inspection", item=WIDGET, lines=[CHECK], **link)
    rows = {row["label"]: row["value"] for row in record["rows"]}
    assert rows["Serials"] == "3: S-11, S-12, S-13" and rows["Lot"] == "W-2"
    with books.engine.connect() as conn:
        bound = {key for table, key, _ in json.loads(conn.execute(select(models.approval.c.read_set_json).where(
            models.approval.c.id == record["card_id"])).scalar_one()) if table == "stock_ledger_entry"}
    assert len(bound) == 3
    number = books.approve(record)["data"]["number"]

    def move(serial):
        books.play("move_stock", source=MAIN, target=EAST,
                   lines=[{"item": WIDGET, "quantity": "1", "serial": serial}])

    move("S-11")
    card = books.card("record_verdict", inspection=number, verdict="reject", note="Scratch")
    rows = {row["label"]: row["value"] for row in card["rows"]}
    assert rows["Tracking state"] == "2 of 3 on hand"
    assert rows["Serials"] == "3: S-11, S-12, S-13"
    assert "move_between_bins" in rows["Next card"]
    assert "stock_serial" in books.bound_tables(card)
    move("S-12")
    move("S-13")
    fresh = books.approve(card)
    assert fresh["kind"] == "card" and fresh["replaces"], fresh
    assert "Next card" not in {row["label"] for row in fresh["rows"]}
    assert books.read("get_inspection", inspection=number)["tracking_state"] == "no longer on hand"


@pytest.mark.parametrize("app", ["purchases", "stock"])
def test_a_stored_inspection_reads_with_its_source_app_off(books, app):
    """The checks, verdict and certificates stay readable when the app that owns the goods is off."""
    if app == "purchases":
        number = books.inspection(BRACKET, purchase_receipt=books.purchase(), line=1)
    else:
        number = books.inspection()
    books.play("record_verdict", inspection=number, verdict="reject", note="Bent")
    with books.engine.begin() as conn:
        for dependent in ("pos", "maintenance", "manufacturing", "warehouse", "sales_documents", "payments"):
            if is_enabled(conn, dependent):
                disable_plugin(conn, dependent)
        disable_plugin(conn, app)
    stored = books.read("get_inspection", inspection=number)
    assert (stored["verdict"], stored["note"]) == ("reject", "Bent")
    assert stored["lines"] == [CHECK] and stored["certificates"] == []
    assert stored["linked_state"] == f"The {app} app is not enabled in these books."


GONE = "all returned, no longer on hand"


def _rows(card):
    return {row["label"]: row["value"] for row in card["rows"]}


def test_a_purchase_line_returned_in_full_says_its_goods_are_no_longer_on_hand(books):
    """The receipt stays open after a full return, so the cards say that the goods of the line are gone."""
    receipt = books.purchase()
    link = {"purchase_receipt": receipt, "line": 1}
    number = books.inspection(BRACKET, **link)
    verdict = {"inspection": number, "verdict": "reject", "note": "Bent"}

    def send_back(quantity):
        books.play("return_to_supplier", receipt=receipt,
                   lines=[{"line": 1, "item": BRACKET, "quantity": quantity}])

    send_back("4")
    assert "Goods" not in _rows(books.card("record_verdict", **verdict))
    assert "goods_state" not in books.read("get_inspection", inspection=number)
    send_back("6")
    for card in (books.card("record_inspection", item=BRACKET, lines=[CHECK], **link),
                 books.card("record_verdict", **verdict)):
        assert (_rows(card)["Linked state"], _rows(card).get("Goods")) == ("open", GONE)
    out = books.act("get_inspection", inspection=number)
    assert out["data"]["linked_state"] == "open" and out["data"].get("goods_state") == GONE
    assert f"Goods · {GONE}" in out["text"]


def test_a_stock_receipt_line_returned_in_full_says_its_goods_are_no_longer_on_hand(books, monkeypatch):
    """The same words for a goods receipt line whose every entry went back."""
    receipt = books.receive(BRACKET, "3")
    link = {"stock_receipt": receipt, "line": 1}
    number = books.inspection(BRACKET, **link)
    verdict = {"inspection": number, "verdict": "reject", "note": "Bent"}
    assert "Goods" not in _rows(books.card("record_verdict", **verdict))
    # No card returns goods against a plain goods receipt, so the returned figure itself stands in.
    monkeypatch.setattr(stock, "returned_against", lambda ctx, entry: (Decimal(3), Decimal(6)))
    card = books.card("record_verdict", **verdict)
    assert (_rows(card)["Linked state"], _rows(card).get("Goods")) == ("open", GONE)
    assert "Next card" not in _rows(card)
