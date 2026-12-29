"""App declarations, accounts and slot reads on the books."""
from __future__ import annotations

import secrets as random
import shutil
from contextvars import copy_context
from dataclasses import replace
from decimal import Decimal
from uuid import uuid4

import pytest
from pydantic import ValidationError
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError

from erpclaw_core import door, models as m
from erpclaw_core.accounts import create_account
from erpclaw_core.common import Refusal, company_ctx
from erpclaw_core.declarations import RoleDecl

from tests.backup.backup_support import open_target, pg_new
from service_plugins import install, register
from test_plugins import fill, plug
from tests.chart_file import caller_plugin


def _approve(engine, owner, action, fields):
    card = door.act(engine, action, fields, owner)
    assert card["kind"] == "card", card
    return door.approve(engine, card["card_id"], card["digest"], owner)


def _posted(engine, owner, action, fields):
    out = _approve(engine, owner, action, fields)
    assert out["kind"] == "posted", out
    return out


def test_presence_and_declaration_reads(engine, monkeypatch):
    """Test 4. App metadata is available independently of the books' switch."""
    from erpclaw_core.plugins import (REGISTRY, declares_service, documents_of, exports_of, is_enabled, loaded_order,
                                      manifest_of, owner_of_contract, owner_of_voucher_type, reports_of,
                                      services_of, title_of)

    _posted(engine, door.person(engine), "switch_off_plugin", {"plugin": "tax"})
    with engine.connect() as conn:
        assert is_enabled(conn, "sales")
        assert not is_enabled(conn, "tax")
        assert not is_enabled(conn, "no_such_plugin")
    assert loaded_order() == tuple(REGISTRY.order)
    assert "usa.seed_us_books" in services_of("usa")
    assert ("seed_us_books", "write") in [(s.name, s.effect) for s in manifest_of("usa").services]
    assert REGISTRY.services["usa.seed_us_books"].effect == "write"
    sales = manifest_of("sales")
    assert sales.name == "sales"
    assert services_of("sales") == tuple(f"sales.{s.name}" for s in sales.services)
    assert "sales.invoice_state" in services_of("sales")
    assert documents_of("sales") == tuple(d.kind for d in sales.documents)
    assert tuple(r.name for r in reports_of("reports")) == tuple(manifest_of("reports").reports)
    assert tuple(e.file for e in exports_of("sales")) == tuple(sales.export_files)
    assert owner_of_contract("create_invoice") == "sales"
    assert owner_of_voucher_type("sales_invoice") == ("sales", sales.posting_types["sales_invoice"])
    sales.capabilities.network.append("another.example")
    try:
        assert "another.example" not in manifest_of("sales").capabilities.network
    finally:
        sales.capabilities.network.pop()
    report, *_ = reports_of("reports")
    monkeypatch.setattr(report, "title", "changed title")
    assert reports_of("reports")[0].title != report.title
    export, *_ = exports_of("sales")
    monkeypatch.setattr(export, "place", -1)
    assert exports_of("sales")[0].place != export.place
    assert title_of("sales") == "Sales"
    assert manifest_of("tax").name == "tax"
    assert manifest_of("no_such_plugin") is None
    assert services_of("no_such_plugin") == documents_of("no_such_plugin") == ()
    assert reports_of("no_such_plugin") == exports_of("no_such_plugin") == ()
    assert title_of("no_such_plugin") is None
    assert owner_of_contract("missing") is None and owner_of_voucher_type("missing") == (None, None)
    assert not declares_service("no_such_plugin", "sales.invoice_state")


