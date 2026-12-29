"""Preventive schedules, their due dates and the open-work report."""
import ast
from concurrent.futures import ThreadPoolExecutor
from datetime import date
from pathlib import Path
from threading import Event
from time import monotonic, sleep

import pytest
from alembic import command
from sqlalchemy import event, inspect, select, text
from sqlalchemy.engine import make_url
from starlette.applications import Starlette
from starlette.testclient import TestClient

from conftest import IS_SQLITE_RUN
from erpclaw_books_server import cards, due_work, page, settings
from erpclaw_core import administration, approvals, books_update, common, db, door, migrate, models as m, setup
from erpclaw_core.plugins import REGISTRY

from tests.maintenance.scenarios import (
    approve, equipment, post_visit, propose, read, record_visit, refuse, save, schedule, warranty_parts,
)

CUTOFF = date(2026, 11, 1)
SERVICE = "maintenance.due_work"
REPORT = "maintenance_open_work"
WORK_CHANGED = "Open work changed since this card; ask again."
SECOND_COMPANY_WORK = "Second Company — 1 open service request (finish each with close_maintenance_request)"


def due(engine, day=CUTOFF):
    service = REGISTRY.services[SERVICE]
    with engine.connect() as conn:
        ctx = common.company_ctx(conn)
        return service.output_model.model_validate(service.fn(ctx, service.input_model(date=day))).model_dump()


@pytest.fixture
def maintenance_runtime(engine, runtime_login):
    if IS_SQLITE_RUN:  # file books have no upgrade history and no runtime login: the app is switched on in place
        if [row["status"] for row in read(engine, "list_plugins")["rows"] if row["name"] == "maintenance"] == ["off"]:
            save(engine, "switch_on_plugin", plugin="maintenance")
        yield engine
        return
    # Put the demo books back to the state before they had a Maintenance app.
    with engine.begin() as conn:
        command.downgrade(migrate.config(conn), "maintenance@base")
        assert not any(inspect(conn).has_table(table) for table in ("maint_equipment", "maint_request", "maint_schedule",
                                                                  "maint_visit", "maint_visit_part"))
        conn.execute(m.plugin_install.delete().where(m.plugin_install.c.name == "maintenance"))
    update = books_update.update(engine, make_url(runtime_login).username)
    assert update["plugins"]["maintenance"] == [None, "maint_0002_visits"]
    runtime = db.make_engine(runtime_login)
    try:
        installed = read(runtime, "list_plugins")["rows"]
        assert [row["status"] for row in installed if row["name"] == "maintenance"] == ["off"]
        assert SERVICE not in {row["service"] for row in due_work.collect(runtime, CUTOFF)["services"]}
        save(runtime, "switch_on_plugin", plugin="maintenance")
        yield runtime
    finally:
        runtime.dispose()


@pytest.mark.postgres_only("table and column grants of the runtime login: a file books run has no roles or grants")
def test_the_runtime_login_holds_only_the_planned_grants(maintenance_runtime):
    """Test 5: the runtime login reads and adds visit rows and changes only the named columns."""
    engine = maintenance_runtime
    grants = {
        "maint_equipment": {"name", "customer_id", "item_id", "serial", "note", "active"},
        "maint_request": {"status"},
        "maint_schedule": {"title", "interval_days", "next_due", "note", "active", "last_visit"},
        "maint_visit": {"status", "invoice_id", "invoice_number", "issue_posting_id", "parts_issued"},
        "maint_visit_part": set(),
    }
    with engine.connect() as conn:
        for table, updates in grants.items():
            for privilege in ("SELECT", "INSERT", "UPDATE", "DELETE"):
                assert conn.execute(text("SELECT has_table_privilege(:table, :privilege)"),
                                    {"table": table, "privilege": privilege}).scalar_one() == (
                    privilege in {"SELECT", "INSERT"})
            allowed = {column["name"] for column in inspect(conn).get_columns(table) if conn.execute(
                text("SELECT has_column_privilege(:table, :column, 'UPDATE')"),
                {"table": table, "column": column["name"]}).scalar_one()}
            assert allowed == updates


