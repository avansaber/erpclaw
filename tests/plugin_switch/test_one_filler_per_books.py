"""At most one switched-on app fills each one-filler slot in a set of books.

Planted apps fill a slot beside the shipped ones. Two fillers of one slot load in one engine; in one set of books the
switch-on card, a straight switch-on and an install refuse the second, and books that somehow hold two switched-on
fillers let neither answer: the approval ask, the invoice's email check and the outbox stop instead of taking the
first. A slot whose cardinality is many takes every filler, and the mail pair keeps its own words.
"""
from __future__ import annotations

import dataclasses
import logging
from decimal import Decimal

import pytest
from sqlalchemy import func, select

from erpclaw_core import door, models as m, outbox, plugins
from erpclaw_core.common import Refusal, company_ctx
from erpclaw_core.contracts import ApprovalNeeds
from erpclaw_core.manifest import SlotDecl
from erpclaw_core.migrate import upgrade_plugin
from erpclaw_core.outbox import SendOutcome, SenderSnapshot, deliver_pending, enqueue
from erpclaw_core.plugins import (REGISTRY, SLOT_WORDS, SLOTS, EmptySlot, Plugin, Registry, disable_plugin,
                                  enable_plugin, enabled_plugins, install_record, record_disabled)

from service_plugins import install
from test_plugins import plug
from tests.approval_needs.standin import COMMITTED, NEXT, PLANTED, reset

CALLED: list[str] = []  # the planted fillers that were asked, by name
SENDER = SenderSnapshot(from_address="books@stark.example", from_name="Stark Books", reply_to=None, read_entry=None)
RULES_WORDS = "names the approver group for an approval amount"


@pytest.fixture(autouse=True)
def _none_called():
    CALLED.clear()


def _filler(name: str):
    """A planted filler that answers nothing and notes that it was asked."""
    def fill(*args):
        CALLED.append(name)
        return None

    return fill


def _mailer(name: str):
    """A planted send_message filler: it marks the message, then the mail server accepts it."""
    def send(settings, msg, mark_data):
        CALLED.append(name)
        assert mark_data() is True
        return SendOutcome("after_data", "accepted", 250, "ok")

    return send


def _without(p: Plugin, slot: str) -> Plugin:
    """The app as the fill set takes it beside a planted filler of `slot`: without its own fill of that slot."""
    if slot not in p.slots:
        return p
    kept = {k: v for k, v in p.manifest.slots.items() if k != slot}
    return dataclasses.replace(p, slots={k: v for k, v in p.slots.items() if k != slot},
                               manifest=p.manifest.model_copy(update={"slots": kept}))


def _plant(monkeypatch, slot: str, name: str, fn, cardinality: str = "one") -> Plugin:
    """A planted app filling `slot`, checked as the loader checks it beside the loaded apps (their own fill of the
    slot left out, so the planted app is checked as its only filler), then added to the engine's registry for this
    test."""
    p = plug(name, slots={slot: fn}, declare={"slots": {slot: SlotDecl(cardinality=cardinality, selection="planted")}})
    Registry().fill([_without(REGISTRY.plugins[n], slot) for n in REGISTRY.order] + [p])
    monkeypatch.setitem(REGISTRY.plugins, name, p)
    if slot not in REGISTRY.slots:
        monkeypatch.setitem(REGISTRY.slots, slot, {})
    monkeypatch.setitem(REGISTRY.slots[slot], name, fn)
    return p


def _shipped_fillers_off(engine, slot: str) -> None:
    """Each shipped app that fills `slot` and is on in these books is switched off: the planted apps are the slot's
    only fillers here."""
    with engine.begin() as conn:
        for name in sorted(enabled_plugins(conn)):
            if slot in REGISTRY.plugins[name].slots:
                disable_plugin(conn, name)


def _record_off(engine, *ps: Plugin) -> None:
    with engine.begin() as conn:
        for p in ps:
            record_disabled(conn, p)


