"""The order in which the apps' migrations run: each app after the apps it depends on and the apps it names in
`migrates_after`, whatever the apps' names are.

Tax's migrations read the invoices and bills of sales and purchases, and tax depends on neither. An added app whose
name sorts first and which depends on tax must not pull tax's migrations ahead of theirs.
"""
from __future__ import annotations

import uuid
from dataclasses import replace
from types import SimpleNamespace

import pytest
from sqlalchemy import Column, ForeignKey, String, Table, inspect, text
from sqlalchemy.engine import make_url

from backup_support import NOW, open_target, pg_new  # noqa: F401 (fixture)
from conftest import drop_everything
from erpclaw_core import backup as bk, backup_reflect as br, books_update, migrate, plugins, restore_upgrade as ru
from erpclaw_core.db import OWNER_MARK, READ, metadata
from erpclaw_core.migrate import applied_revisions, upgrade
from erpclaw_core.plugins import REGISTRY, PluginRefused, Registry, _branch_ids, check_installed, install_into
from erpclaw_core.setup import create_company, create_own_books
from test_plugins import plug

ADDED = "aaa_added"

ADDED_0001 = f'''"""an added app's table, with a key into tax's rates"""
from alembic import op
import sqlalchemy as sa

revision = '{ADDED}_0001'
down_revision = None
branch_labels = ('{ADDED}',)
depends_on = None
creates = ('{ADDED}_note',)


def upgrade() -> None:
    op.create_table('{ADDED}_note', sa.Column('id', sa.String(length=36), nullable=False),
                    sa.Column('tax_rate_id', sa.String(length=36), sa.ForeignKey('tax_rate.id'), nullable=True),
                    sa.PrimaryKeyConstraint('id'))


def downgrade() -> None:
    raise NotImplementedError
'''


@pytest.fixture(autouse=True)
def _loaded():
    plugins.load_plugins()


def _add(monkeypatch, app) -> None:
    """`app` beside the loaded apps, in the order the loader would register them."""
    monkeypatch.setitem(REGISTRY.plugins, app.name, app)
    monkeypatch.setattr(REGISTRY, "order", plugins._dependency_order(dict(REGISTRY.plugins)))


@pytest.fixture
def added_on_tax(monkeypatch):
    """An added app, with no tables, whose name sorts first and which depends on tax."""
    app = plug(ADDED, depends={"tax": ">=0.0.1"})
    _add(monkeypatch, app)
    assert REGISTRY.order.index("tax") < REGISTRY.order.index("sales")  # registration follows the names
    return app


def _old_books(engine, *branches: str, installed: tuple[str, ...]) -> None:
    """Books at core 0026 with one company, the named plugin revisions and an older install record for each of
    `installed`."""
    drop_everything(engine)
    with engine.begin() as conn:
        for revision in ("0026", *branches):
            upgrade(conn, revision)
        conn.execute(text("INSERT INTO erpclaw_books VALUES (:m)"), {"m": OWNER_MARK})
        conn.execute(text("INSERT INTO books_identity VALUES (1, :id)"), {"id": str(uuid.uuid4())})
        conn.execute(text("INSERT INTO company (id, name, functional_currency, fiscal_year_start_month, created_at) "
                          "VALUES ('c1', 'Old Co', 'USD', 4, :now)"), {"now": NOW})
        conn.execute(text("INSERT INTO posting_chain_head (company_id, last_seq, last_hash) VALUES ('c1', 0, :g)"),
                     {"g": "0" * 64})
        for name in installed:
            conn.execute(text("INSERT INTO plugin_install (name, version, kind, installed_at, manifest_digest, "
                              "artifact_digest, after_core_revision, status) VALUES (:name, '0.0.0', "
                              "'business-module', :now, :d, :d, '0026', 'installed')"),
                         {"name": name, "now": NOW, "d": "0" * 64})