@pytest.mark.postgres_only(reason="roles and grants")
def test_a_declared_role_holds_an_account_and_posts(engine, monkeypatch, tmp_path, pg_new):
    """Test 5. A declared role survives account creation, a journal posting and both restores; a backup whose
    account does not fit its app role, or whose role differs from the declaration, is refused by both restores."""
    from test_backup import _rewrite
    from erpclaw_core import backup, restore_upgrade
    from erpclaw_core.plugins import record_disabled

    with pytest.raises(ValidationError):
        RoleDecl(name="MixedRole", root="expense", side="debit")
    app = plug("role_app", account_roles=[RoleDecl(name="test_role", root="expense", side="debit")])
    install(monkeypatch, engine, caller_plugin.plugin())
    register(monkeypatch, app)
    with engine.begin() as conn:
        record_disabled(conn, app)
    owner = door.person(engine)
    _posted(engine, owner, "switch_on_plugin", {"plugin": app.name})
    _posted(engine, owner, "chart_insert_run",
            {"rows": [{"number": "6980", "name": "Field Supplies", "parent": "6000", "role": "test_role"}]})
    _posted(engine, owner, "record_journal",
            {"memo": "Field supplies", "lines": [{"account": "6980", "debit": "12.50"},
                                                  {"account": "1100", "credit": "12.50"}]})
    with engine.begin() as conn:
        account = conn.execute(select(m.account).where(m.account.c.number == "6980")).mappings().one()
        assert (account["account_type"], account["root_type"], account["normal_side"]) == (
            "test_role", "expense", "debit")
        assert conn.execute(select(m.account_role.c.owner).where(
            m.account_role.c.name == "test_role")).scalar_one() == app.name
        assert conn.execute(select(m.ledger_entry.c.debit).where(
            m.ledger_entry.c.account_id == account["id"])).scalar_one() == Decimal("12.50")
        with pytest.raises(Refusal) as exc:
            create_account(company_ctx(conn), number="1490", name="Wrong root", root="asset", parent="1000",
                           account_type="test_role")
        assert exc.value.code == "role_account_mismatch"
        with pytest.raises(IntegrityError, match="ck_account_type"), conn.begin_nested():
            conn.execute(m.account.update().where(m.account.c.id == account["id"]).values(account_type="TEST-ROLE"))

    path = tmp_path / "books"
    backup.backup(engine, path)
    for restore in (backup.restore, restore_upgrade.restore):
        target = pg_new()
        restore(path, target)
        restored = open_target(target)
        try:
            with restored.connect() as conn:
                posting = (select(m.account.c.account_type, m.account_role.c.owner, m.ledger_entry.c.debit)
                           .join(m.account_role, m.account_role.c.name == m.account.c.account_type)
                           .join(m.ledger_entry, m.ledger_entry.c.account_id == m.account.c.id)
                           .where(m.account.c.id == account["id"]))
                assert conn.execute(posting).one() == ("test_role", app.name, Decimal("12.50"))
        finally:
            restored.dispose()

    for original, invalid in (("expense", "asset"), ("debit", "credit")):
        forged = tmp_path / invalid
        shutil.copytree(path, forged)

        def change_account(lines):
            return [line.replace(f'"{original}"', f'"{invalid}"') if '"test_role"' in line else line for line in lines]

        _rewrite(forged, "account", change_account)
        for restore in (backup.restore, restore_upgrade.restore):
            with pytest.raises(backup.BackupRefused, match="account 6980 does not have the root and side"):
                restore(forged, pg_new())

    def change_role_side(lines):
        return [line.replace('"debit"', '"credit"') if '"test_role"' in line else line for line in lines]

    _rewrite(path, "account_role", change_role_side)
    for restore in (backup.restore, restore_upgrade.restore):
        with pytest.raises(backup.BackupRefused, match="account_role rows differ from their app declarations"):
            restore(path, pg_new())