def _record_on_straight(engine, *ps: Plugin) -> None:
    """Each app recorded switched on past every switch-on check: books in a state no switch-on path makes."""
    _record_off(engine, *ps)
    with engine.begin() as conn:
        for p in ps:
            conn.execute(m.plugin_install.update().where(m.plugin_install.c.name == p.name).values(status="installed"))


def _status(engine, name: str) -> str | None:
    with engine.connect() as conn:
        return conn.execute(select(m.plugin_install.c.status).where(m.plugin_install.c.name == name)).scalar()


def _card_count(engine) -> int:
    with engine.connect() as conn:
        return conn.execute(select(func.count()).select_from(m.approval)).scalar_one()


def _switch_on(engine, owner, name: str) -> None:
    card = door.act(engine, "switch_on_plugin", {"plugin": name}, owner)
    assert card["kind"] == "card", card
    done = door.approve(engine, card["card_id"], card["digest"], owner)
    assert done["kind"] == "posted", done
    assert _status(engine, name) == "installed"


def _refused_on(engine, owner, name: str) -> dict:
    out = door.act(engine, "switch_on_plugin", {"plugin": name}, owner)
    assert out["kind"] == "refusal", out
    return out


def _filled_twice(slot: str, first: str, second: str) -> str:
    return (f"Two apps are switched on for one job in these books: {first} and {second} each {SLOT_WORDS[slot]}. "
            "Switch one off.")


def _raises_filled_twice(call, slot: str, first: str, second: str):
    """The call raises the two-fillers fault in its pinned words: a fault, never an empty slot."""
    with pytest.raises(RuntimeError) as raised:
        call()
    assert str(raised.value) == _filled_twice(slot, first, second)
    assert isinstance(raised.value, plugins.SlotFilledTwice) and not isinstance(raised.value, EmptySlot)
    return raised.value


def test_second_approval_rules_filler_refused_at_every_place(engine, monkeypatch):
    """Test 1. One planted approval_rules filler is switched on by its card. A second, recorded off, is refused at its
    switch-on card and at a straight switch-on, and stays off; a third is refused at its install and is not recorded.
    Each refusal has the same code and words, naming the first."""
    owner = door.person(engine)
    _shipped_fillers_off(engine, "approval_rules")
    first, second, third = (_plant(monkeypatch, "approval_rules", n, _filler(n))
                            for n in ("rulesfirst", "rulessecond", "rulesthird"))
    _record_off(engine, first, second)
    _switch_on(engine, owner, "rulesfirst")
    words = f"These books already have rulesfirst switched on as the app that {RULES_WORDS}; disable it first."

    refused = _refused_on(engine, owner, "rulessecond")
    assert (refused["code"], refused["text"]) == ("slot_already_filled", words)
    with pytest.raises(Refusal) as straight:
        with engine.begin() as conn:
            enable_plugin(conn, "rulessecond")
    assert (straight.value.code, straight.value.message) == ("slot_already_filled", words)
    assert _status(engine, "rulessecond") == "disabled"
    with pytest.raises(Refusal) as installed:
        with engine.begin() as conn:
            install_record(conn, third)
    assert (installed.value.code, installed.value.message) == ("slot_already_filled", words)
    assert _status(engine, "rulesthird") is None
    assert _status(engine, "rulesfirst") == "installed"
    assert CALLED == []


