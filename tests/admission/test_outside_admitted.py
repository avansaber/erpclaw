"""A signed outside app runs in the direct download and nowhere else.

The same signed approval that loads outside the Store build is refused in
the Store build, an unsigned candidate is refused on real books, and the
common declaration rules hold for apps of another publisher: no default
tier, no name or title like another loaded app's, and no switch-on in new
books.
"""

from __future__ import annotations

import sys

import pytest
from sqlalchemy import select

from approved import engine_url, loading, plant_approval, plant_folder
from erpclaw_core import models as m, plugins
from erpclaw_core.plugins import PluginRefused, Registry
from test_plugins import plug

from wheels import NAME


def _fake_outside(name="extra_out", *, tier="optional", title="Extra out", publisher="Example Author"):
    p = plug(name, publisher=publisher, distribution=f"example-{name}", tier=tier)
    p.artifact_digest = "a" * 64
    p.title = title
    return p


def test_a_signed_approved_app_loads_in_the_direct_download(engine, tmp_path, monkeypatch):
    root, _folder, fields, _p, _s, _sig = plant_folder(tmp_path, monkeypatch)
    plant_approval(engine, fields)
    with loading(monkeypatch, root, engine_url(engine)) as registry:
        assert NAME in registry.plugins
        assert registry.plugins[NAME].manifest.publisher == "Example Author"
        assert plugins.signed_maker(NAME) == "Renée & Co."
    assert NAME not in sys.modules


def test_the_store_build_loads_no_outside_app(engine, tmp_path, monkeypatch):
    """The signed approval that passes in the direct download is refused in
    the Store build, naming the app, before any import."""
    root, _folder, fields, _p, _s, _sig = plant_folder(tmp_path, monkeypatch)
    plant_approval(engine, fields)
    with pytest.raises(PluginRefused) as raised:
        with loading(monkeypatch, root, engine_url(engine), store=True):
            pass
    words = str(raised.value)
    assert NAME in words
    assert "the Store build runs only its bundled apps" in words
    assert NAME not in sys.modules


def test_an_unsigned_app_is_refused_on_real_books(engine, tmp_path, monkeypatch, other_database):
    """An unsigned candidate with no signature is refused on books with no
    test or demo mark, and never imported."""
    from erpclaw_core.db import make_engine
    from erpclaw_core.setup import create_own_books

    root, _folder, fields, _p, _s, _sig = plant_folder(tmp_path, monkeypatch, unsigned=True)
    monkeypatch.setenv("ERPCLAW_APPROVED_APPS", str(root))
    fresh_engine = make_engine(other_database)
    try:
        create_own_books(fresh_engine)
        plant_approval(fresh_engine, fields)
        with pytest.raises(PluginRefused, match=NAME):
            with loading(monkeypatch, root, engine_url(fresh_engine)):
                pass
    finally:
        fresh_engine.dispose()
    assert NAME not in sys.modules


def test_an_outside_default_tier_is_refused():
    """Tier default belongs to our own apps; another publisher's app that
    declares it is refused with the loader's words."""
    bundled = [plugins.REGISTRY.plugins[n] for n in plugins.REGISTRY.order]
    with pytest.raises(PluginRefused, match='tier "default"'):
        Registry().fill(bundled + [_fake_outside(tier="default")])


def test_an_outside_title_like_another_apps_is_refused():
    """Case and spacing set aside, an outside app's title or name may not
    match another loaded app's title or name."""
    bundled = [plugins.REGISTRY.plugins[n] for n in plugins.REGISTRY.order]
    sales_title = plugins.REGISTRY.plugins["sales"].title
    spaced = "  " + sales_title.upper().replace(" ", "  ") + " "
    with pytest.raises(PluginRefused, match="extra_out"):
        Registry().fill(bundled + [_fake_outside(title=spaced)])
    import re

    from erpclaw_core.declarations import NAME as _NAME_RE

    candidate = next(
        ("".join(p.title.split()).casefold() for p in plugins.REGISTRY.plugins.values()
         if p.title and re.fullmatch(_NAME_RE, "".join(p.title.split()).casefold())
         and "".join(p.title.split()).casefold() not in plugins.REGISTRY.plugins),
        None)
    assert candidate, "a bundled title that squashes to a plugin name"
    with pytest.raises(PluginRefused, match=candidate):
        Registry().fill(bundled + [_fake_outside(name=candidate, title="Something else")])