def test_due_count_by_date(maintenance_runtime, monkeypatch):
    """Test 5: the service, report cutoff and the daily lines use the saved dates."""
    engine = maintenance_runtime
    assert SERVICE in dict(due_work.due_work_services())
    number = equipment(engine)["number"]
    one = schedule(engine, number, replay=True)
    assert one["number"] == "MPS-2026-00001"
    assert read(engine, "list_preventive_schedules")["rows"] == [{
        "number": one["number"], "equipment": number, "title": "Inspect seals", "interval_days": 30,
        "next_due": "2026-11-01", "active": True, "last_visit": None}]
    zero = {"count": 0, "summary": "No preventive service visits due."}
    assert due(engine, date(2026, 10, 26)) == zero
    assert due(engine) == {"count": 1, "summary": "1 preventive service visit due."}
    two = schedule(engine, number, title="Check alignment")
    assert two["number"] == "MPS-2026-00002"
    plural = {"count": 2, "summary": "2 preventive service visits due."}
    assert due(engine) == plural
    collected = due_work.collect(engine, CUTOFF)
    assert {"service": SERVICE, **plural} in collected["services"]
    for render in (due_work.page_line, due_work.chat_line):
        assert "2 preventive service visits due today." in render(collected)
    monkeypatch.setenv("ERPCLAW_TODAY", CUTOFF.isoformat())
    assert not any(REGISTRY.contract_plugin[name] == "maintenance"
                   for name in due_work.prepare(engine, door.person(engine)))
    save(engine, "switch_off_plugin", plugin="maintenance")
    assert SERVICE not in {r["service"] for r in due_work.collect(engine, CUTOFF)["services"]}
    save(engine, "switch_on_plugin", plugin="maintenance")
    stale = propose(engine, "change_preventive_schedule", schedule=one["number"], interval_days=60)
    for row in (one, two):
        save(engine, "change_preventive_schedule", replay=True, schedule=row["number"], active=False)
    assert approve(engine, stale)["kind"] != "posted"
    assert due(engine) == zero


def test_open_work_report(engine):
    """Test 6: the report and switch-off card read open requests and the report uses its cutoff."""
    report_args = {"report": REPORT, "as_of": CUTOFF.isoformat()}
    assert read(engine, "get_report", **report_args)["count"] == 0
    number = equipment(engine)["number"]
    pending = save(engine, "record_maintenance_request", subject="Pump leaks", customer="Hooli", equipment=number)
    first = schedule(engine, number)
    schedule(engine, number, title="Check alignment", next_due="2026-11-02")
    switch_off = propose(engine, "switch_off_plugin", plugin="maintenance")
    assert open_work_rows(switch_off) == [
        "1 open service request (finish each with close_maintenance_request); "
        "2 active preventive schedules (finish each with change_preventive_schedule)"]
    result = read(engine, "get_report", **report_args)
    assert [(r["number"], r["customer"]) for r in result["open_requests"]] == [(pending["number"], "Hooli")]
    assert [(r["number"], r["equipment"]) for r in result["due_schedules"]] == [(first["number"], number)]
    save(engine, "close_maintenance_request", request=pending["number"], status="closed")
    assert_work_changed(approve(engine, switch_off))
    fresh = propose(engine, "switch_off_plugin", plugin="maintenance")
    assert open_work_rows(fresh) == ["2 active preventive schedules (finish each with change_preventive_schedule)"]
    save(engine, "change_preventive_schedule", schedule=first["number"], active=False)
    result = read(engine, "get_report", **report_args)
    assert result["open_requests"] == result["due_schedules"] == []


def open_work_rows(card):
    return [row["value"] for row in card["rows"] if row["label"] == "Open work"]


def assert_work_changed(result):
    assert result["kind"] == "refusal" and result["code"] == "open_work_changed", result
    assert result["text"].endswith(WORK_CHANGED), result


def draft_in_company(engine, company, action, person=None, **fields):
    return approvals.propose(engine, REGISTRY.contracts[action], fields, principal=person or door.person(engine),
                             company_id=company)


def accept_draft(engine, card, person=None):
    return door.approve(engine, card.approval_id, card.digest, person or door.person(engine))


@pytest.fixture
def maintenance_companies(engine):
    with engine.connect() as conn:
        first = common.company_ctx(conn).company_id
    second = setup.create_company(engine, "Second Company")
    customer = draft_in_company(engine, second, "add_customer", name="Second Company Customer")
    assert accept_draft(engine, customer)["kind"] == "posted"
    return first, second


