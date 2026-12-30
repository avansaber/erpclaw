"""Load a staged outside app beside the bundled apps and answer with plain card data.

The parent passes one JSON document on stdin naming the staged folder and the
signing record, and reads one JSON document from stdout: either the card data
or the refusal words. This process imports the candidate; the parent never
does. Nothing about the parent's books or keys reaches this process: it runs
with a settled environment and no inherited descriptors beyond its standard
three. The check command's child (`admission._check_child_main`) loads the
candidate with the same functions and holds no books address either: its one
open session is on a private copy whose login is closed before the load. It
writes no bytecode: the folders it imports from stay as they were signed.
"""
from __future__ import annotations

import configparser
import json
import os
import sys
from importlib.metadata import EntryPoint, entry_points
from pathlib import Path

from packaging.utils import canonicalize_name
from packaging.version import InvalidVersion, Version

from .admission import Approval, VerifiedFolder, files_digest
from .manifest import PUBLISHER, Manifest, build_record
from .plugins import (GROUP, Plugin, PluginRefused, _load_approved_folder, _load_entry_point, load_only,
                      never_write_bytecode)


def _bundled_entry_points():
    """The bundled apps' entry points, in the loader's discovery order."""
    bundled = build_record().bundled
    found = [ep for ep in entry_points(group=GROUP)
             if ep.dist is not None and canonicalize_name(ep.dist.name) in bundled]
    found.sort(key=lambda e: e.name)
    return found


def _staged_entry_point(folder: Path) -> tuple[str, str]:
    """The one app entry point named by the staged folder's distribution metadata."""
    infos = sorted(p for p in folder.iterdir() if p.is_dir() and p.name.endswith(".dist-info"))
    if len(infos) != 1:
        raise PluginRefused("The staged app folder does not hold one distribution.")
    entries = configparser.ConfigParser(interpolation=None, delimiters=("=",))
    entries.optionxform = str
    try:
        entries.read_string((infos[0] / "entry_points.txt").read_text(encoding="utf-8"))
    except (OSError, UnicodeError, configparser.Error):
        raise PluginRefused("The staged app folder's entry points cannot be read.") from None
    if GROUP not in entries or len(entries[GROUP]) != 1:
        raise PluginRefused("The staged app folder does not hold one app entry point.")
    return next(iter(entries[GROUP].items()))


def _unsigned(record: dict) -> bool:
    """Whether the record is of an app that is not signed: it says so and names no manifest digest. Every
    other record must name the digest, and an empty or missing one refuses."""
    return record.get("signed") is False and "manifest_digest" not in record


def _load_candidate(folder: Path, record: dict) -> Plugin:
    """The staged candidate, loaded as an entry point of the app group is loaded."""
    if files_digest(folder) != record["files_digest"]:
        raise PluginRefused("The staged app does not match the signing record.")
    name, target = _staged_entry_point(folder)
    if name != record["name"]:
        raise PluginRefused("The staged app entry point does not match the signing record.")
    module, _, _attr = target.partition(":")
    top = module.split(".")[0]
    if not (folder / top / "__init__.py").is_file():
        raise PluginRefused("The staged app entry point does not match the signing record.")
    folder_text = str(folder.resolve())
    if folder_text not in sys.path:
        sys.path.insert(0, folder_text)
    ep = EntryPoint(name=name, value=target, group=GROUP)
    try:
        plugin = ep.load()
    except Exception as e:  # noqa: BLE001 (a candidate that cannot load is refused, never skipped)
        raise PluginRefused(
            f"entry point {name} ({record['distribution']}) failed to load: {type(e).__name__}: {e}") from e
    if not isinstance(plugin, Plugin) or not isinstance(getattr(plugin, "manifest", None), Manifest):
        raise PluginRefused(f"entry point {name} ({record['distribution']}) is not a Plugin object with a manifest")
    if plugin.name == "core":
        raise PluginRefused("app core: uses the reserved name core. Rename the app.")
    if plugin.name != record["name"]:
        raise PluginRefused(f"entry point {name} loaded app {plugin.name}, not {record['name']}")
    if canonicalize_name(plugin.manifest.distribution) != canonicalize_name(record["distribution"]):
        raise PluginRefused(f"app {plugin.name}: manifest names distribution "
                            f"{plugin.manifest.distribution}, but the signing record names "
                            f"{record['distribution']}")
    try:
        same_version = Version(plugin.version) == Version(record["version"])
    except InvalidVersion:
        same_version = False
    if not same_version:
        raise PluginRefused(f"app {plugin.name}: manifest is version {plugin.version}, but the signing record "
                            f"names version {record['version']}")
    if not _unsigned(record) and plugin.manifest.digest() != record["manifest_digest"]:
        raise PluginRefused(f"app {plugin.name}: its manifest does not match the digest the signing record names")
    if plugin.manifest.publisher == PUBLISHER:
        raise PluginRefused(f"app {plugin.name}: publisher {PUBLISHER!r} is ours; only our bundled apps carry "
                            "our publisher.")
    package = Path(sys.modules[top].__file__).parent
    # As for an approved folder: the digest of every file of the signed app.
    plugin.artifact_digest = record["files_digest"]
    versions = package / "migrations" / "versions"
    plugin.migrations = versions if versions.is_dir() else None
    return plugin