@pytest.mark.postgres_only(reason="roles and grants")
def test_owner_update_makes_an_apps_roles_its_declaration(engine, monkeypatch, runtime_login, tmp_path, pg_new):
    """The update records a role an installed app newly declares and removes or changes one no account holds. When an
    account holds a role the app drops or changes, it refuses and records nothing. The books' own backup restores."""
    from sqlalchemy.engine import make_url
    from erpclaw_core import backup, books_update, restore_upgrade
    from erpclaw_core.plugins import BooksRefused

    app = caller_plugin.plugin()
    install(monkeypatch, engine, app)
    runtime_role = make_url(runtime_login).username

    def declare(*roles):
        monkeypatch.setattr(app, "manifest", app.manifest.model_copy(update={"account_roles": list(roles)}))

    def recorded(target=engine):
        with target.connect() as conn:
            digest = conn.execute(select(m.plugin_install.c.manifest_digest).where(
                m.plugin_install.c.name == app.name)).scalar_one()
            return digest, {row.name: (row.root_type, row.normal_side) for row in conn.execute(
                select(m.account_role).where(m.account_role.c.owner == app.name))}

    held = RoleDecl(name="delivery_cost", root="expense", side="debit")
    spare = RoleDecl(name="spare_cost", root="expense", side="debit")
    declare(held, spare)
    assert books_update.update(engine, runtime_role)["updated"]
    assert not books_update.update(engine, runtime_role)["updated"]
    _posted(engine, door.person(engine), "chart_insert_run",
            {"rows": [{"number": "6980", "name": "Delivery costs", "parent": "6000", "role": held.name}]})
    before = recorded()
    assert before == (app.manifest.digest(), {"delivery_cost": ("expense", "debit"), "spare_cost": ("expense", "debit")})

    for roles in ((held.model_copy(update={"root": "income", "side": "credit"}), spare), (spare,)):
        declare(*roles)
        with pytest.raises(BooksRefused, match="delivery_cost, which account 6980 Delivery costs holds"):
            books_update.update(engine, runtime_role)
        assert recorded() == before

    declare(held, spare.model_copy(update={"root": "income", "side": "credit"}))
    assert books_update.update(engine, runtime_role)["updated"]
    assert recorded()[1] == {"delivery_cost": ("expense", "debit"), "spare_cost": ("income", "credit")}
    declare(held)
    assert books_update.update(engine, runtime_role)["updated"]
    assert recorded() == (app.manifest.digest(), {"delivery_cost": ("expense", "debit")})

    path = tmp_path / "books"
    backup.backup(engine, path)
    for restore in (backup.restore, restore_upgrade.restore):
        target = pg_new()
        restore(path, target)
        restored = open_target(target)
        try:
            assert recorded(restored) == recorded()
        finally:
            restored.dispose()


def test_planned_areas_end_the_planned_refusal(engine, monkeypatch):
    """Test 6. A manifest delivers an area on switch-on, the customer count entry too, and each declaration has one
    owner."""
    from erpclaw_core.catalogue import catalogue, decide
    from erpclaw_core.plugins import PluginRefused, record_disabled

    area, counts = "planned.manufacturing", "planned.customer_counts"
    app = plug("area_app", planned_areas=[area, counts])
    with pytest.raises(PluginRefused) as exc:
        fill(app, plug("other_area", planned_areas=[area]))
    assert str(exc.value) == (f"app other_area: planned area {area} is already declared by area_app. "
                              "Each planned area has one owner.")
    with pytest.raises(PluginRefused) as exc:
        fill(plug("other_area", planned_areas=["planned.missing"]))
    assert str(exc.value) == ("app other_area: planned area planned.missing is unknown. "
                              "Declare an area from the catalogue.")

    register(monkeypatch, app)
    with engine.begin() as conn:
        record_disabled(conn, app)
        entries = catalogue(conn)
        refused = decide(entries, area)
    assert (refused.outcome, refused.capability, refused.text) == (
        "c", area, "Manufacturing: bills of materials and work orders is not in ERPClaw yet.")
    assert [entry.id for entry in entries].count(counts) == 1
    _posted(engine, door.person(engine), "switch_on_plugin", {"plugin": app.name})
    with engine.connect() as conn:
        assert {area, counts}.isdisjoint(entry.id for entry in catalogue(conn))