@pytest.mark.parametrize(("kind", "line"), [
    ("request", "1 open service request (finish each with close_maintenance_request)"),
    ("visit", "1 unbilled service visit (finish each with bill_service_visit or cancel_service_visit)"),
    ("warranty", "1 warranty issue (finish each with bill_service_visit or cancel_service_visit)"),
    ("schedule", "1 active preventive schedule (finish each with change_preventive_schedule)"),
])
def test_switch_off_lists_unfinished_maintenance(engine, kind, line):
    number = equipment(engine)["number"]
    empty = propose(engine, "switch_off_plugin", plugin="maintenance")
    assert open_work_rows(empty) == ["None."]
    if kind == "request":
        pending = save(engine, "record_maintenance_request", subject="Pump leaks", customer="Hooli", equipment=number)
        action, fields = "close_maintenance_request", {"request": pending["number"], "status": "closed"}
    elif kind == "schedule":
        pending = schedule(engine, number, next_due="2026-12-01")
        action, fields = "change_preventive_schedule", {"schedule": pending["number"], "active": False}
    else:
        parts = [warranty_parts(engine)] if kind == "warranty" else []
        pending = record_visit(engine, number, parts=parts)
        if kind == "warranty":
            assert post_visit(engine, "issue_service_visit_parts", visit=pending)["ledger"] == []
        action, fields = "cancel_service_visit", {"visit": pending}

    current = propose(engine, "switch_off_plugin", plugin="maintenance")
    assert open_work_rows(current) == [line]
    assert_work_changed(approve(engine, empty))
    save(engine, action, **fields)
    assert_work_changed(approve(engine, current))
    cleared = propose(engine, "switch_off_plugin", plugin="maintenance")
    assert open_work_rows(cleared) == ["None."]
    assert approve(engine, cleared)["data"] == {"plugin": "maintenance", "status": "off"}


