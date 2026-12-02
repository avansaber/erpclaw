"""A recorded plugin's account roles are written into account_role with the plugin as owner: the install writes
them, rows it already owns are left alone, and a role another plugin owns refuses. Core's declared roles equal the
rows owned by core."""
from __future__ import annotations

import pytest
from sqlalchemy import Column, String, Table, select

import service_plugins as sp  # tests/ is on the path (pytest rootdir)
from erpclaw_core import models as m
from erpclaw_core import plugins as plugins_mod
from erpclaw_core.common import Refusal
from erpclaw_core.db import metadata
from erpclaw_core.declarations import RoleDecl
from erpclaw_core.plugins import REGISTRY, Plugin, install_record

OLDER_SIX = ("receivable", "payable", "bank", "rounding", "retained_earnings", "income")


@pytest.fixture(autouse=True)
def _loaded_registry():
    plugins_mod.load_plugins()


@pytest.fixture
def role_table(engine):
    """The account_role table in the test books: the migration's when the schema has it, else a test copy with
    the same columns, removed afterwards."""
    table = metadata.tables.get("account_role")
    created = table is None
    if created:
        table = Table(
            "account_role", metadata, Column("name", String(40), primary_key=True),
            Column("root_type", String(10), nullable=True), Column("normal_side", String(6), nullable=True),
            Column("owner", String(60), nullable=False))
    table.create(engine, checkfirst=True)
    yield table
    if created:
        table.drop(engine)
        metadata.remove(table)


def _seed_core(conn, table) -> None:
    """The seed rows owned by core, where missing: the older six, then the fixed roles."""
    have = set(conn.execute(select(table.c.name)).scalars())
    want = [(n, None, None) for n in OLDER_SIX]
    want += [(n, root, side) for n, (root, side) in m.ROLE_SIDES.items()]
    for name, root, side in want:
        if name not in have:
            conn.execute(table.insert().values(name=name, root_type=root, normal_side=side, owner="core"))


def _planted_roles(*roles: RoleDecl) -> Plugin:
    return Plugin(manifest=sp.manifest(sp.CONSUMER, contracts={c.name: c.effect for c in sp.CONSUMER_CONTRACTS},
                                       account_roles=list(roles)),
                  kind="business-module", contracts=list(sp.CONSUMER_CONTRACTS), artifact_digest="0" * 64)


def test_core_declares_the_older_six_open_and_every_fixed_role():
    declared = REGISTRY.plugins["core"].manifest.account_roles
    assert [r.name for r in declared if r.root is None] == list(OLDER_SIX)
    assert all(r.side is None for r in declared if r.root is None)
    assert [(r.name, r.root, r.side) for r in declared if r.root is not None] == [
        (n, root, side) for n, (root, side) in m.ROLE_SIDES.items()]


def test_core_roles_equal_the_rows_owned_by_core(engine, role_table):
    with engine.begin() as conn:
        _seed_core(conn, role_table)
        rows = conn.execute(select(role_table).where(role_table.c.owner == "core")).mappings().all()
    declared = {(r.name, r.root, r.side) for r in REGISTRY.plugins["core"].manifest.account_roles}
    assert {(r["name"], r["root_type"], r["normal_side"]) for r in rows} == declared


def test_install_writes_a_planted_plugins_roles_with_its_owner(engine, role_table):
    planted = _planted_roles(RoleDecl(name="planted_bare"),
                             RoleDecl(name="planted_fixed", root="asset", side="debit"))
    with engine.begin() as conn:
        install_record(conn, planted)
    with engine.connect() as conn:
        rows = conn.execute(select(role_table).where(
            role_table.c.owner == sp.CONSUMER).order_by(role_table.c.name)).mappings().all()
    assert [(r["name"], r["root_type"], r["normal_side"]) for r in rows] == [
        ("planted_bare", None, None), ("planted_fixed", "asset", "debit")]


def test_a_role_owned_by_another_plugin_refuses(engine, role_table):
    with engine.begin() as conn:
        conn.execute(role_table.insert().values(name="taken_role", root_type=None, normal_side=None,
                                                owner="core"))
    with engine.begin() as conn:
        with pytest.raises(Refusal) as caught:
            install_record(conn, _planted_roles(RoleDecl(name="taken_role")))
    assert caught.value.code == "account_role_owned"
    assert "taken_role" in str(caught.value) and "core" in str(caught.value)


def test_rows_a_plugin_already_owns_are_left_alone(engine, role_table):
    planted = _planted_roles(RoleDecl(name="planted_kept"))
    with engine.begin() as conn:
        install_record(conn, planted)
        conn.execute(m.plugin_install.delete().where(m.plugin_install.c.name == sp.CONSUMER))
        install_record(conn, planted)  # its role row is still there, under its own name
        rows = conn.execute(select(role_table).where(role_table.c.name == "planted_kept")).mappings().all()
    assert len(rows) == 1 and rows[0]["owner"] == sp.CONSUMER