def test_a_slot_filler_can_call_a_read_service(engine, monkeypatch):
    """Test 7. A payment-link filler reads as itself, inside a sales approval and outside one, and never writes."""
    from erpclaw_core import approval_scope, approvals, secrets
    from erpclaw_core.payment_link import link_for
    from erpclaw_core.plugins import REGISTRY, call_service, declares_service, disable_plugin
    from erpclaw_sales import tables as sales

    assert declares_service("payments", "sales.open_invoices")
    service = "sales.invoice_state"

    def link(ctx, invoice_id):
        assert approval_scope.running_app() == "link_app"
        with pytest.raises(Refusal) as refused:
            with approval_scope.slot_call(ctx, "payments"):
                pass
        assert refused.value.code == "undeclared_service"
        with pytest.raises(Refusal) as refused:
            call_service(ctx, "payments", "sales.open_invoices", {"as_of": ctx.today.isoformat()})
        assert refused.value.code == "undeclared_service"
        for operation in (
            lambda: approvals.approve(engine, "missing", None),
            lambda: approvals.approve(engine, "missing", None, principal=owner),
            lambda: approvals.propose(engine, contract, {}, principal=owner),
            lambda: secrets.read_secret("smtp_password", ctx.company_id, consumer="email"),
            lambda: secrets.read_smtp_password(ctx.company_id),
            secrets.binding_store,
            lambda: secrets.remove_secret_in_commit(ctx.conn, owner["id"], "smtp_password", ctx.company_id),
        ):
            with pytest.raises(Refusal) as refused:
                operation()
            assert refused.value.code == "forbidden"
        state = call_service(ctx, "link_app", service, {"invoice_id": invoice_id})
        return {"provider": "link_app", "url": f"https://pay.example/{state['number']}", "state": "ready"}

    with engine.begin() as conn:
        disable_plugin(conn, "payments")
        invoice = conn.execute(select(sales.invoice.c.id, sales.invoice.c.number)
                               .order_by(sales.invoice.c.number).limit(1)).one()
    filler = plug("link_app", slots={"payment_link": link}, depends={"sales": ">=0.0.1"},
                  uses=["sales.invoice_state", "sales.make_invoice"])
    install(monkeypatch, engine, filler)
    monkeypatch.setitem(REGISTRY.slots["payment_link"], filler.name, link)
    contract = REGISTRY.contracts["create_invoice"]
    original = contract.commit

    checked = []
    replace_check = False

    def after_commit(ctx):
        assert approval_scope.committing(ctx) is None
        for operation in (lambda: approvals.approve(engine, "missing", None),
                          lambda: approvals.propose(engine, contract, {}, principal=owner)):
            with pytest.raises(Refusal) as refused:
                operation()
            assert refused.value.code == "forbidden"
        checked.append(approval_scope.running_app())

    def commit(ctx, inp, key):
        if replace_check:
            ctx.checks["sales_readback"] = lambda _: pytest.fail("an unregistered check ran")
        ctx.register_check("sales_readback", after_commit)
        found = link_for(ctx, invoice.id)
        assert found["url"] == f"https://pay.example/{invoice.number}"
        assert approval_scope.running_app() == "sales"
        assert approval_scope.committing(ctx) is not None
        return original(ctx, inp, key)

    monkeypatch.setattr(contract, "commit", approval_scope._wrap_contract(commit, "sales", contract.name, "commit"))
    fields = {"customer": "Wayne Enterprises", "items": [{"item": "Circuit Board", "quantity": "2"}]}
    owner = door.person(engine)
    with engine.connect() as conn:  # no approval: our own filler is still the caller of its read
        assert link_for(company_ctx(conn), invoice.id)["url"] == f"https://pay.example/{invoice.number}"
    _posted(engine, owner, "create_invoice", fields)
    assert checked == ["sales"]
    replace_check = True
    out = _approve(engine, owner, "create_invoice", fields)
    assert (out["kind"], out["code"]) == ("refusal", "forbidden")
    replace_check = False
    service = "sales.make_invoice"
    out = _approve(engine, owner, "create_invoice", fields)
    assert (out["kind"], out["code"]) == ("refusal", "service_outside_commit")
    with engine.connect() as conn, pytest.raises(Refusal) as exc:
        link_for(company_ctx(conn), invoice.id)  # no approval: a write service still refuses
    assert exc.value.code == "service_outside_commit"