def _books_before_tax_read_their_documents(engine) -> None:
    """Books whose sales and purchases lack the columns tax's later migration reads (the invoice discount, the bill
    currency) and whose tax stands before that migration."""
    _old_books(engine, "sales_0004", "purchases_0001", "tax_0003", "sales_quotes@head",
               installed=("sales", "purchases", "sales_quotes", "tax"))


def _at_head(conn) -> None:
    held = br.classify(applied_revisions(conn)).plugins
    chains = br.chains()[1]
    for name in ("sales", "purchases", "tax"):
        assert held[name] == chains[name][0], name


@pytest.mark.postgres_only("migration history")
def test_update_keeps_tax_after_sales_and_purchases_beside_an_early_added_app(engine, runtime_login, added_on_tax):
    _books_before_tax_read_their_documents(engine)
    result = books_update.update(engine, make_url(runtime_login).username)
    assert result["updated"] is True
    with engine.connect() as conn:
        _at_head(conn)
    check_installed(engine)


@pytest.mark.postgres_only("migration history")
def test_restore_keeps_tax_after_sales_and_purchases_beside_an_early_added_app(
        engine, tmp_path, pg_new, added_on_tax):
    _books_before_tax_read_their_documents(engine)
    br.backup(engine, tmp_path / "b")
    target = pg_new()
    ru.restore(tmp_path / "b", target)
    restored = open_target(target)
    try:
        with restored.connect() as conn:
            _at_head(conn)
        check_installed(restored)
    finally:
        restored.dispose()


@pytest.mark.postgres_only("migration history")
def test_update_of_books_without_sales_and_purchases_still_runs(engine, runtime_login):
    """Books that lack the apps tax names: there is nothing of theirs to read, and the books update."""
    _old_books(engine, "tax_0003", installed=("tax",))
    result = books_update.update(engine, make_url(runtime_login).username)
    assert result["updated"] is True
    with engine.connect() as conn:
        assert br.classify(applied_revisions(conn)).plugins["tax"] == br.chains()[1]["tax"][0]
    check_installed(engine)


@pytest.mark.postgres_only("migration history")
def test_update_runs_apps_the_books_never_recorded_after_those_they_record(engine, runtime_login, monkeypatch):
    """Tax names sales and purchases, and these books never recorded either: tax's migrations run first."""
    _old_books(engine, "tax_0003", installed=("tax",))
    ran, run = [], migrate.upgrade_plugin
    monkeypatch.setattr(migrate, "upgrade_plugin", lambda conn, name: (ran.append(name), run(conn, name)))
    books_update.update(engine, make_url(runtime_login).username)
    assert ran[0] == "tax" and {"sales", "purchases"} <= set(ran[1:])


def _added_with_a_table(tmp_path, **over):
    """An added app, first by name, whose table has a key into tax's rates: its branch cannot run before tax's."""
    branch = tmp_path / "added_branch"
    branch.mkdir()
    (branch / f"{ADDED}_0001.py").write_text(ADDED_0001)
    table = Table(f"{ADDED}_note", metadata, Column("id", String(36), primary_key=True),
                  Column("tax_rate_id", String(36), ForeignKey("tax_rate.id")),
                  info={"owner": ADDED, "runtime": READ})
    return table, plug(ADDED, owned_tables=[table.name], migrations=branch, after_core_revision="0026", **over)


@pytest.fixture
def added_with_a_key_into_tax(tmp_path):
    table, app = _added_with_a_table(tmp_path, depends={"tax": ">=0.0.1"})
    yield app
    metadata.remove(table)
    _branch_ids.cache_clear()


@pytest.fixture
def added_that_names_tax(tmp_path, monkeypatch):
    """The same app naming tax in `migrates_after` alone, beside the loaded apps."""
    table, app = _added_with_a_table(tmp_path)
    app = replace(app, migrates_after=("tax",))
    _add(monkeypatch, app)
    _branch_ids.cache_clear()
    yield app
    metadata.remove(table)
    _branch_ids.cache_clear()