def _load_approved(entry: dict) -> Plugin:
    """One approved app the parent checked as data, loaded as a start loads it."""
    approval = Approval(entry["distribution"], entry["name"], entry["version"], entry["manifest_digest"],
                        entry["files_digest"], entry["signature_id"], "", None, "")
    verified = VerifiedFolder(entry["distribution"], entry["name"], entry["version"], entry["files_digest"],
                              entry["target"], None, entry["signature_id"], entry["key_id"])
    return _load_approved_folder(Path(entry["folder"]), approval, verified)


def load_candidate_set(request: dict) -> Plugin:
    """Fill this process's registry with the bundled apps, the approved apps and the staged candidate that
    `admission.candidate_request` names, and return the candidate. It imports the candidate, so it runs only
    in a child process: the manifest check's, and one that tries the candidate on a copy of the books.
    The installed apps load first, so a clash is the candidate's to answer for."""
    never_write_bytecode()
    bundled = [_load_entry_point(ep) for ep in _bundled_entry_points()]
    approved = [_load_approved(entry) for entry in request["approved"]]
    candidate = _load_candidate(Path(request["staging"]), request["record"])
    return load_only([*bundled, *approved, candidate]).plugins[candidate.name]


def _card(plugin: Plugin) -> dict:
    """The plain card data of a loaded app: its own words and its manifest's declarations."""
    m = plugin.manifest
    return {
        "name": plugin.name, "title": plugin.title, "version": plugin.version,
        "adds": plugin.adds, "sends": plugin.sends, "publisher": m.publisher,
        "distribution": m.distribution, "network_hosts": list(m.capabilities.network),
        "key_names": list(m.key_names), "slots": list(m.slots), "setup_action": m.setup_action,
        "tier": m.tier, "person_host": m.person_host, "key_header": m.key_header,
        "planned_areas": list(m.planned_areas),
    }


def _quiet_stdout():
    """Send this process's standard output to the null device until restored; returns the real stdout."""
    real_stdout = sys.stdout
    sys.stdout = open(os.devnull, "w", encoding="utf-8")
    return real_stdout


def _restore_stdout(real_stdout) -> None:
    sink = sys.stdout
    sys.stdout = real_stdout
    sink.close()


def main() -> int:
    """Read the request, load the candidate with the bundled apps, and write the one reply."""
    try:
        request = json.loads(sys.stdin.read())
        version = request["record"]["version"]
    except Exception:  # noqa: BLE001 (a request that cannot be read gets a refusal, never silence)
        sys.stdout.write(json.dumps({"ok": False, "refusal": "The app check request cannot be read."}) + "\n")
        sys.stdout.flush()
        return 0
    reply = None
    saved = _quiet_stdout()
    try:
        plugin = load_candidate_set(request)
        card = _card(plugin)
        card["version"] = version  # the signed record's spelling of the same version
        if _unsigned(request["record"]):  # no signing record names it, so the approval takes the one found here
            card["manifest_digest"] = plugin.manifest.digest()
        reply = {"ok": True, "card": card}
    except PluginRefused as e:
        reply = {"ok": False, "refusal": str(e)}
    except Exception as e:  # noqa: BLE001 (every load failure answers in words, never a bare exit)
        reply = {"ok": False, "refusal": str(e) or type(e).__name__}
    finally:
        _restore_stdout(saved)
    sys.stdout.write(json.dumps(reply) + "\n")
    sys.stdout.flush()
    return 0


if __name__ == "__main__":
    sys.exit(main())