def test_registered_callbacks_keep_their_app_outside_a_card():
    """The schema, report, export, service and selected slot each run under their registered owner."""
    from erpclaw_core import approvals, approval_scope
    from erpclaw_core.contracts import Contract, Input, Service, ServiceModel
    from erpclaw_core.declarations import ExportFile, Report
    from erpclaw_core.manifest import ServiceDecl
    from erpclaw_core.metrics import Metric

    def callback(value, *args):
        assert approval_scope.running_app() == app.name
        for operation in (lambda: approvals.approve(None, "missing", None),
                          lambda: approvals.propose(None, contract, {})):
            with pytest.raises(Refusal) as refused:
                operation()
            assert refused.value.code == "forbidden"
        return value

    contract = Contract("sample_read", "sample", "read", "Read a sample.", Input, run=callback, schema_hook=callback)
    app = plug("sample", contracts=[contract], metrics=[Metric("sample_metric", "Sample", "Read it.", callback)],
               reports=["sample_report"], export_files=["sample.csv"],
               services=[ServiceDecl(name="sample_read", effect="read")], slots={"message_sender": callback})
    app.reports.append(Report("sample_report", "Sample", callback))
    app.exports.append(ExportFile("sample", "sample.csv", 1, callback))
    app.services.append(Service("sample_read", "read", ServiceModel, ServiceModel, callback))
    registry = fill(app)
    contract.tool_schema()
    for fn in (registry.contracts[contract.name].run, registry.metrics["sample_metric"].run,
               registry.reports["sample_report"].build, registry.exports["sample.csv"].build,
               registry.services["sample.sample_read"].fn, registry.slot_filler("message_sender", {app.name})[1]):
        assert fn("sample") == "sample"
        assert approval_scope.running_app() is None


@pytest.mark.postgres_only(reason="roles and grants")
def test_an_input_models_own_hooks_run_under_its_app(engine, monkeypatch):
    """An app's input model validates, dumps and builds its schema under its app: at the door, on the card and at the
    approval. A draft or an approval made from inside any of them refuses."""
    from pydantic import ConfigDict, field_serializer, model_validator
    from erpclaw_core import approval_scope, approvals
    from erpclaw_core.contracts import Contract, Input, Preview, Result, Service, Shown
    from erpclaw_core.manifest import ServiceDecl
    from erpclaw_core.plugins import REGISTRY, call_service
    from erpclaw_core.setup import create_company

    seen = []

    def observe(where):
        for operation in (lambda: approvals.approve(engine, "missing", None, principal=owner),
                          lambda: approvals.propose(engine, REGISTRY.contracts["create_invoice"], {},
                                                    principal=owner)):
            with pytest.raises(Refusal) as refused:
                operation()
            assert refused.value.code == "forbidden"
        seen.append((where, approval_scope.running_app()))

    class NoteIn(Input):
        model_config = ConfigDict(json_schema_extra=lambda schema: observe("schema"))
        note: str

        @model_validator(mode="after")
        def _validated(self):
            observe("validate")
            return self

        @field_serializer("note")
        def _dumped(self, note):
            observe("dump")
            return note

        def takes_no_date(self, ctx):
            observe("date")
            return True

    def preview(ctx, inp):
        shown = Shown(ctx.currency)
        shown.title("Save a note")
        shown.line("Note", inp.note)
        shown.book("Nothing is posted.")
        return Preview(shown.card(), inp.note)

    contract = Contract("save_note", "note_app", "write", "Save a note.", NoteIn, preview=preview,
                        commit=lambda ctx, inp, key: Result("Saved.", {}),
                        find_by_operation_key=lambda ctx, key: None,
                        read_set=lambda ctx, inp: [("company", ctx.company_id)])
    other = replace(contract, name="save_memo", plugin="memo_app")
    owner = door.person(engine)
    provider = plug("memo_app", contracts=[other], services=[ServiceDecl(name="echo_note", effect="read")])

    def echo_note(ctx, inp):
        for company_id in companies:
            assert approval_scope._executing_as("memo_app", company_id=company_id) == (company_id == ctx.company_id)
        return {"note": f"{ctx.company_name}: {inp.note}"}

    provider.services.append(Service("echo_note", "read", NoteIn, NoteIn, echo_note))
    caller = plug("note_app", contracts=[contract], depends={"memo_app": ">=1"}, uses=["memo_app.echo_note"])
    install(monkeypatch, engine, provider, caller)
    for registered in (contract, other):
        seen.clear()
        assert "note" in registered.tool_schema()["function"]["parameters"]["properties"]
        _posted(engine, owner, registered.name, {"note": "hello"})
        assert set(seen) == {(hook, registered.plugin) for hook in ("schema", "validate", "dump", "date")}
        assert approval_scope.running_app() is None

    with engine.connect() as conn:
        first = company_ctx(conn)
    second_id = create_company(engine, "Other Books")
    companies = {first.company_id: first.company_name, second_id: "Other Books"}
    with engine.connect() as conn:
        for company_id, name in companies.items():
            seen.clear()
            ctx = company_ctx(conn, company_id=company_id)
            assert call_service(ctx, "note_app", "memo_app.echo_note", {"note": "hello"}) == {"note": f"{name}: hello"}
            assert set(seen) == {("validate", "memo_app"), ("dump", "memo_app")}
            assert approval_scope.running_app() is None


