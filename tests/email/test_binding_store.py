"""Sender binding through the store, with old files and machines without a store."""
from __future__ import annotations

import ast
from collections import Counter
from pathlib import Path
from unittest.mock import Mock

import pytest

from erpclaw_core import secrets
from erpclaw_email import MANIFEST, PLUGIN, smtp
from erpclaw_email_folder import PLUGIN as FOLDER_PLUGIN
from erpclaw_plugin_kit import check_imports
from erpclaw_plugin_kit.target import Target

from test_mail_store_binding import (
    KEY_ITEM, _MemoryStore, _binding_file, _binding_item, _cid, _env, _key_file,
    _password, _save, _send, email_on, wire,  # noqa: F401
)


def test_saved_sender_binding_uses_the_published_store(email_on, wire, monkeypatch):
    company_id = _cid(email_on)
    monkeypatch.setenv(_env(company_id), _password())
    store = _MemoryStore()
    monkeypatch.setattr(secrets, "_platform_store", lambda **kw: store)
    published = Mock(wraps=secrets.binding_store)
    monkeypatch.setattr(secrets, "binding_store", published)

    _save(email_on)
    assert set(store.items) == {KEY_ITEM, _binding_item(company_id)}
    assert not _key_file().exists() and not _binding_file(company_id).exists()
    assert _send(email_on, company_id).kind == "accepted"
    assert len(wire[-1].auth_calls) == 1
    assert published.call_count >= 2


def test_sender_binding_files_work_then_migrate_to_the_store(email_on, wire, monkeypatch):
    company_id = _cid(email_on)
    monkeypatch.setenv(_env(company_id), _password())
    monkeypatch.setattr(secrets, "_platform_store", lambda **kw: secrets._UnavailableStore())

    _save(email_on)
    assert _send(email_on, company_id).kind == "accepted"
    old_items = {
        KEY_ITEM: _key_file().read_text(encoding="ascii"),
        _binding_item(company_id): _binding_file(company_id).read_text(encoding="utf-8"),
    }
    store = _MemoryStore()
    monkeypatch.setattr(secrets, "_platform_store", lambda **kw: store)
    assert _send(email_on, company_id).kind == "accepted"
    assert store.items == old_items
    assert not _key_file().exists() and not _binding_file(company_id).exists()


def test_email_declares_the_sender_binding_paths():
    assert set(MANIFEST.capabilities.files) == {"smtp_password_binding", "smtp_password_binding.key"}


def test_the_sender_opens_no_store_outside_an_email_callback(monkeypatch):
    store = _MemoryStore()
    monkeypatch.setattr(secrets, "_platform_store", lambda **kw: store)
    with pytest.raises(smtp._BindingUnusable):
        smtp._usable_store()
    assert store.items == {}


# The password reader for labelled accounts is the one core name the mail app uses
# that the plugin contract does not list.
_UNLISTED = Counter({("smtp.py", "unlisted core name erpclaw_core.secrets.read_secret"): 1})


@pytest.mark.parametrize("plugin", [PLUGIN, FOLDER_PLUGIN], ids=lambda plugin: plugin.name)
def test_mail_sources_use_published_helpers(plugin):
    package = Path(__file__).resolve().parents[2] / "plugins" / plugin.manifest.distribution
    package = package / "src" / f"erpclaw_{plugin.name}"
    found = Counter()
    for line in check_imports.run(Target(plugin, package=package), None):
        path, _, problem = line.split(":", 2)
        found[path, problem.strip()] += 1
    for source in sorted(package.rglob("*.py")):
        for node in ast.walk(ast.parse(source.read_text(encoding="utf-8"))):
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name == "_token":
                found[source.name, f"local {node.name}"] += 1
    allowed = _UNLISTED if plugin.name == "email" else Counter()
    assert not found - allowed, sorted((found - allowed).elements())
