"""Our apps, and an app of another publisher that sends mail, use only published names of core's outbox."""
from __future__ import annotations

import importlib
from pathlib import Path

import pytest
from sqlalchemy.exc import NoResultFound

from erpclaw_core import outbox, setup
from erpclaw_core.common import new_id
from erpclaw_core.plugins import Plugin
from erpclaw_plugin_kit import check_imports
from erpclaw_plugin_kit.target import Target

from conftest import drop_everything, empty_books
from service_plugins import manifest

ROOT = Path(__file__).resolve().parents[1]


def _findings(plugin: Plugin, package: Path) -> list[str]:
    return check_imports.run(Target(plugin, package=package), None)


def test_no_app_uses_an_unpublished_outbox_name():
    """Every app's source passes the kit's import check for the outbox."""
    found, checked = [], []
    for folder in sorted((ROOT / "plugins").iterdir()):
        if not (folder / "pyproject.toml").is_file():
            continue
        module = importlib.import_module(folder.name.replace("-", "_"))
        checked.append(folder.name)
        found += [f"{folder.name}/{line}"
                  for line in _findings(module.PLUGIN, Path(module.__file__).parent)
                  if "erpclaw_core.outbox." in line]
    assert {"erpclaw-purchases", "erpclaw-sales"} <= set(checked)
    assert not found, found


def test_an_app_that_sends_mail_may_tell_what_will_not_be_sent(tmp_path):
    """An outside app may ask before and after queueing whether a mail goes out, and word the way on."""
    app = Plugin(manifest("sample"), "business-module")
    (tmp_path / "mail.py").write_text(
        "from erpclaw_core import outbox\n"
        "outbox.never_sent\n"
        "outbox.way_to_email\n"
        "outbox.not_sent_reason\n", encoding="utf-8")
    assert _findings(app, tmp_path) == []
    (tmp_path / "mail.py").write_text("from erpclaw_core.outbox import deliver_pending\n", encoding="utf-8")
    problems = _findings(app, tmp_path)
    assert len(problems) == 1 and "erpclaw_core.outbox.deliver_pending" in problems[0]


def test_the_reason_of_an_id_with_no_message_is_an_error():
    """None says that a mail goes out, so an id that names no message is not answered with it."""
    engine = empty_books()
    try:
        setup.create_own_books(engine)
        with engine.connect() as conn, pytest.raises(NoResultFound):
            outbox.not_sent_reason(conn, new_id())
    finally:
        drop_everything(engine)
        engine.dispose()