def test_scheduled_validators_run_as_their_app_before_consent(engine, monkeypatch):
    """The poll input and the daily service's input and output validate inside their app's callback."""
    import asyncio
    from types import SimpleNamespace

    from pydantic import model_validator

    from erpclaw_books_server import due_work
    from erpclaw_core import approval_scope, approvals
    from erpclaw_core.plugins import REGISTRY
    from test_hosted_consent_cards import proposal

    card = proposal(engine)
    assert card.status == "card"
    seen = []

    def observed_model(model, app, hook):
        class Observed(model):
            @model_validator(mode="after")
            def check_identity(self):
                assert approval_scope.running_app() == app, hook
                with pytest.raises(Refusal) as refused:
                    approvals.approve(engine, card.approval_id, card.digest)
                assert refused.value.code == "forbidden"
                seen.append(hook)
                return self

        return Observed

    poll = REGISTRY.plugins["bank_feeds"].manifest.poll
    contract = REGISTRY.contracts[poll.read]
    service = REGISTRY.services["sales.due_work"]
    monkeypatch.setattr(contract, "input_model", observed_model(contract.input_model, "bank_feeds", "poll"))
    monkeypatch.setattr(service, "input_model", observed_model(service.input_model, "sales", "input"))
    monkeypatch.setattr(service, "output_model", observed_model(service.output_model, "sales", "output"))

    asyncio.run(due_work.run_tick(engine, SimpleNamespace(public_url="http://localhost"), due_work.DueWorkState()))
    assert seen == ["poll", "input", "output"]
    with engine.connect() as conn:
        status = select(m.approval.c.status).where(m.approval.c.id == card.approval_id)
        assert conn.execute(status).scalar_one() == "pending"
        assert conn.execute(select(m.hosted_books_consent)).first() is None


