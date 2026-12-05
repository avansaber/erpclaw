"""Shared setup for the payments tables tests: the four tables on the metadata and
their branch upgrade on a connection. Nothing here imports the payments
package at module load, so collecting the suite never registers its tables;
each test module ensures them for its own run and drops them afterwards.
"""
from __future__ import annotations

from pathlib import Path

TABLES = ("pay_setting", "pay_link", "pay_provider_state", "pay_finding")


def versions_dir() -> Path:
    import erpclaw_payments

    return Path(erpclaw_payments.__file__).parent / "migrations" / "versions"


def ensure_tables() -> None:
    """The four tables on the metadata, re-registered when a prior module dropped them."""
    import importlib
    import sys

    from erpclaw_core.db import metadata

    if all(name in metadata.tables for name in TABLES):
        return
    for name in TABLES:
        if name in metadata.tables:
            metadata.remove(metadata.tables[name])
    if "erpclaw_payments.tables" in sys.modules:
        importlib.reload(sys.modules["erpclaw_payments.tables"])
    else:
        import erpclaw_payments.tables  # noqa: F401


def drop_tables() -> None:
    """Drop the four tables unless the plugin is loaded (its tables then stay)."""
    from erpclaw_core.db import metadata
    from erpclaw_core.plugins import REGISTRY

    if "payments" in REGISTRY.plugins:
        return
    for name in TABLES:
        if name in metadata.tables:
            metadata.remove(metadata.tables[name])


def upgrade_payments(conn) -> None:
    """The payments branch to its head on the caller's transaction."""
    from alembic import command

    from erpclaw_core.migrate import CORE_VERSIONS, config
    from erpclaw_core.plugins import REGISTRY, load_plugins

    load_plugins()
    locations = [CORE_VERSIONS]
    locations += [p.migrations for p in REGISTRY.plugins.values() if p.migrations]
    ours = versions_dir()
    if ours.resolve() not in [p.resolve() for p in locations]:
        locations.append(ours)
    command.upgrade(config(conn, locations=locations), "payments@head")