@pytest.mark.postgres_only("more than one company in one books file")
def test_switch_off_counts_open_work_in_the_second_company(engine, maintenance_companies, monkeypatch):
    first, second = maintenance_companies
    owner = door.person(engine)
    with engine.begin() as conn:
        rights = ["view", "draft", "approve", "post", "install_plugins"]
        administration.add_principal(conn, "First Company Manager", rights, [first])
    manager = door.person(engine, "First Company Manager")

    switch = {"plugin": "maintenance"}
    empty = draft_in_company(engine, first, "switch_off_plugin", **switch)
    assert [value for label, value in empty.card["lines"] if label == "Open work"] == ["None."]
    pending = accept_draft(engine, draft_in_company(engine, second, "record_maintenance_request",
                           customer="Second Company Customer", subject="Inspect pump"))
    assert pending["kind"] == "posted", pending

    assert_work_changed(accept_draft(engine, empty))
    current = draft_in_company(engine, first, "switch_off_plugin", **switch)
    assert [value for label, value in current.card["lines"] if label == "Open work"] == [SECOND_COMPANY_WORK]
    with pytest.raises(common.Refusal, match=r"^Your view permissions do not cover these books\.$"):
        draft_in_company(engine, first, "switch_off_plugin", manager, **switch)
    denied = accept_draft(engine, current, manager)
    assert denied["kind"] == "refusal" and denied["code"] == "forbidden", denied
    assert all(card["card_id"] != current.approval_id for card in door.waiting(engine, manager))

    with engine.begin() as conn:
        administration.grant(conn, manager["name"], ["view"], second)
    manager = door.person(engine, manager["name"])
    own = draft_in_company(engine, first, "switch_off_plugin", manager, **switch)
    [entry] = door.own_waiting(engine, manager)
    assert entry["card_id"] == own.approval_id and open_work_rows(entry) == [SECOND_COMPANY_WORK]
    store = cards.CardStore()
    stored = store.add(card_result=entry, preparer=manager, conversation_id=None, valid_for=approvals.VALID_FOR)
    cfg = settings.Settings("127.0.0.1:8001", "127.0.0.1", 8001, "http://testserver", None, "off", False)
    monkeypatch.setattr(page.signin, "who", lambda *_: manager)
    app = Starlette(routes=page.page_routes(engine, cfg, store, approvals.VALID_FOR))
    with TestClient(app) as client:
        url = f"/api/cards/{stored.page_token}"
        assert open_work_rows(client.get(url).json()) == [SECOND_COMPANY_WORK]
        assert len(client.get("/api/waiting").json()["mine"]) == 1
        with engine.begin() as conn:
            administration.revoke(conn, manager["name"], ["view"], second)
        assert client.get(url).status_code == 404
        assert client.get(f"/a/{stored.page_token}").status_code == 404
        assert client.get("/api/waiting").json()["mine"] == []
        assert door.own_waiting(engine, manager) == []
        csrf = "page".ljust(43, "x")
        client.cookies.set("erpclaw_csrf", csrf)
        headers = {"X-CSRF": csrf}
        assert client.post(f"{url}/yes", json={"version": 1}, headers=headers).status_code == 404
        batch = client.post("/api/waiting/yes", json={"cards": [{"token": stored.page_token, "version": 1}]},
                            headers=headers).json()
        assert [entry["outcome"] for entry in batch["results"]] == ["not_found"]
        assert all("card" not in entry for entry in batch["results"])

        for path in (url, f"/a/{stored.page_token}"):
            with engine.begin() as conn:
                administration.grant(conn, manager["name"], ["view"], second)
            manager = door.person(engine, manager["name"])
            approvable = page._approvable_for

            async def revoke_during_lookup(*args):
                with engine.begin() as conn:
                    administration.revoke(conn, manager["name"], ["view"], second)
                return await approvable(*args)

            with monkeypatch.context() as patch:
                patch.setattr(page, "_approvable_for", revoke_during_lookup)
                response = client.get(path)
            assert response.status_code == 404 and response.text == "Not found"

        # Permission can change while an answer is travelling through the door.
        for route, method in (("yes", "approve"), ("batch", "approve_batch"),
                              ("no", "decline"), ("change", "decline")):
            with engine.begin() as conn:
                administration.grant(conn, manager["name"], ["view"], second)
            manager = door.person(engine, manager["name"])
            if method == "decline":
                offered = draft_in_company(engine, first, "switch_off_plugin", owner, **switch)
                entry = next(card for card in door.waiting(engine, manager) if card["card_id"] == offered.approval_id)
                stored = store.add(card_result=entry, preparer=owner, conversation_id=None,
                                   valid_for=approvals.VALID_FOR)
                url = f"/api/cards/{stored.page_token}"
            answer = getattr(door, method)
            door_results = []

            def revoke_before_answer(*args, **kwargs):
                with engine.begin() as conn:
                    administration.revoke(conn, manager["name"], ["view"], second)
                result = answer(*args, **kwargs)
                door_results.append(result)
                return result

            with monkeypatch.context() as patch:
                patch.setattr(door, method, revoke_before_answer)
                if route == "batch":
                    result = client.post("/api/waiting/yes", headers=headers,
                                         json={"cards": [{"token": stored.page_token, "version": 1}]}).json()
                    [entry] = result["results"]
                    assert entry["outcome"] == "not_found" and "card" not in entry
                else:
                    body = {"version": 1}
                    if route == "change":
                        body["note"] = "Keep maintenance on."
                    response = client.post(f"{url}/{route}", json=body, headers=headers)
                    assert response.status_code == 404 and response.text == "Not found"
                if method == "decline":
                    [declined] = door_results
                    assert declined["kind"] == "declined", declined

        with engine.begin() as conn:
            administration.grant(conn, manager["name"], ["view"], second)
        manager = door.person(engine, manager["name"])
        waiting = draft_in_company(engine, first, "add_customer", owner, name="First Company Customer")
        entries = {card["card_id"]: card for card in door.waiting(engine, manager)}
        switch_link = store.add(card_result=entries[current.approval_id], preparer=owner, conversation_id=None,
                                valid_for=approvals.VALID_FOR)
        customer_link = store.add(card_result=entries[waiting.approval_id], preparer=owner, conversation_id=None,
                                  valid_for=approvals.VALID_FOR)

        async def revoke_after_batch_approvals(_engine):
            with engine.begin() as conn:
                administration.revoke(conn, manager["name"], ["view"], second)

        monkeypatch.setattr(page, "_deliver_waiting_mail", revoke_after_batch_approvals)
        result = client.post("/api/waiting/yes", headers=headers, json={"cards": [
            {"token": switch_link.page_token, "version": 2},
            {"token": customer_link.page_token, "version": 1},
        ]}).json()
        hidden, posted = result["results"]
        assert hidden["outcome"] == "not_found" and "card" not in hidden
        assert posted["outcome"] == "posted"

    closed = draft_in_company(engine, second, "close_maintenance_request",
                              request=pending["data"]["number"], status="closed")
    assert accept_draft(engine, closed)["kind"] == "posted"
    assert_work_changed(accept_draft(engine, current))
    cleared = draft_in_company(engine, first, "switch_off_plugin", **switch)
    assert [value for label, value in cleared.card["lines"] if label == "Open work"] == ["None."]
    assert accept_draft(engine, cleared)["data"] == {"plugin": "maintenance", "status": "off"}