@pytest.mark.postgres_only("more than one person in one books file")
def test_clearing_the_mail_password_needs_the_approving_person_and_company(engine, monkeypatch):
    """Inside the email app's approved commit, the saved password is cleared only for the person who approved the
    card and the commit's company. Another person or company is refused before the store is touched."""
    import os
    from unittest.mock import Mock

    from erpclaw_core import administration, approval_scope, approvals, plugins, secrets
    from erpclaw_core.setup import create_company
    from erpclaw_email import smtp

    with engine.begin() as conn:
        company = company_ctx(conn).company_id
        administration.add_principal(conn, "Mail admin", ["manage_secrets"], [company])
    admin = door.person(engine, "Mail admin")
    other_company = create_company(engine, "Other Books")
    with engine.begin() as conn:
        plugins.disable_plugin(conn, "email_folder")
    plugins.install_plugin(engine, "email")
    password_item = f"erpclaw-v3-smtp-{company}"
    other_item = f"erpclaw-v3-smtp-{other_company}"
    other_binding_item = f"erpclaw-v3-smtp-binding-{other_company}"
    other_binding = "other company's binding"
    env_name = "ERPCLAW_SMTP_PASSWORD_" + company.replace("-", "_")
    other_env_name = "ERPCLAW_SMTP_PASSWORD_" + other_company.replace("-", "_")
    password, other_password, env_password = (random.token_hex(16) for _ in range(3))
    monkeypatch.delenv(env_name, raising=False)
    monkeypatch.setenv(other_env_name, random.token_hex(16))
    reads, deleted = [], []
    stored = {password_item: password, other_item: other_password, other_binding_item: other_binding}

    class Store:
        def read(self, item):
            reads.append(item)
            return stored.get(item)

        def write(self, item, value):
            stored[item] = value

        def delete(self, item):
            deleted.append(item)
            stored.pop(item, None)

    monkeypatch.setattr(secrets, "_platform_store", lambda **kwargs: Store())
    contract = plugins.REGISTRY.contracts["update_email_sender"]
    original = getattr(contract.commit, "_approval_scope_original", contract.commit)
    outcomes = []
    handles = []

    def commit(ctx, inp, key):
        bindings = secrets.binding_store()
        handles.append(bindings)
        for operation, args in ((bindings.read, ()), (bindings.write, ("replacement",)), (bindings.delete, ())):
            with pytest.raises(Refusal) as refused:
                operation(other_binding_item, *args)
            assert refused.value.code == "forbidden"
        assert other_binding_item not in reads + deleted
        assert stored[other_binding_item] == other_binding
        for read in (secrets.read_smtp_password,
                     lambda target: secrets.read_secret("smtp_password", target, consumer="email")):
            assert read(ctx.company_id) == password
            with pytest.raises(Refusal) as refused:
                read(other_company)
            assert refused.value.code == "forbidden"
        assert smtp.company_password(ctx.company_id) == password
        with monkeypatch.context() as patches:
            patches.setenv(env_name, env_password)
            lookup = Mock(wraps=os.environ.get)
            patches.setattr(os.environ, "get", lookup)
            assert smtp.company_password(ctx.company_id) == env_password
            with pytest.raises(Refusal) as refused:
                smtp.company_password(other_company)
            assert refused.value.code == "forbidden"
            with pytest.raises(Refusal) as refused:
                secrets.read_smtp_password(other_company)
            assert refused.value.code == "forbidden"
            assert [call.args[0] for call in lookup.call_args_list] == [env_name]
        assert other_item not in reads

        class CompanyName(str):
            __hash__ = str.__hash__

            def __eq__(self, other):
                return False

        checked = secrets.check_manage_secrets(ctx.conn, owner["id"], CompanyName("smtp_password"),
                                               CompanyName(ctx.company_id))
        assert (type(checked.secret), type(checked.target)) == (str, str)
        assert checked.company_ids == (ctx.company_id,)
        for person, target in ((admin["id"], ctx.company_id), (owner["id"], other_company),
                               (owner["id"], ctx.company_id)):
            try:
                outcomes.append(secrets.remove_secret_in_commit(ctx.conn, person, "smtp_password", target))
            except Refusal as refused:
                outcomes.append((refused.code, len(deleted)))
        return original(ctx, inp, key)

    monkeypatch.setattr(contract, "commit", approval_scope._wrap_contract(commit, "email", contract.name, "commit"))
    owner = door.person(engine)
    fields = dict(from_address="books@example.test", display_name="Company Books", smtp_host="smtp.example",
                  port=587, security="starttls", username="books", reply_to="reply@example.test")
    card = approvals.propose(engine, contract, fields, principal=owner, company_id=company)
    assert card.status == "card"
    outcome = door.approve(engine, card.approval_id, card.digest, owner)
    assert outcome["kind"] == "posted", outcome
    assert outcomes == [("forbidden", 0), ("forbidden", 0), True]
    assert deleted == [password_item]
    assert password_item not in stored
    assert stored[other_item] == other_password
    assert stored[other_binding_item] == other_binding
    own_binding_item = f"erpclaw-v3-smtp-binding-{company}"
    for app, target in (("email", other_company), ("sales", company)):
        with approval_scope._running_as(app, company_id=target):
            before = list(reads)
            for requested in (company, other_company):
                with pytest.raises(Refusal) as refused:
                    handles[0].read(f"erpclaw-v3-smtp-binding-{requested}")
                assert refused.value.code == "forbidden"
            assert own_binding_item not in reads[len(before):]
            assert reads == before
    with pytest.raises(Refusal) as refused:
        secrets.read_smtp_password(other_company)
    assert refused.value.code == "forbidden"
    with pytest.raises(Refusal) as refused:
        secrets.binding_store()
    assert refused.value.code == "forbidden"