def test_two_enabled_fillers_never_answer(engine, monkeypatch, caplog):
    """Test 2. Books that hold two switched-on fillers of a one-filler slot (recorded past switch-on) let neither
    answer: the slot raises the two-fillers fault naming both in name order, before either is called. The approval
    ask of a money card fails closed and no card is made; the invoice's email check fails and no card is made; the
    outbox sends nothing and keeps every row queued until one filler is switched off. A many slot still takes its
    first filler, and an empty one-filler slot still says so in today's words."""
    owner = door.person(engine)

    # every slot of core, by its cardinality: two fillers of a one slot are a fault, a many slot takes the first
    for slot, cardinality in SLOTS.items():
        r = Registry()
        r.slots[slot] = {"fillerb": _filler("fillerb"), "fillera": _filler("fillera")}
        if cardinality == "one":
            _raises_filled_twice(lambda: r.slot_filler(slot, {"core", "fillera", "fillerb"}), slot,
                                 "fillera", "fillerb")
        else:
            assert r.slot_filler(slot, {"core", "fillera", "fillerb"})[0] == "fillerb"
    assert CALLED == []

    # the approval ask: the planted money card of the amount rule tests, with two rule apps on
    reset()
    install(monkeypatch, engine, plug("plantedmoney", contracts=[PLANTED], approval_amounts=["planted_money"]))
    _shipped_fillers_off(engine, "approval_rules")
    rules = [_plant(monkeypatch, "approval_rules", n, _filler(n)) for n in ("rulestwo", "rulesone")]
    _record_on_straight(engine, *rules)
    with engine.connect() as conn:
        enabled = enabled_plugins(conn)
    fault = _raises_filled_twice(lambda: REGISTRY.slot_filler("approval_rules", enabled), "approval_rules",
                                 "rulesone", "rulestwo")
    assert fault.slot == "approval_rules" and fault.fillers == ["rulesone", "rulestwo"]
    cards = _card_count(engine)
    NEXT["needs"] = ApprovalNeeds(amount=Decimal("2400.00"))
    _raises_filled_twice(lambda: door.act(engine, "planted_money", {"note": "big"}, owner), "approval_rules",
                         "rulesone", "rulestwo")
    assert (_card_count(engine), COMMITTED, CALLED) == (cards, [], [])

    # a many slot with two fillers on takes the first; an empty one-filler slot says so as today
    journals = [_plant(monkeypatch, "import_journal", n, _filler(n), "many") for n in ("journalb", "journala")]
    _record_on_straight(engine, *journals)
    with engine.connect() as conn:
        enabled = enabled_plugins(conn)
    assert REGISTRY.slot_filler("import_journal", enabled)[0] == "journalb"
    with pytest.raises(EmptySlot, match="^No app posts journals to an external system in these books.$"):
        REGISTRY.slot_filler("post_journal", enabled)

    # the outbox and the invoice's email check, with two mail apps on
    _shipped_fillers_off(engine, "send_message")
    mailers = [_plant(monkeypatch, "send_message", n, _mailer(n)) for n in ("mailtwo", "mailone")]
    _record_on_straight(engine, *mailers)
    with engine.connect() as conn:
        _raises_filled_twice(lambda: outbox.slot_available(conn, "send_message"), "send_message",
                             "mailone", "mailtwo")
    cards = _card_count(engine)
    invoice = {"customer": "Wayne Enterprises", "items": [{"item": "Circuit Board", "quantity": "2"}], "email": True}
    _raises_filled_twice(lambda: door.act(engine, "create_invoice", invoice, owner), "send_message",
                         "mailone", "mailtwo")
    assert _card_count(engine) == cards
    with engine.begin() as conn:
        ctx = company_ctx(conn)
        queued = [enqueue(ctx, "deliver_message", f"ap{n}@wayne.example", "Invoice", "Body", None, sender=SENDER)
                  for n in (1, 2)]

    def held() -> list[tuple]:
        with engine.connect() as conn:
            attempts = conn.execute(select(func.count()).select_from(m.outbox_attempt).where(
                m.outbox_attempt.c.outbox_id.in_(queued))).scalar_one()
            rows = conn.execute(select(m.outbox.c.status, m.outbox.c.tries).where(
                m.outbox.c.id.in_(queued))).all()
        return [tuple(r) for r in rows] + [("attempts", attempts)]

    _raises_filled_twice(lambda: deliver_pending(engine), "send_message", "mailone", "mailtwo")
    assert held() == [("queued", 0), ("queued", 0), ("attempts", 0)]
    caplog.clear()
    with caplog.at_level(logging.WARNING, logger=outbox.__name__):
        outbox.OutboxSweeper(engine)._sweep()  # the sweeper's pass: one line, and it runs again
    assert [r.getMessage() for r in caplog.records if r.name == outbox.__name__] == [
        "Outbox delivery pass did not finish; it will retry."]
    assert held() == [("queued", 0), ("queued", 0), ("attempts", 0)] and CALLED == []

    with engine.begin() as conn:
        disable_plugin(conn, "mailtwo")
    sent = deliver_pending(engine)
    assert sorted(r["status"] for r in sent if r["id"] in queued) == ["accepted", "accepted"]
    assert CALLED == ["mailone", "mailone"]