@pytest.mark.postgres_only("row locks")
@pytest.mark.parametrize("isolation", ["READ COMMITTED", "REPEATABLE READ"])
@pytest.mark.parametrize("request_first", [True, False], ids=["request-first", "switch-off-first"])
def test_switch_off_and_first_request_serialize(maintenance_runtime, maintenance_companies, request_first, isolation):
    """Approve an empty switch-off and the second company's first request in overlapping transactions."""
    engine = maintenance_runtime.execution_options(isolation_level=isolation)
    first, second = maintenance_companies
    switch = draft_in_company(engine, first, "switch_off_plugin", plugin="maintenance")
    assert [value for label, value in switch.card["lines"] if label == "Open work"] == ["None."]
    request = draft_in_company(engine, second, "record_maintenance_request",
                              customer="Second Company Customer", subject="Inspect pump")
    holder, waiter = (request, switch) if request_first else (switch, request)
    mutation = "INSERT INTO maint_request " if request_first else "UPDATE plugin_install SET status="
    paused, release = Event(), Event()
    holder_pids = []

    def hold_after_write(conn, cursor, statement, parameters, context, executemany):
        if statement.startswith(mutation):
            holder_pids.append(conn.exec_driver_sql("SELECT pg_backend_pid()").scalar_one())
            paused.set()
            assert release.wait(15), "The waiting approval did not finish its lock check."

    event.listen(engine, "after_cursor_execute", hold_after_write)
    try:
        with ThreadPoolExecutor(max_workers=2) as pool:
            try:
                holding = pool.submit(accept_draft, engine, holder)
                assert paused.wait(10), "The first approval did not reach its write."
                waiting = pool.submit(accept_draft, engine, waiter)
                with engine.connect() as observer:
                    deadline = monotonic() + 5
                    while not observer.execute(text(
                        "SELECT EXISTS (SELECT 1 FROM pg_locks WHERE NOT granted "
                        "AND :holder = ANY(pg_blocking_pids(pid)))"
                    ), {"holder": holder_pids[0]}).scalar_one():
                        assert not waiting.done(), waiting.result()
                        assert monotonic() < deadline, "The second approval did not wait for the first transaction."
                        sleep(0.01)
            finally:
                release.set()
            first_result, second_result = holding.result(timeout=10), waiting.result(timeout=10)
    finally:
        event.remove(engine, "after_cursor_execute", hold_after_write)

    assert first_result["kind"] == "posted", first_result
    with engine.connect() as conn:
        status = conn.execute(select(m.plugin_install.c.status).where(m.plugin_install.c.name == "maintenance"))
        assert status.scalar_one() == ("installed" if request_first else "disabled")
        requests = conn.execute(text("SELECT subject FROM maint_request WHERE company_id = :company"),
                                {"company": second}).scalars().all()
    if request_first:
        assert_work_changed(second_result)
        assert requests == ["Inspect pump"]
    else:
        assert second_result["kind"] == "refusal" and second_result["code"] == "plugin_not_enabled", second_result
        assert requests == []