def test_binding_store_refuses_the_password_item(monkeypatch, tmp_path):
    """An email callback can round-trip its binding and cannot access a password item through the handle."""
    from erpclaw_core import approval_scope, secrets

    platform_store = secrets._platform_store
    company_id = str(uuid4())
    password_item = f"erpclaw-v3-smtp-{company_id}"
    reads = []
    store = {password_item: random.token_hex(16)}
    monkeypatch.setattr(secrets, "_platform_store", lambda **kwargs: store_backend)

    class Store:
        def read(self, item):
            assert type(item) is str
            reads.append(item)
            return store.get(item)

        def write(self, item, value):
            assert type(item) is str
            assert item.startswith("erpclaw-v3-smtp-binding-")
            store[item] = value

        def delete(self, item):
            assert type(item) is str
            assert item.startswith("erpclaw-v3-smtp-binding-")
            del store[item]

    class BindingName(str):
        def __str__(self):
            return self

        def startswith(self, *args):
            return True

    with pytest.raises(Refusal) as refused:
        secrets.read_smtp_password("unbound")
    assert refused.value.code == "forbidden"
    store_backend = Store()
    with approval_scope._running_as("email"):
        for read in (secrets.binding_store, lambda: secrets.read_smtp_password(company_id)):
            with pytest.raises(Refusal) as refused:
                read()
            assert refused.value.code == "forbidden"
    with approval_scope._running_as("email", company_id=company_id):
        observed = copy_context()
        bindings = secrets.binding_store()
        for operation, args in ((bindings.read, ()), (bindings.write, ("value",)), (bindings.delete, ())):
            for name in (password_item, BindingName(password_item)):
                with pytest.raises(ValueError, match="binding"):
                    operation(name, *args)
        assert reads == []
        item = BindingName("erpclaw-v3-smtp-binding-" + company_id)
        bindings.write(item, "value")
        assert bindings.read(item) == "value"
        bindings.delete(item)
        assert bindings.read(item) is None
        key_item, key = "erpclaw-v3-smtp-binding-key", random.token_hex(32)
        bindings.write(key_item, key)
        with pytest.raises(Refusal) as refused:
            bindings.delete(key_item)
        assert refused.value.code == "forbidden"
        assert store[key_item] == key
        monkeypatch.setattr(secrets, "_platform_store", secrets._UnavailableStore)
        assert secrets.binding_store() is None
        unusable = tmp_path / "file"
        unusable.touch()
        monkeypatch.setattr(secrets.sys, "platform", "linux")
        monkeypatch.setenv("ERPCLAW_SECRETS_DIR", str(unusable))
        monkeypatch.setattr(secrets, "_platform_store", platform_store)
        linux_bindings = secrets.binding_store()
        assert linux_bindings is not None
        with pytest.raises(Refusal) as refused:
            linux_bindings.read(item)
        assert refused.value.code == "secret_store_unavailable"
    with pytest.raises(Refusal) as refused:
        observed.run(bindings.read, item)
    assert refused.value.code == "forbidden"


def test_the_mail_sender_opens_its_records_through_the_company_check(monkeypatch):
    """The email app's own binding reads are refused for another company and in another app's callback."""
    from erpclaw_core import approval_scope, secrets
    from erpclaw_email import smtp

    company_id, other_company = str(uuid4()), str(uuid4())
    own_item, other_item = (f"erpclaw-v3-smtp-binding-{c}" for c in (company_id, other_company))
    reads = []

    class Store:
        def read(self, item):
            reads.append(item)
            return "record"

    monkeypatch.setattr(secrets, "_platform_store", lambda **kwargs: Store())
    with approval_scope._running_as("email", company_id=company_id):
        store = smtp._usable_store()
        assert store.read(own_item) == "record"
        with pytest.raises(Refusal) as refused:
            store.read(other_item)
        assert refused.value.code == "forbidden"
    with approval_scope._running_as("sales", company_id=company_id):
        with pytest.raises(smtp._BindingUnusable):
            smtp._usable_store()
    assert reads == [own_item]

