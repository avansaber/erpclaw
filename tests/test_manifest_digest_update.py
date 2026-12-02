"""Books recorded with older manifest digests are refused with the books-update text and open after
`erpclaw-books-update` brings their records up to the running engine."""
from __future__ import annotations

import pytest
from sqlalchemy import select
from sqlalchemy.engine import make_url

from erpclaw_core import books_update, migrate, models as m
from erpclaw_core.plugins import REGISTRY, BooksRefused, check_installed


def _role(runtime_login: str) -> str:
    return make_url(runtime_login).username


def test_older_digests_are_refused_then_updated(engine, runtime_login):
    with engine.begin() as conn:
        conn.execute(m.plugin_install.update().where(m.plugin_install.c.name == "sales").values(
            manifest_digest="0" * 64))
    with pytest.raises(BooksRefused) as caught:
        check_installed(engine)
    assert "Run `erpclaw-books-update` as the owner to update these books." in str(caught.value)
    head = migrate.core_head()
    result = books_update.update(engine, _role(runtime_login))
    assert result["updated"] is True
    assert result["core"] == [head, head]
    check_installed(engine)
    with engine.connect() as conn:
        row = conn.execute(select(m.plugin_install).where(
            m.plugin_install.c.name == "sales")).mappings().one()
    sales = REGISTRY.plugins["sales"]
    assert (row["version"], row["manifest_digest"], row["artifact_digest"],
            row["after_core_revision"]) == (sales.version, sales.manifest.digest(), sales.artifact_digest,
                                            sales.manifest.after_core_revision)