def test_the_from_line_names_maker_and_reviewer(engine, monkeypatch):
    """For a verified outside app the From line names the signing statement's
    maker and the review; the bundled From line is unchanged."""
    from erpclaw_core import approvals

    p_name = "tip_jar_out"
    p = _fake_outside(name=p_name, title="Tip jar out", publisher="Manifest Publisher")
    monkeypatch.setitem(plugins.REGISTRY.plugins, p_name, p)
    monkeypatch.setattr(plugins.REGISTRY, "order", plugins.REGISTRY.order + [p_name])
    with engine.begin() as conn:
        plugins.record_disabled(conn, p)
    makers = dict(getattr(plugins, "_makers", {}))
    makers[p_name] = "Signed Maker"
    monkeypatch.setattr(plugins, "_makers", makers, raising=False)
    card = approvals.propose(engine, plugins.REGISTRY.contracts["switch_on_plugin"], {"plugin": p_name})
    assert card.status == "card", (card.status, card.text)
    shown = str(card.card)
    assert "Signed Maker" in shown
    assert "Manifest Publisher" not in shown
    assert "reviewed by AvanSaber" in shown

    with engine.connect() as conn:
        off = {r["name"]: dict(r) for r in conn.execute(select(m.plugin_install)).mappings()}
    bundled_off = next(n for n in plugins.REGISTRY.order
                       if n != "core" and n in off and off[n]["status"] != "installed"
                       and plugins.REGISTRY.plugins[n].manifest.publisher == "AvanSaber Inc")
    sales_card = approvals.propose(engine, plugins.REGISTRY.contracts["switch_on_plugin"],
                                   {"plugin": bundled_off})
    assert sales_card.status == "card", (sales_card.status, sales_card.text)
    shown_sales = str(sales_card.card)
    assert "reviewed by AvanSaber" not in shown_sales
    assert "AvanSaber Inc" in shown_sales


def test_new_books_switch_on_no_app_of_another_publisher(engine, monkeypatch, other_database):
    """Both new-books recorders record another publisher's app switched off,
    even when it reaches them: the second check behind the load rule."""
    from erpclaw_core import setup as setup_mod
    from erpclaw_core.db import make_engine

    p = _fake_outside(name="extra_out", tier="default", title="Extra out")
    monkeypatch.setitem(plugins.REGISTRY.plugins, "extra_out", p)
    monkeypatch.setattr(plugins.REGISTRY, "order", plugins.REGISTRY.order + ["extra_out"])
    fresh = make_engine(other_database)
    try:
        setup_mod.create_own_books(fresh)
        with fresh.connect() as conn:
            row = conn.execute(select(m.plugin_install).where(
                m.plugin_install.c.name == "extra_out")).mappings().one()
        assert row["status"] == "disabled"
    finally:
        fresh.dispose()

    p2 = _fake_outside(name="extra_out_3", tier="default", title="Extra three")
    monkeypatch.setitem(plugins.REGISTRY.plugins, "extra_out_3", p2)
    monkeypatch.setattr(plugins.REGISTRY, "order", plugins.REGISTRY.order + ["extra_out_3"])
    with engine.begin() as conn:
        setup_mod._record_all_plugins(conn)
        row = conn.execute(select(m.plugin_install).where(
            m.plugin_install.c.name == "extra_out_3")).mappings().one()
    assert row["status"] == "disabled"