def test_off_filler_frees_the_slot(engine, monkeypatch):
    """Test 3. A planted payment_link filler A is on and B is off: B's card is refused naming A. A switched off frees
    the slot, and B's card commits; then A's card is refused naming B."""
    owner = door.person(engine)
    _shipped_fillers_off(engine, "payment_link")
    a, b = (_plant(monkeypatch, "payment_link", n, _filler(n)) for n in ("linka", "linkb"))
    _record_off(engine, a, b)
    _switch_on(engine, owner, "linka")
    words = "These books already have {} switched on as the app that gives an invoice's pay link; disable it first."
    refused = _refused_on(engine, owner, "linkb")
    assert (refused["code"], refused["text"]) == ("slot_already_filled", words.format("linka"))
    assert _status(engine, "linkb") == "disabled"
    with engine.begin() as conn:
        disable_plugin(conn, "linka")
    _switch_on(engine, owner, "linkb")
    refused = _refused_on(engine, owner, "linka")
    assert (refused["code"], refused["text"]) == ("slot_already_filled", words.format("linkb"))
    assert (_status(engine, "linka"), _status(engine, "linkb")) == ("disabled", "installed")


def test_many_slot_second_filler_switches_on(engine, monkeypatch):
    """Test 4. Two planted import_journal fillers, recorded off, both switch on by their cards: a slot whose
    cardinality is many takes every filler."""
    owner = door.person(engine)
    many = SlotDecl(cardinality="many", selection="every journal source")
    journals = [plug(n, slots={"import_journal": _filler(n)}, declare={"slots": {"import_journal": many}})
                for n in ("journalone", "journaltwo")]
    Registry().fill([REGISTRY.plugins[n] for n in REGISTRY.order] + journals)
    for p in journals:
        monkeypatch.setitem(REGISTRY.plugins, p.name, p)
    _record_off(engine, *journals)
    for p in journals:
        _switch_on(engine, owner, p.name)


def test_message_pair_keeps_its_words(engine, monkeypatch):
    """Test 5. The mail pair keeps its code and words: with the folder connector on, the email app's card is refused;
    a second folder connector is refused in the same words, not as a second filler of its slot; and with the email
    app on instead, the folder connector's card is refused naming it."""
    owner = door.person(engine)
    email = REGISTRY.plugins["email"]
    with engine.begin() as conn:  # recorded off with its tables, as new owner books record it
        if email.migrations is not None:
            upgrade_plugin(conn, "email")
        record_disabled(conn, email)
    assert _status(engine, "email_folder") == "installed"
    refused = _refused_on(engine, owner, "email")
    assert (refused["code"], refused["text"]) == (
        "message_connector_installed", "These books already send messages through email_folder; disable it first.")
    folder = _plant(monkeypatch, "deliver_message", "folderb", _filler("folderb"))
    _record_off(engine, folder)
    refused = _refused_on(engine, owner, "folderb")
    assert (refused["code"], refused["text"]) == (
        "message_connector_installed", "These books already send messages through email_folder; disable it first.")
    with engine.begin() as conn:
        disable_plugin(conn, "email_folder")
    _switch_on(engine, owner, "email")
    refused = _refused_on(engine, owner, "email_folder")
    assert (refused["code"], refused["text"]) == (
        "message_connector_installed", "These books already send messages through email; disable it first.")
