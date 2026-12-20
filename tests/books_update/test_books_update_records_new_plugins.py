"""The books update records the engine's new plugins, switched off.

Books brought up with `erpclaw-books-update` never got the plugins of the
newer engine: the tool list offers `switch_on_plugin` for every plugin that
is not enabled, but the card and `list_plugins` read recorded plugins only,
so the card refuses with `plugin_unknown` and the owner has no way forward.
The update now records every loaded plugin the books never recorded (except
a mail sender that sends for real, which stays the owner's choice),
switched off, with its branch at head; a card can switch one on afterwards.
"""
from __future__ import annotations

import pytest
from sqlalchemy import Column, String, Table, inspect, select, text
from sqlalchemy.engine import make_url

from erpclaw_core import books_update, door
from erpclaw_core import models as m
from erpclaw_core.db import READ, metadata
from erpclaw_core.plugins import REGISTRY, _branch_ids, check_installed
from test_plugins import plug
from tests.support.own_books import engine  # noqa: F401  (updates run on a copy of file books)

EXTRA_0001 = '''"""extra base"""
from alembic import op
import sqlalchemy as sa

revision = 'extra_0001'
down_revision = None
branch_labels = ('extra',)
depends_on = None
creates = ('extra_thing',)


def upgrade() -> None:
    op.create_table('extra_thing', sa.Column('id', sa.String(length=36), nullable=False),
                    sa.PrimaryKeyConstraint('id'))


def downgrade() -> None:
    raise NotImplementedError
'''


@pytest.fixture
def extra_unrecorded(engine, tmp_path, monkeypatch):
    """A plugin of the (newer) engine the books never recorded: its branch on
    disk, its tables and record missing, as for books from before the plugin."""
    branch = tmp_path / "extra_branch"
    branch.mkdir()
    (branch / "extra_0001.py").write_text(EXTRA_0001)
    table = Table("extra_thing", metadata, Column("id", String(36), primary_key=True),
                  info={"owner": "extra", "runtime": READ})
    p = plug("extra", owned_tables=["extra_thing"], migrations=branch, after_core_revision="0004")
    monkeypatch.setitem(REGISTRY.plugins, "extra", p)
    monkeypatch.setattr(REGISTRY, "order", REGISTRY.order + ["extra"])
    _branch_ids.cache_clear()
    yield p
    metadata.remove(table)
    _branch_ids.cache_clear()


def _installs(engine) -> dict:
    with engine.connect() as conn:
        return {r["name"]: dict(r) for r in conn.execute(select(m.plugin_install)).mappings()}


def test_update_records_a_missing_plugin_switched_off(engine, runtime_login, extra_unrecorded):
    role = make_url(runtime_login).username
    assert "extra" not in _installs(engine)
    result = books_update.update(engine, role)
    assert result["updated"] is True
    assert result["plugins"]["extra"] == [None, "extra_0001"]
    rows = _installs(engine)
    assert rows["extra"]["status"] == "disabled"
    p = REGISTRY.plugins["extra"]
    assert (rows["extra"]["version"], rows["extra"]["manifest_digest"],
            rows["extra"]["artifact_digest"], rows["extra"]["after_core_revision"]) == (
        p.version, p.manifest.digest(), p.artifact_digest, p.manifest.after_core_revision)
    with engine.connect() as conn:
        versions = set(conn.execute(text("SELECT version_num FROM alembic_version")).scalars())
    assert "extra_0001" in versions
    assert "extra_thing" in inspect(engine).get_table_names()
    check_installed(engine)
    owner = door.person(engine)
    card = door.act(engine, "switch_on_plugin", {"plugin": "extra"}, owner)
    assert card["kind"] == "card", card
    posted = door.approve(engine, card["card_id"], card["digest"], owner)
    assert posted["kind"] == "posted", posted
    assert _installs(engine)["extra"]["status"] == "installed"


def test_update_leaves_a_real_mail_sender_unrecorded(engine, runtime_login):
    """A mail connector that sends for real is the owner's choice, installed
    by them: the company install leaves it unrecorded, and so does the update,
    so demo books (which miss only email) stay up to date."""
    role = make_url(runtime_login).username
    assert "email" not in _installs(engine)
    assert books_update.update(engine, role) == {"updated": False}
    assert "email" not in _installs(engine)
