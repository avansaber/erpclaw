"""The switch check reads a connector's person host from the books, for the field on its switch-on card."""
from __future__ import annotations

from erpclaw_plugin_kit import check_switch

from erpclaw_core import models as m
from erpclaw_core.plugins import load_plugins


def test_the_switch_check_takes_the_host_the_books_record(engine):
    load_plugins()
    assert check_switch.recorded_host(engine, "shop_link") is None
    assert check_switch.card_fields(engine, "shop_link") == {"plugin": "shop_link", "host": check_switch.HOST_EXAMPLE}
    with engine.begin() as conn:
        changed = conn.execute(m.plugin_install.update().where(m.plugin_install.c.name == "shop_link")
                               .values(person_host="shop.acme.test"))
        assert changed.rowcount == 1
    assert check_switch.recorded_host(engine, "shop_link") == "shop.acme.test"
    assert check_switch.card_fields(engine, "shop_link") == {"plugin": "shop_link", "host": "shop.acme.test"}
    assert check_switch.recorded_host(engine, "no_such_app") is None