@pytest.mark.parametrize("restore", [ru.restore, bk.restore], ids=["upgrading restore", "engine restore"])
@pytest.mark.postgres_only("migration history")
def test_restore_makes_the_old_schema_in_the_order_of_the_apps_not_of_their_revision_names(
        engine, tmp_path, pg_new, monkeypatch, added_with_a_key_into_tax, restore):
    _add(monkeypatch, added_with_a_key_into_tax)
    _branch_ids.cache_clear()
    with engine.begin() as conn:
        install_into(conn, added_with_a_key_into_tax)
    br.backup(engine, tmp_path / "b")
    target = pg_new()
    restore(tmp_path / "b", target)
    restored = open_target(target)
    try:
        assert inspect(restored).has_table(f"{ADDED}_note")
    finally:
        restored.dispose()


@pytest.mark.parametrize("make", [create_own_books, lambda engine: create_company(engine, "New Co")],
                         ids=["own books", "a company"])
@pytest.mark.postgres_only("migration history")
def test_new_books_run_an_apps_migrations_after_the_apps_it_names(engine, added_that_names_tax, make):
    drop_everything(engine)
    make(engine)
    assert inspect(engine).has_table(f"{ADDED}_note")


def _after(name: str, *first: str, **over):
    return replace(plug(name, **over), migrates_after=tuple(first))


def _fill(*extra) -> Registry:
    registry = Registry()
    registry.fill([REGISTRY.plugins[n] for n in REGISTRY.order] + list(extra))
    return registry


@pytest.mark.parametrize("apps", [
    lambda: (_after("a_one", "b_two"), _after("b_two", "a_one")),
    lambda: (_after("a_one", "b_two"), plug("b_two", depends={"a_one": ">=1"})),
    lambda: (_after("a_one", "a_one"),),
], ids=["two lists", "a list and a dependency", "itself"])
def test_apps_that_wait_for_each_other_are_refused_at_the_start_in_plain_words(apps):
    with pytest.raises(PluginRefused) as refusal:
        _fill(*apps())
    message = str(refusal.value)
    assert "their migrations wait for each other" in message and "a_one -> " in message


@pytest.mark.parametrize("given", ["sales", (1,)], ids=["one text", "not names"])
def test_a_list_that_is_not_app_names_is_refused(given):
    with pytest.raises(PluginRefused, match="migrates_after is not a list of app names"):
        _fill(replace(plug("a_one"), migrates_after=given))


def test_an_app_that_passes_a_field_the_engine_lacks_stops_the_start():
    """What an engine from before a field does with an app that passes it."""
    entry = SimpleNamespace(name="later", dist=SimpleNamespace(name="erpclaw-tax"),
                            load=lambda: replace(plug("later"), a_later_field=()))
    with pytest.raises(PluginRefused, match="failed to load: TypeError.*a_later_field"):
        plugins._load_entry_point(entry)


def test_a_named_app_that_is_not_loaded_holds_nothing_back(monkeypatch):
    monkeypatch.setattr(REGISTRY, "plugins", {n: REGISTRY.plugins[n] for n in ("core", "tax")})
    monkeypatch.setattr(REGISTRY, "order", ["core", "tax"])
    assert plugins.migration_order(["tax", "core"]) == ["core", "tax"]


def test_the_list_decides_no_switch_on_or_off():
    tax = REGISTRY.plugins["tax"]
    assert tax.manifest.depends == {}
    assert set(tax.migrates_after) == {"sales", "purchases"}


def test_the_list_leaves_the_order_of_our_apps_as_it_was():
    assert plugins.migration_order(REGISTRY.order) == REGISTRY.order


def test_the_order_holds_through_an_app_that_is_not_among_those_asked_for(monkeypatch):
    _add(monkeypatch, _after("a_one", "a_two"))
    _add(monkeypatch, _after("a_two", "tax"))
    assert plugins.migration_order(["a_one", "sales"]) == ["sales", "a_one"]