@pytest.mark.postgres_only("migration history")
@pytest.mark.parametrize("first_record", ["equipment", "visit"])
def test_downgrade_refuses_a_snapshot_older_than_the_first_record(engine, first_record):
    """A downgrade cannot drop the table after a first record commits outside its snapshot."""
    if first_record == "equipment":
        with engine.begin() as conn:
            command.downgrade(migrate.config(conn), "maint_0001_records")
        table, target = "maint_equipment", "maintenance@base"
    else:
        number = equipment(engine)["number"]
        table, target = "maint_visit", "maint_0001_records"

    count = text(f"SELECT count(*) FROM {table}")
    with engine.connect().execution_options(isolation_level="REPEATABLE READ") as stale:
        with pytest.raises(RuntimeError, match="downgrade requires READ COMMITTED isolation"), stale.begin():
            assert stale.execute(count).scalar_one() == 0
            if first_record == "equipment":
                equipment(engine)
            else:
                record_visit(engine, number)
            assert stale.execute(count).scalar_one() == 0
            command.downgrade(migrate.config(stale), target)
    with engine.connect() as conn:
        assert conn.execute(count).scalar_one() == 1


def test_schedule_refusals(engine):
    """Test 7: invalid intervals and unknown equipment leave no schedule."""
    number = equipment(engine)["number"]
    fields = {"equipment": number, "title": "Inspect seals", "next_due": CUTOFF.isoformat()}
    for invalid in (0, "1.5", True, 2**63):
        assert refuse(engine, "add_preventive_schedule", "maint_bad_interval", interval_days=invalid, **fields) == (
            "Interval days must be a whole number of at least 1.")
    refuse(engine, "add_preventive_schedule", "maint_unknown_equipment", interval_days=30,
           **(fields | {"equipment": "EQ-2026-90000"}))
    assert read(engine, "list_preventive_schedules")["rows"] == []
    refuse(engine, "change_preventive_schedule", "maint_unknown_schedule", schedule="MPS-2026-90000", active=False)


def test_inactive_equipment_refuses_and_is_not_due(engine):
    """Test 8: the linked equipment's status controls new work and the due reads."""
    number = equipment(engine)["number"]
    existing = schedule(engine, number)
    stale = propose(engine, "add_preventive_schedule", equipment=number, title="Check alignment",
                    interval_days=30, next_due=CUTOFF.isoformat())
    save(engine, "change_equipment", equipment=number, active=False)
    assert approve(engine, stale)["kind"] != "posted"
    refuse(engine, "record_maintenance_request", "maint_equipment_inactive",
           equipment=number, subject="Pump leaks", customer="Hooli")
    refuse(engine, "add_preventive_schedule", "maint_equipment_inactive",
           equipment=number, title="Check alignment", interval_days=30, next_due=CUTOFF.isoformat())
    assert due(engine)["count"] == 0
    assert read(engine, "get_report", report=REPORT, as_of=CUTOFF.isoformat())["due_schedules"] == []
    save(engine, "change_equipment", equipment=number, active=True)
    assert due(engine)["count"] == 1
    assert [row["number"] for row in read(engine, "list_preventive_schedules")["rows"]] == [existing["number"]]


def test_maintenance_records_post_nothing():
    """Test 9: equipment, requests, schedules and the due read have no posting or stock dependency."""
    package = Path(__file__).resolve().parents[2] / "plugins/erpclaw-maintenance/src/erpclaw_maintenance"
    for path in ("contracts/equipment.py", "contracts/request.py", "contracts/schedule.py", "due_work.py"):
        module = ast.parse((package / path).read_text())
        calls = {node.args[2].value for node in ast.walk(module) if isinstance(node, ast.Call)
                 and getattr(node.func, "id", None) == "call_service"}
        assert calls == ({"stock.serial_status"} if path == "contracts/equipment.py" else set())
        for node in ast.walk(module):
            if isinstance(node, ast.ImportFrom):
                assert node.module is None or not node.module.startswith(("erpclaw_stock", "erpclaw_core.ledger"))
                # The one optional look at stock: equipment asks stock.serial_status for a warning on its card.
                assert all(name.name != "ledger" for name in node.names)
                assert path == "contracts/equipment.py" or all(name.name != "call_service" for name in node.names)
            if isinstance(node, ast.Import):
                assert all(not name.name.startswith(("erpclaw_stock", "erpclaw_core.ledger")) for name in node.names)
