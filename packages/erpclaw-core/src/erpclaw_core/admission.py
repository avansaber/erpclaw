"""Read a reviewed outside app wheel as data before making a private staging folder."""
from __future__ import annotations

import ast
import configparser
import hashlib
import json
import os
import re
import shutil
import signal
import stat
import struct
import subprocess
import sys
import tempfile
import threading
import time
import unicodedata
import uuid
import zipfile
import zlib
from contextlib import contextmanager
from dataclasses import asdict, dataclass, replace
from email import policy
from email.message import EmailMessage
from email.parser import Parser
from importlib import metadata
from io import BytesIO
from os.path import samestat
from pathlib import Path, PurePosixPath, PureWindowsPath
from platform import python_version
from types import MappingProxyType
from typing import Iterator, Mapping

from packaging.markers import UndefinedComparison
from packaging.requirements import InvalidRequirement, Requirement
from packaging.specifiers import InvalidSpecifier, SpecifierSet
from packaging.tags import parse_tag, sys_tags
from packaging.utils import canonicalize_name
from packaging.version import InvalidVersion, Version

from .app_signature import SignatureRefused, SigningStatement, signature_id, signing_keys, verify_signature
from .declarations import NAME
from .manifest import PUBLISHER, BuildRecordBad, Manifest, build_record
from .plugins import GROUP, Plugin
from .release_hygiene import file_hygiene_issue

MAX_WHEEL_BYTES = 32 * 1024 * 1024
MAX_WHEEL_FILES = 2048
_WINDOWS_REPARSE_POINT = 0x400
_ZIP_LOCAL_HEADER = struct.Struct("<26xHH")  # Fixed fields, then filename and extra-field lengths.
_ZIP_DIRECTORY_HEADER = struct.Struct("<4s24xHHH12x")  # Signature and filename, extra-field, comment lengths.


# Runtime distribution versions from the release lock, including its platform-specific dependencies.
# Kept in core so an installed wheel also has the inventory. The admission tests compare it with uv.lock.
_RELEASE_VERSIONS = {
    "alembic": "1.20.1",
    "annotated-types": "0.8.0",
    "anyio": "4.16.0",
    "attrs": "26.1.0",
    "beautifulsoup4": "4.15.0",
    "cffi": "2.1.1",
    "click": "8.5.1",
    "cryptography": "50.0.2",
    "erpclaw-approvals": "0.0.1",
    "erpclaw-bank": "0.0.1",
    "erpclaw-bank-feeds": "0.0.1",
    "erpclaw-books-server": "0.0.1",
    "erpclaw-budgets": "0.0.2",
    "erpclaw-chart": "0.0.1",
    "erpclaw-core": "0.0.2",
    "erpclaw-crm": "0.0.1",
    "erpclaw-currency": "0.0.1",
    "erpclaw-email": "0.0.1",
    "erpclaw-email-folder": "0.0.1",
    "erpclaw-exchange-rates": "0.0.1",
    "erpclaw-expenses": "0.0.1",
    "erpclaw-export": "0.0.1",
    "erpclaw-fixed-assets": "0.0.2",
    "erpclaw-journal": "0.0.1",
    "erpclaw-ledger-link": "0.0.1",
    "erpclaw-maintenance": "0.0.1",
    "erpclaw-manufacturing": "0.0.2",
    "erpclaw-move-in": "0.0.1",
    "erpclaw-payments": "0.0.1",
    "erpclaw-payroll-import": "0.0.3",
    "erpclaw-plugin-kit": "0.0.1",
    "erpclaw-pos": "0.0.2",
    "erpclaw-projects": "0.0.2",
    "erpclaw-purchases": "0.0.1",
    "erpclaw-quality": "0.0.1",
    "erpclaw-reports": "0.0.1",
    "erpclaw-sales": "0.0.6",
    "erpclaw-sales-documents": "0.0.1",
    "erpclaw-sales-quotes": "0.0.1",
    "erpclaw-shop-link": "0.0.1",
    "erpclaw-stock": "0.1.5",
    "erpclaw-tax": "0.0.1",
    "erpclaw-transactions": "0.0.1",
    "erpclaw-transfer": "0.0.1",
    "erpclaw-usa": "0.0.1",
    "erpclaw-warehouse": "0.0.1",
    "erpclaw-year-end": "0.0.1",
    "fonttools": "4.68.0",
    "fpdf2": "2.9.0",
    "h11": "0.16.0",
    "httpcore2": "2.16.2",
    "httpx2": "2.16.2",
    "httpx2-jsfetch": "1.0",
    "idna": "3.20",
    "jsonschema": "4.26.0",
    "jsonschema-specifications": "2025.9.1",
    "lxml": "6.1.3",
    "mako": "1.4.3",
    "markupsafe": "3.0.4",
    "mcp": "2.3.0",
    "mcp-types": "2.3.0",
    "ofxparse": "0.21",
    "opentelemetry-api": "1.45.2",
    "packaging": "26.3",
    "pillow": "13.0.0",
    "psycopg": "3.3.6",
    "psycopg-binary": "3.3.6",
    "pycparser": "3.12",
    "pydantic": "2.14.1",
    "pydantic-core": "2.50.1",
    "pyjwt": "2.15.1",
    "python-multipart": "0.0.34",
    "python-stdnum": "2.2",
    "pywin32": "312",
    "referencing": "0.37.0",
    "rpds-py": "2026.9.1",
    "six": "1.17.0",
    "soupsieve": "4.1.1",
    "sqlalchemy": "2.1.6",
    "sse-starlette": "3.7.0",
    "starlette": "1.10.0",
    "truststore": "0.10.5",
    "typing-extensions": "4.16.0",
    "typing-inspection": "0.4.4",
    "tzdata": "2026.5",
    "uvicorn": "0.54.0",
}


class AdmissionRefused(ValueError):
    """The app wheel cannot be admitted."""


@dataclass(frozen=True)
class InspectedWheel:
    distribution: str
    name: str
    version: str
    files_digest: str
    files: Mapping[str, bytes]


@dataclass(frozen=True)
class AdmissionRecord:
    """What the wheel check proved of a staged app. An app that is not signed has no statement and an empty
    signature id; it is checked only for demo books."""
    distribution: str
    name: str
    version: str
    files_digest: str
    statement: SigningStatement | None
    signature_id: str


def _digest(hashes: list[tuple[str, str]]) -> str:
    """The same path and SHA-256 pairs for a wheel and the files staged from it."""
    return hashlib.sha256(json.dumps(sorted(hashes), separators=(",", ":")).encode()).hexdigest()


def _read_bounded(path: Path, limit: int, size_error: str) -> bytes:
    with path.open("rb") as stream:
        result = stream.read(limit + 1)
    if len(result) > limit:
        raise AdmissionRefused(size_error)
    return result


def _raise_walk_error(error: OSError) -> None:
    raise error


def files_digest(folder: Path, exclude: frozenset[str] | set[str] = frozenset()) -> str:
    """Hash every regular file of an approved app, including its distribution metadata.

    `exclude` names folder-relative paths left out of the hash: an approved
    folder's signing statement files, which are checked against the digest
    they bind rather than hashed into it."""
    hashes = []
    remaining = MAX_WHEEL_BYTES
    try:
        if not stat.S_ISDIR(folder.lstat().st_mode):
            raise AdmissionRefused("The app folder must be a directory.")
        for parent, _, names in folder.walk(on_error=_raise_walk_error):
            for name in names:
                path = parent / name
                if path.relative_to(folder).as_posix() in exclude:
                    continue
                if not stat.S_ISREG(path.lstat().st_mode):
                    raise AdmissionRefused("The app folder contains a link or special file.")
                if len(hashes) == MAX_WHEEL_FILES:
                    raise AdmissionRefused(f"The app folder exceeds {MAX_WHEEL_FILES} files.")
                data = _read_bounded(path, remaining, f"The app folder exceeds {MAX_WHEEL_BYTES} bytes.")
                remaining -= len(data)
                hashes.append((path.relative_to(folder).as_posix(), hashlib.sha256(data).hexdigest()))
    except OSError:
        raise AdmissionRefused("The app folder cannot be read.") from None
    return _digest(hashes)


def _member_path(member: zipfile.ZipInfo) -> str:
    original = member.orig_filename
    path = original.removesuffix("/") if member.is_dir() else original
    parts = path.split("/")
    if (len(parts) > 64 or len(path.encode("utf-8")) > 1024 or original != member.filename
            or re.search(r'[\\:<>"|?*\x00-\x1f\x7f]', path)
            or any(p in ("", ".", "..") or p.endswith((".", " ")) or PureWindowsPath(p).is_reserved() for p in parts)):
        raise AdmissionRefused("The app wheel contains an unsafe path.")
    kind = stat.S_IFMT(member.external_attr >> 16)
    expected = stat.S_IFDIR if member.is_dir() else stat.S_IFREG
    if kind not in (0, expected) or member.external_attr & _WINDOWS_REPARSE_POINT:
        raise AdmissionRefused("The app wheel contains a link or special file.")
    return path


def _check_member_paths(members: list[zipfile.ZipInfo]) -> dict[str, zipfile.ZipInfo]:
    by_path = {}
    spellings = {}
    for member in members:
        path = _member_path(member)
        if path in by_path:
            raise AdmissionRefused("The app wheel contains a duplicate path.")
        by_path[path] = member
        # Match case-insensitive volumes and volumes that normalize Unicode, including implicit parent directories.
        for part in (PurePosixPath(path), *PurePosixPath(path).parents):
            spelling = part.as_posix()
            folded = unicodedata.normalize("NFD", spelling).casefold()
            if spellings.setdefault(folded, spelling) != spelling:
                raise AdmissionRefused("The app wheel contains a duplicate path.")

    for path in by_path:
        for parent in PurePosixPath(path).parents:
            member = by_path.get(parent.as_posix())
            if member is not None and not member.is_dir():
                raise AdmissionRefused("The app wheel uses one path as both a file and a directory.")
    return by_path


def _check_hygiene(path: str, content: bytes) -> None:
    issue = file_hygiene_issue(path, content)
    if issue == "bytecode_cache":
        raise AdmissionRefused("The app wheel contains a bytecode cache.")
    if issue == "native_code":
        raise AdmissionRefused("The app wheel contains native code.")


def _read_member(data: memoryview, member: zipfile.ZipInfo) -> bytes:
    name_size, extra_size = _ZIP_LOCAL_HEADER.unpack_from(data, member.header_offset)
    start = member.header_offset + _ZIP_LOCAL_HEADER.size + name_size + extra_size
    compressed = data[start:start + member.compress_size]
    if member.compress_type == zipfile.ZIP_DEFLATED:
        # The declared sizes already fit the wheel budget. Read at most one extra byte to catch an understatement.
        inflater = zlib.decompressobj(-zlib.MAX_WBITS)
        content = inflater.decompress(compressed, member.file_size + 1)
        if not inflater.eof or inflater.unused_data:
            raise zipfile.BadZipFile("Invalid deflate stream")
    else:
        if len(compressed) != member.file_size:
            raise zipfile.BadZipFile("Invalid stored member size")
        content = compressed.tobytes()
    if len(content) != member.file_size or zlib.crc32(content) != member.CRC:
        raise zipfile.BadZipFile("Member size or checksum mismatch")
    return content


def _check_member_budget(stream: BytesIO, data: memoryview) -> None:
    # Use the same trailer reader as ZipFile, including its handling of ZIP64 and archive comments.
    end = zipfile._EndRecData(stream)
    if end is None:
        raise zipfile.BadZipFile("Missing central directory")
    stop = end[zipfile._ECD_LOCATION]
    if end[zipfile._ECD_SIGNATURE] == zipfile.stringEndArchive64 and data[stop:stop + 4] == zipfile.stringEndArchive:
        # Earlier Python 3.12 versions leave the location at the ordinary trailer for ZIP64.
        stop -= zipfile.sizeEndCentDir64 + zipfile.sizeEndCentDir64Locator
    offset = stop - end[zipfile._ECD_SIZE]
    if offset < 0:
        raise zipfile.BadZipFile("Invalid central directory offset")

    # The ZIP trailer's member count is untrusted. Count the actual headers before allocating any ZipInfo objects.
    count = 0
    while offset < stop:
        if count == MAX_WHEEL_FILES:
            raise AdmissionRefused(f"The app wheel exceeds {MAX_WHEEL_FILES} files.")
        magic, name_size, extra_size, comment_size = _ZIP_DIRECTORY_HEADER.unpack_from(data, offset)
        offset += _ZIP_DIRECTORY_HEADER.size + name_size + extra_size + comment_size
        if magic != zipfile.stringCentralDir or offset > stop:
            raise zipfile.BadZipFile("Invalid central directory entry")
        count += 1


def _read_wheel(wheel: Path) -> tuple[dict[str, bytes], set[str]]:
    try:
        if not wheel.is_file():
            raise AdmissionRefused("The app wheel must be a regular file.")
        data = _read_bounded(wheel, MAX_WHEEL_BYTES, f"The app wheel exceeds {MAX_WHEEL_BYTES} bytes.")
        raw = memoryview(data)
        stream = BytesIO(data)
        _check_member_budget(stream, raw)
        with zipfile.ZipFile(stream) as archive:
            members = archive.infolist()
            if sum(member.file_size for member in members) > MAX_WHEEL_BYTES:
                raise AdmissionRefused(f"The expanded wheel exceeds {MAX_WHEEL_BYTES} bytes.")
            by_path = _check_member_paths(members)
            files = {}
            for path, member in by_path.items():
                if member.compress_type not in (zipfile.ZIP_STORED, zipfile.ZIP_DEFLATED) or member.flag_bits & 1:
                    raise AdmissionRefused("The app wheel uses unsupported ZIP compression or encryption.")
                if member.is_dir() and member.file_size:
                    raise AdmissionRefused("The app wheel contains data in a directory entry.")
                # Opening checks the local header and member boundaries. Read data without ZIP's size truncation.
                with archive.open(member):
                    content = _read_member(raw, member)
                _check_hygiene(path, content)
                if not member.is_dir():
                    files[path] = content
    except (OSError, zipfile.BadZipFile, EOFError, RuntimeError, UnicodeError, OverflowError, struct.error, zlib.error):
        raise AdmissionRefused("The app wheel cannot be read as a ZIP archive.") from None
    return files, {path.split("/", 1)[0] for path in by_path}


def _message(files: dict[str, bytes], path: str) -> EmailMessage:
    try:
        message = Parser(policy=policy.default).parsestr(files[path].decode("utf-8"))
    except (KeyError, UnicodeError):
        raise AdmissionRefused("The app wheel metadata is missing or malformed.") from None
    if message.defects:
        raise AdmissionRefused("The app wheel metadata is missing or malformed.")
    return message


def _header(message: EmailMessage, name: str) -> str:
    values = message.get_all(name, [])
    if len(values) != 1 or not values[0]:
        raise AdmissionRefused("The app wheel metadata is missing or malformed.")
    return str(values[0])


def _app_entry_target(content: bytes, package: str) -> tuple[str, str]:
    entries = configparser.ConfigParser(interpolation=None, delimiters=("=",))
    entries.optionxform = str
    try:
        text = content.decode("utf-8")
        entries.read_string(text)
        # ConfigParser checks the structure. The loader must also be able to read the same metadata.
        app_entries = [entry for entry in metadata.EntryPoints._from_text(text) if entry.group == GROUP]
    except (configparser.Error, TypeError, UnicodeError):
        raise AdmissionRefused("The app wheel has malformed entry points.") from None
    if entries.defaults() or GROUP not in entries or len(entries[GROUP]) != 1:
        raise AdmissionRefused("The wheel must have exactly one app entry point.")
    name, target = next(iter(entries[GROUP].items()))
    module, _, attr = target.partition(":")
    if (not re.fullmatch(NAME, name) or module.split(".")[0] != package
            or not all(part.isidentifier() for part in (*module.split("."), *attr.split(".")))):
        raise AdmissionRefused("The app entry point must name an object in the wheel's package.")
    if app_entries != [metadata.EntryPoint(name, target, GROUP)] or not metadata.EntryPoint.pattern.fullmatch(target):
        raise AdmissionRefused("The app wheel has malformed entry points.")
    return name, target


def _app_entry_point(content: bytes, package: str) -> str:
    return _app_entry_target(content, package)[0]


def _engine_installation() -> dict[str, metadata.Distribution]:
    # Read the engine's installation metadata only. A developer's user site and staged apps are separate.
    site = metadata.distribution("erpclaw-core").locate_file("")
    return {canonicalize_name(dist.name): dist for dist in metadata.distributions(path=[str(site)]) if dist.name}


def _bundled_names(bundled: frozenset[str], installed: dict[str, metadata.Distribution]) -> frozenset[str]:
    names = {"core"}
    for dist in sorted(bundled):
        distribution = installed.get(dist)
        try:
            entries = () if distribution is None else distribution.entry_points
            app_entries = [entry for entry in entries if entry.group == GROUP]
        except (TypeError, UnicodeError):
            raise AdmissionRefused("The engine's installed app set is incomplete. Install the engine again.") from None
        if not app_entries:
            raise AdmissionRefused("The engine's installed app set is incomplete. Install the engine again.")
        for entry in app_entries:
            try:
                # Read the bundled manifest without re-running the loader's registration steps.
                app = entry.load()
            except Exception as exc:
                raise AdmissionRefused("The engine's installed app set cannot be read.") from exc
            if (not isinstance(app, Plugin) or not isinstance(app.manifest, Manifest)
                    or app.name == "core" or app.manifest.publisher != PUBLISHER
                    or canonicalize_name(app.manifest.distribution) != dist):
                raise AdmissionRefused("The engine's installed app set cannot be read.")
            names.update((canonicalize_name(entry.name), canonicalize_name(app.name)))
    return frozenset(names)


def _active_dependencies(distribution: metadata.Distribution, extra: str) -> Iterator[Requirement]:
    for text in distribution.requires or ():
        dependency = Requirement(text)
        if dependency.marker is None or dependency.marker.evaluate({"extra": extra}):
            yield dependency


def _locked_distributions(bundled: frozenset[str], installed: dict[str, metadata.Distribution]) -> set[str]:
    # Installed runtime roots and the dependencies they select, including their enabled extras.
    roots = bundled | {"erpclaw-core", "erpclaw-books-server", "erpclaw-plugin-kit", "fpdf2"}
    todo = [(name, "") for name in roots]
    seen = set()
    while todo:
        name, extra = todo.pop()
        if (name, extra) in seen or name not in installed:
            continue
        seen.add((name, extra))
        for dependency in _active_dependencies(installed[name], extra):
            target = canonicalize_name(dependency.name)
            todo.extend((target, option) for option in {"", *map(canonicalize_name, dependency.extras)})
    return {name for name, _ in seen}


def _check_dependencies(message: EmailMessage, bundled: frozenset[str],
                        installed: dict[str, metadata.Distribution]) -> None:
    requirements = message.get_all("Requires-Dist", [])
    if not requirements:
        return
    try:
        todo = [Requirement(text) for text in requirements]
    except InvalidRequirement:
        raise AdmissionRefused("The app wheel declares a malformed dependency.") from None
    try:
        locked = _locked_distributions(bundled, installed)
        _check_installed_dependencies(todo, locked, installed)
    except (InvalidRequirement, InvalidVersion, UndefinedComparison):
        raise AdmissionRefused("The engine's installed dependency metadata is malformed.") from None


def _check_installed_dependencies(todo: list[Requirement], locked: set[str],
                                  installed: dict[str, metadata.Distribution]) -> None:
    seen = set()
    while todo:
        requirement = todo.pop()
        name = canonicalize_name(requirement.name)
        if requirement.url or name not in locked or name not in _RELEASE_VERSIONS:
            raise AdmissionRefused(f"The app wheel dependency {name} is outside this engine's locked set.")
        distribution = installed[name]
        version = Version(distribution.version or "")
        if version != Version(_RELEASE_VERSIONS[name]) or not requirement.specifier.contains(version, prereleases=True):
            raise AdmissionRefused(f"The app wheel dependency {name} requires a different version than this engine ships.")
        extras = {canonicalize_name(extra) for extra in requirement.extras}
        if extras and not extras.issubset(map(canonicalize_name, distribution.metadata.get_all("Provides-Extra", []))):
            raise AdmissionRefused(f"The app wheel dependency {name} requests an extra this engine does not ship.")
        for extra in sorted(extras | {""}):
            if (name, extra) not in seen:
                seen.add((name, extra))
                todo.extend(_active_dependencies(distribution, extra))


def _wheel_identity(files: dict[str, bytes], roots: set[str]) -> tuple[str, str, str]:
    info = [name for name in roots if name.endswith(".dist-info")]
    packages = roots.difference(info)
    if len(info) != 1 or len(packages) != 1:
        raise AdmissionRefused("The app wheel must contain one top-level package and its distribution metadata.")
    package = packages.pop()
    if not package.isidentifier() or f"{package}/__init__.py" not in files:
        raise AdmissionRefused("The app wheel must contain one top-level package and its distribution metadata.")

    dist_info = info[0]
    message = _message(files, f"{dist_info}/METADATA")
    _header(message, "Metadata-Version")
    try:
        dist = canonicalize_name(_header(message, "Name"), validate=True)
        version = str(Version(_header(message, "Version")))
    except ValueError:
        raise AdmissionRefused("The app wheel metadata is missing or malformed.") from None
    if dist_info != f"{dist.replace('-', '_')}-{version}.dist-info" or f"{dist_info}/RECORD" not in files:
        raise AdmissionRefused("The app wheel has inconsistent or incomplete distribution metadata.")
    wheel_metadata = _message(files, f"{dist_info}/WHEEL")
    if (_header(wheel_metadata, "Wheel-Version") != "1.0"
            or _header(wheel_metadata, "Root-Is-Purelib").lower() != "true"):
        raise AdmissionRefused("The app wheel must be a pure Python wheel in wheel format 1.0.")
    try:
        tags = [tag for text in wheel_metadata.get_all("Tag", []) for tag in parse_tag(text)]
    except ValueError:
        raise AdmissionRefused("The app wheel has malformed wheel tags.") from None
    if not tags or any(tag.abi != "none" or tag.platform != "any" for tag in tags):
        raise AdmissionRefused("The app wheel must use platform-independent Python wheel tags.")
    if set(tags).isdisjoint(sys_tags()):
        raise AdmissionRefused("The app wheel tags do not support this Python interpreter.")
    if "Requires-Python" in message:
        try:
            requires_python = SpecifierSet(_header(message, "Requires-Python"))
        except InvalidSpecifier:
            raise AdmissionRefused("The app wheel has a malformed Python interpreter requirement.") from None
        if not requires_python.contains(python_version(), prereleases=True):
            raise AdmissionRefused("The app wheel does not support this Python interpreter.")
    name = _app_entry_point(files.get(f"{dist_info}/entry_points.txt", b""), package)

    try:
        bundled = build_record().bundled
        installed = _engine_installation()
    except (BuildRecordBad, metadata.PackageNotFoundError) as exc:
        raise AdmissionRefused("The engine's installed app set cannot be read.") from exc
    if dist in bundled:
        raise AdmissionRefused("The app wheel claims a bundled distribution.")
    if canonicalize_name(name) in _bundled_names(bundled, installed):
        raise AdmissionRefused("The app wheel claims a bundled app name.")
    _check_dependencies(message, bundled, installed)
    return dist, name, version


def inspect_wheel(wheel: Path) -> InspectedWheel:
    """Read and check the wheel without executing its code or writing its files."""
    files, roots = _read_wheel(wheel)
    distribution, name, version = _wheel_identity(files, roots)
    digest = _digest([(path, hashlib.sha256(data).hexdigest()) for path, data in files.items()])
    return InspectedWheel(distribution, name, version, digest, MappingProxyType(files))


def _check_staging_location(folder: Path, approved_apps: Path) -> None:
    protected = [approved_apps.resolve(), *(Path(path).resolve() for path in sys.path)]
    ancestors = [path.stat() for path in (folder, *folder.parents)]
    refusal = "Stage the app outside the import paths and approved apps folder."
    for path in protected:
        if folder.is_relative_to(path) or path.is_relative_to(folder):
            raise AdmissionRefused(refusal)
        try:
            location = path.stat()
        except (FileNotFoundError, NotADirectoryError):
            continue
        # On case-insensitive volumes, a second spelling can identify the same directory.
        if any(samestat(location, ancestor) for ancestor in ancestors):
            raise AdmissionRefused(refusal)


def _stage_wheel(wheel: InspectedWheel, *, approved_apps: Path, staging_root: Path | None) -> Path:
    folder = None
    written = False
    try:
        folder = Path(tempfile.mkdtemp(prefix="erpclaw-app-", dir=staging_root))
        resolved = folder.resolve()
        _check_staging_location(resolved, approved_apps)
        for relative, content in wheel.files.items():
            path = resolved / relative
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(content)
        written = True
        return resolved
    except (OSError, RuntimeError):
        raise AdmissionRefused("The engine could not stage the app wheel.") from None
    finally:
        if folder is not None and not written:
            shutil.rmtree(folder)


def check_signature(wheel: Path, statement: bytes, signature: bytes, *, approved_apps: Path,
                    staging_root: Path | None = None) -> tuple[Path, AdmissionRecord]:
    """Check outside app bytes and stage the exact contents represented by the returned record."""
    inspected = inspect_wheel(wheel)
    try:
        signed = verify_signature(statement, signature, inspected.files_digest)
    except SignatureRefused as exc:
        raise AdmissionRefused(str(exc)) from exc
    if signed.name != inspected.name:
        # A different signed name might itself be reserved, even when the entry point is clear.
        if canonicalize_name(signed.name) in _bundled_names(build_record().bundled, _engine_installation()):
            raise AdmissionRefused("The app signing statement claims a bundled app name.")
    if (signed.distribution, signed.name, signed.version) != (inspected.distribution, inspected.name, inspected.version):
        raise AdmissionRefused("The app wheel and signing statement name different apps or versions.")
    record = AdmissionRecord(inspected.distribution, inspected.name, inspected.version, inspected.files_digest,
                             signed, signature_id(signature))
    return _stage_wheel(inspected, approved_apps=approved_apps, staging_root=staging_root), record


def _child_env() -> dict[str, str]:
    """The child's settled environment: no books address, key settings or import path from this process.

    libpq reads a password file and a service file from the home folder without being asked, so both are
    named as the null device, and the system's service file is looked for under it, where there is none.
    This takes away only what libpq would supply: the child is the same system user and can read those files."""
    env = {key: value for key, value in os.environ.items()
           if not key.startswith(("ERPCLAW_", "PG")) and key != "PYTHONPATH"}
    env.update(PGPASSFILE=os.devnull, PGSERVICEFILE=os.devnull, PGSYSCONFDIR=os.devnull)
    return env


def _books_reason(exc: BaseException) -> str:
    """Why the books could not be read, as the kind of the error and its code: the driver's own words can
    hold the books' address, a host or a user, so they are never shown. A missing or wrong address has
    fixed words of ours, and those are shown."""
    from .db import NotPostgreSQL

    if isinstance(exc, NotPostgreSQL):
        return str(exc)
    code = getattr(getattr(exc, "orig", None), "sqlstate", None)
    return f"{type(exc).__name__}, code {code}." if code else f"{type(exc).__name__}."


def _approved_beside(record: AdmissionRecord) -> tuple[tuple[Approval, ...], list]:
    """The approved apps of these books that a candidate must load beside: every approval of another
    distribution (the candidate replaces an older version of its own), and the folders of those the loader
    would import, each checked as data here."""
    from .plugins import PluginRefused, _build_record, _verified_approved_folders

    root = approved_root()
    if root is None:
        return (), []
    try:
        approvals, marked = _books_override if _books_override is not None else _read_process_books()
    except Exception as exc:  # noqa: BLE001 (approved apps on disk and unreadable books: no check is possible)
        if root.is_dir() and any(path.is_dir() for path in root.iterdir()):
            raise AdmissionRefused("The apps already approved for these books cannot be read, so this app "
                                   f"cannot be checked beside them. The reason: {_books_reason(exc)}") from None
        return (), []
    others = tuple(a for a in approvals
                   if canonicalize_name(a.distribution) != canonicalize_name(record.distribution))
    try:
        bundled_names = _bundled_names(build_record().bundled, _engine_installation())
        # Strict: a candidate cannot be checked beside an approved app whose own files cannot be loaded.
        folders = _verified_approved_folders(_build_record(), bundled_names, root, others, marked, strict=True)
    except (PluginRefused, BuildRecordBad, metadata.PackageNotFoundError) as exc:
        raise AdmissionRefused(str(exc)) from exc
    return others, folders


def _approval_key(distribution: str, name: str, version: str, files_digest_value: str) -> list[str]:
    """One approval as a candidate record names the approved apps it was checked beside."""
    return [canonicalize_name(distribution), name, version, files_digest_value]


def candidate_request(staging: Path, record: AdmissionRecord) -> dict:
    """What a child process needs to load a staged candidate beside the bundled and approved apps, as data.

    The folder must still match the signing record. `beside` names every approval the candidate is checked
    against; `approved` names the folders the child imports. A signed record names its manifest digest, which
    the child must find. A record that is not signed names no digest: the child gives the digest it found
    back with the card data."""
    if not isinstance(record, AdmissionRecord):
        raise AdmissionRefused("The manifest check needs the signing record from the wheel check.")
    if record.statement is None and record.signature_id:
        raise AdmissionRefused("The manifest check needs the signing record from the wheel check.")
    if files_digest(staging) != record.files_digest:
        raise AdmissionRefused("The staged app does not match the signing record.")
    # The same reading of the files that refuses an approved folder at the next start.
    packages = [path for path in Path(staging).iterdir() if path.is_dir() and not path.name.endswith(".dist-info")]
    if _publisher_claim(packages) == PUBLISHER:
        raise AdmissionRefused(f"app {record.name}: it claims our publisher {PUBLISHER!r}.")
    others, folders = _approved_beside(record)
    if record.statement is None:
        named = {"distribution": record.distribution, "name": record.name, "version": record.version,
                 "files_digest": record.files_digest, "signed": False}
    else:
        named = {"distribution": record.distribution, "name": record.name, "version": record.version,
                 "manifest_digest": record.statement.manifest_digest, "files_digest": record.files_digest}
    return {
        "staging": str(staging),
        "record": named,
        "approved": [{"folder": str(folder), "distribution": verified.distribution, "name": verified.name,
                      "version": verified.version, "manifest_digest": approval.manifest_digest,
                      "files_digest": verified.files_digest, "target": verified.target,
                      "signature_id": verified.signature_id, "key_id": verified.key_id}
                     for folder, approval, verified in folders],
        "beside": sorted(_approval_key(a.distribution, a.name, a.version, a.files_digest) for a in others),
    }


def check_manifest(staging: Path, record: AdmissionRecord, *, timeout: float = 60.0) -> dict:
    """Load the staged candidate beside the bundled and approved apps in a separate process; return its card data.

    The signing record must belong to the staged folder: a missing record, a folder that does not
    match it, or a child that gives no valid reply refuses here, before any candidate code runs in
    this process. The child receives the folder, the record and the approved apps of this process's
    books (`ERPCLAW_APPROVED_APPS`, `ERPCLAW_DATABASE_URL`) on its standard input, with no key
    material, no key descriptor and no books address in its arguments, input or inherited state.
    It writes no bytecode, so the staged folder stays as it was signed. A loader refusal raises with
    the loader's words; a child that reaches the time limit is killed and reaped, and the refusal
    names the limit. On success the plain card dict is returned and this process's registry and
    imports are untouched. For a record that is not signed the card also holds `manifest_digest`, the
    digest of the manifest the child loaded.
    """
    checked = candidate_request(staging, record)
    request = json.dumps(checked).encode()
    try:
        proc = subprocess.Popen(
            [sys.executable, "-I", "-B", "-m", "erpclaw_core.admission_child"],
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
            env=_child_env(), close_fds=True,
        )
    except OSError:
        raise AdmissionRefused("The app check child cannot be started.") from None
    try:
        stdout, _stderr = proc.communicate(request, timeout=timeout)
    except subprocess.TimeoutExpired:
        proc.kill()
        proc.wait()
        raise AdmissionRefused(
            f"The app check timed out after {timeout:g} seconds and the child process was stopped."
        ) from None
    try:
        reply = json.loads(stdout.decode("utf-8"))
    except (ValueError, UnicodeDecodeError):
        reply = None
    if not isinstance(reply, dict) or not isinstance(reply.get("ok"), bool):
        raise AdmissionRefused("The app check child exited without a valid reply.")
    if not reply["ok"]:
        refusal = reply.get("refusal")
        if not isinstance(refusal, str) or not refusal:
            raise AdmissionRefused("The app check child exited without a valid reply.")
        raise AdmissionRefused(refusal)
    card = reply.get("card")
    if not isinstance(card, dict):
        raise AdmissionRefused("The app check child exited without a valid reply.")
    if record.statement is None and not (isinstance(card.get("manifest_digest"), str)
                                         and _SHA256.fullmatch(card["manifest_digest"])):
        raise AdmissionRefused("The app check child exited without a valid reply.")
    card.pop("beside", None)  # what the candidate was checked beside is this process's to say
    if checked["beside"]:
        card["beside"] = checked["beside"]
    return card


# --- approved folders: one person's approval in these books ------------------
#
# A checked wheel is unpacked under the approved root at
# <root>/<distribution>/<version>/, outside every import path until the loader
# has verified the folder against the approval row these books hold. The
# folder also carries the signing statement and signature the review signed
# (`erpclaw-statement.json`, `erpclaw-signature.bin` at its root); both are
# verified against the files digest they bind, which hashes every other file.

APPROVED_APPS_ENV = "ERPCLAW_APPROVED_APPS"
STATEMENT_FILE = "erpclaw-statement.json"
SIGNATURE_FILE = "erpclaw-signature.bin"
_STATEMENT_FILES = frozenset({STATEMENT_FILE, SIGNATURE_FILE})
_APPROVAL_COLUMNS = ("distribution", "name", "version", "manifest_digest", "files_digest", "signature_id",
                     "approver", "approved_at", "card_key")


def approved_root() -> Path | None:
    """The one reader for the approved root: the folder a start option names
    (through `ERPCLAW_APPROVED_APPS`), or None when this process has none."""
    value = os.environ.get(APPROVED_APPS_ENV)
    return Path(value) if value else None


def set_approved_root(folder: Path) -> None:
    """Name the approved apps folder for this process, through the one reader,
    before the first load reads it. The folder alone approves nothing."""
    os.environ[APPROVED_APPS_ENV] = str(Path(folder).absolute())


STORE_BUILD_WORDS = "This is the Store build, which runs only its bundled apps, so an outside app cannot be added."
BUILD_RECORD_WORDS = "This engine's build record cannot be read, so no outside app can be added."
FILE_BOOKS_WORDS = "SQLite books run only the bundled apps, so an outside app cannot be added."


def _on_file_books() -> bool:
    """Whether an address of this process names books in one SQLite file. The trial of an outside app needs a
    PostgreSQL server for its private copy, so such books take none."""
    from .dialect import is_sqlite_url

    return any(is_sqlite_url(os.environ.get(name)) for name in ("ERPCLAW_DATABASE_URL", "ERPCLAW_MIGRATION_URL"))


def outside_apps_refusal() -> str | None:
    """The refusal for naming an approved folder or checking an outside app
    file, or None when this build and these books may do either. A bad build
    record refuses, and so do file books. Asked before any outside file,
    download or backup is read."""
    try:
        record = build_record()
    except BuildRecordBad:
        return BUILD_RECORD_WORDS
    if record.store_build:
        return STORE_BUILD_WORDS
    return FILE_BOOKS_WORDS if _on_file_books() else None


@dataclass(frozen=True)
class Approval:
    """One approval row: one person's approval of one outside app's exact files."""

    distribution: str
    name: str
    version: str
    manifest_digest: str
    files_digest: str
    signature_id: str
    approver: str
    approved_at: object
    card_key: str


@dataclass(frozen=True)
class VerifiedFolder:
    """What the check of an approved folder proved, before any import. The
    signature id is the verified statement's (empty for an unsigned folder),
    and the key id is that statement's signing key."""

    distribution: str
    name: str
    version: str
    files_digest: str
    target: str
    statement: SigningStatement | None
    signature_id: str = ""
    key_id: str = ""


class RevokedApp(AdmissionRefused):
    """The app's signature or key was revoked: the app is skipped, not loaded."""


def approval_from_row(row: Mapping) -> Approval:
    """One approval as a read row (from these books or from a backup) holds it."""
    return Approval(**{name: row[name] for name in _APPROVAL_COLUMNS})


def read_approvals(conn) -> tuple[Approval, ...]:
    """Every approval row these books hold; no table means no approvals."""
    from sqlalchemy import inspect, select

    from . import models as m

    if not inspect(conn).has_table(m.app_approval.name):
        return ()
    columns = [m.app_approval.c[name] for name in _APPROVAL_COLUMNS]
    rows = conn.execute(select(*columns).order_by(m.app_approval.c.distribution, m.app_approval.c.name,
                                                  m.app_approval.c.version, m.app_approval.c.manifest_digest,
                                                  m.app_approval.c.files_digest,
                                                  m.app_approval.c.signature_id)).mappings()
    return tuple(approval_from_row(dict(row)) for row in rows)


def approval_matches(approval: Approval, *, distribution: str, name: str, version: str,
                     manifest_digest: str, files_digest_value: str) -> bool:
    """Whether one approval binds exactly these files of this app version."""
    return (canonicalize_name(approval.distribution) == canonicalize_name(distribution)
            and approval.name == name and approval.version == version
            and approval.manifest_digest == manifest_digest
            and approval.files_digest == files_digest_value)


def find_approval(approvals, *, distribution: str, name: str, version: str,
                  manifest_digest: str, files_digest_value: str) -> Approval | None:
    """The approval binding exactly these files, or None."""
    return next((a for a in approvals if approval_matches(
        a, distribution=distribution, name=name, version=version,
        manifest_digest=manifest_digest, files_digest_value=files_digest_value)), None)


def signature_revoked(signature_id_value: str) -> bool:
    """Whether the shipped revocation lists refuse this signature id. Unreadable
    trust data refuses too: no signature is usable without it."""
    try:
        keys = signing_keys()
    except SignatureRefused:
        return True
    return signature_id_value in keys.revoked_signatures


def key_revoked(key_id_value: str) -> bool:
    """Whether the shipped revocation lists refuse this signing key id.
    Unreadable trust data refuses too."""
    try:
        keys = signing_keys()
    except SignatureRefused:
        return True
    return key_id_value in keys.revoked_keys


def approval_usable(approval: Approval, *, marked: bool, verified_signature_id: str | None = None,
                    verified_key_id: str | None = None) -> bool:
    """Whether an approval may still be relied on. A signed approval stands
    only when its signature id is the one verified at load for the loaded app
    (which proved its statement and that its key was not revoked then) and
    neither revocation list refuses it now; an approval row alone, naming a
    signature nobody verified, stands for nothing. An unsigned approval
    stands only when load verified no signature and the books were made as demo books (`marked`)."""
    if approval.signature_id:
        if verified_signature_id is None or approval.signature_id != verified_signature_id:
            return False
        if signature_revoked(approval.signature_id):
            return False
        return verified_key_id is None or not key_revoked(verified_key_id)
    return verified_signature_id == "" and marked


def find_usable_approval(approvals, *, distribution: str, name: str, version: str,
                         manifest_digest: str, files_digest_value: str, marked: bool,
                         verified_signature_id: str | None = None,
                         verified_key_id: str | None = None) -> Approval | None:
    """The approval binding exactly these files that may still be relied on."""
    return next((a for a in approvals if approval_matches(
        a, distribution=distribution, name=name, version=version,
        manifest_digest=manifest_digest, files_digest_value=files_digest_value)
        and approval_usable(a, marked=marked, verified_signature_id=verified_signature_id,
                            verified_key_id=verified_key_id)), None)


_books_override: tuple[tuple[Approval, ...], bool] | None = None


_books_override_versions: dict[str, str] = {}


_books_override_server: tuple[str, str] | None = None


def set_books_approvals(approvals: tuple[Approval, ...], marked: bool, versions: Mapping[str, str], *,
                        server: tuple[str, str]) -> None:
    """Stand in for the process books' approvals and recorded versions: the restore's pre-import
    check reads the backup's own rows, never the live books'. `server` is the address of the server
    the restored books go to and their database name there: the server whose other databases are
    looked at before an unsigned app of the backup runs."""
    global _books_override, _books_override_versions, _books_override_server
    _books_override = (approvals, marked)
    _books_override_versions = dict(versions)
    _books_override_server = server


def clear_books_approvals() -> None:
    global _books_override, _books_override_server
    _books_override = None
    _books_override_server = None


def books_servers() -> list[tuple[str, str | None]]:
    """The addresses whose servers are looked at before an unsigned app runs, each with its own database
    name (None: the one the address opens; empty: none): while a restore stands in for the books, the
    server of its target; else each books address of this process."""
    from .demo_books import process_addresses

    if _books_override is not None:
        return [_books_override_server] if _books_override_server is not None else []
    return process_addresses()


def process_books_approvals() -> tuple[tuple[Approval, ...], bool]:
    """This process's approvals and whether its books were made as demo books, read once at the first load with a
    plain read-only query against the books this process will open (the
    `ERPCLAW_DATABASE_URL` address). No address, no table or an unreadable
    books gives no approvals and no mark: no outside app loads."""
    if _books_override is not None:
        return _books_override
    if _on_file_books():  # no outside app loads there, and the file is not opened for the question
        return (), False
    try:
        return _read_process_books()
    except Exception:  # noqa: BLE001 (fail closed: no address or unreadable books approve nothing)
        return (), False


def _read_process_books() -> tuple[tuple[Approval, ...], bool]:
    """The approvals of the books `ERPCLAW_DATABASE_URL` names, and whether they were made as demo books; raises
    when they cannot be read."""
    from sqlalchemy import create_engine, event

    from .db import _postgres_begin, database_url, demo_from_birth, read_only

    url = os.environ.get("ERPCLAW_DATABASE_URL") or database_url()
    engine = create_engine(url, future=True, hide_parameters=True)
    try:
        event.listen(engine, "begin", _postgres_begin)
        with read_only(engine) as conn:
            return read_approvals(conn), demo_from_birth(conn)
    finally:
        engine.dispose()


def process_books_versions() -> dict[str, str]:
    """The version each app is recorded at in the books this process opens, for the choice between
    approved versions; nothing when that cannot be told."""
    if _books_override is not None:
        return _books_override_versions
    if _on_file_books():
        return {}
    from sqlalchemy import create_engine, event, select

    from . import models as m
    from .db import _postgres_begin, database_url, read_only

    try:
        engine = create_engine(os.environ.get("ERPCLAW_DATABASE_URL") or database_url(), future=True,
                               hide_parameters=True)
        try:
            event.listen(engine, "begin", _postgres_begin)
            with read_only(engine) as conn:
                return dict(conn.execute(select(m.plugin_install.c.name, m.plugin_install.c.version)).all())
        finally:
            engine.dispose()
    except Exception:  # noqa: BLE001 (fail closed: unreadable books record no version)
        return {}


def check_unsigned_wheel(wheel: Path) -> InspectedWheel:
    """The wheel check with just the signature step skipped, for a candidate
    carrying no signature. Every other check (identity, bundled names and
    distribution, dependencies) still runs, as data, before any import."""
    return inspect_wheel(wheel)


def unpack_approved(wheel: InspectedWheel, statement: bytes, signature: bytes, *, approved_apps: Path) -> Path:
    """Unpack a checked wheel into the approved root as
    `<root>/<distribution>/<version>/`, with its signing statement beside the
    wheel files. A signed wheel's statement and signature verify against the
    wheel digest first; an unsigned candidate (both empty) is unpacked with
    no statement files. The folder stays outside every import path."""
    if bool(statement) != bool(signature):
        raise AdmissionRefused("The app signing statement and signature must arrive together.")
    if statement:
        try:
            verify_signature(statement, signature, wheel.files_digest)
        except SignatureRefused as exc:
            raise AdmissionRefused(str(exc)) from exc
    folder = approved_apps / wheel.distribution / wheel.version
    if folder.exists():
        return _already_held(folder, wheel, statement, signature)
    # Written beside its place and renamed there in one step, so a folder under a version's name is whole.
    # The loader reads only folders named by an approved version, so what a killed run leaves is never read.
    partial = folder.with_name(f".partial-{uuid.uuid4().hex}")
    try:
        try:
            for relative, content in wheel.files.items():
                path = partial / relative
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_bytes(content)
            if statement:
                (partial / STATEMENT_FILE).write_bytes(statement)
                (partial / SIGNATURE_FILE).write_bytes(signature)
            partial.rename(folder)
        finally:
            shutil.rmtree(partial, ignore_errors=True)  # already gone after the rename
    except OSError:
        if folder.is_dir():  # another run put it there first
            return _already_held(folder, wheel, statement, signature)
        raise AdmissionRefused("The approved app folder cannot be written.") from None
    return folder


def _already_held(folder: Path, wheel: InspectedWheel, statement: bytes, signature: bytes) -> Path:
    """The approved folder that is already there, when it holds exactly these files and this statement."""
    if files_digest(folder, exclude=_STATEMENT_FILES) != wheel.files_digest:
        raise AdmissionRefused("The approved app folder already holds different files.")
    held_statement = folder / STATEMENT_FILE
    held_signature = folder / SIGNATURE_FILE
    if statement:
        if (not held_statement.is_file() or held_statement.read_bytes() != statement
                or not held_signature.is_file() or held_signature.read_bytes() != signature):
            raise AdmissionRefused("The approved app folder already holds a different signing statement.")
    elif held_statement.exists() or held_signature.exists():
        raise AdmissionRefused("The approved app folder already holds a signing statement.")
    return folder


def _named(approval: Approval, words: str) -> AdmissionRefused:
    return AdmissionRefused(f"The app {approval.name}: {words}")


_PUBLISHER_UNREADABLE = "its publisher is not written as plain text this check can read."


def _read_text(node: ast.expr, constants: dict[str, str]) -> str | None:
    """A plain-text value read as data: a string constant, string constants
    joined together, an f-string of string constants, or a name this file
    plainly assigns one of those. Anything else is unreadable here."""
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return node.value
    if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Add):
        left, right = _read_text(node.left, constants), _read_text(node.right, constants)
        return left + right if left is not None and right is not None else None
    if isinstance(node, ast.JoinedStr):
        parts = []
        for part in node.values:
            if isinstance(part, ast.Constant) and isinstance(part.value, str):
                parts.append(part.value)
            else:
                return None
        return "".join(parts)
    if isinstance(node, ast.Name):
        return constants.get(node.id)
    return None


def _string_constants(tree: ast.Module) -> dict[str, str]:
    """The names this file assigns plain text, read as data in any order."""
    assigned: dict[str, ast.expr] = {}
    for node in ast.walk(tree):
        if isinstance(node, ast.Assign):
            targets, value = node.targets, node.value
        elif isinstance(node, ast.AnnAssign) and node.value is not None:
            targets, value = [node.target], node.value
        else:
            continue
        for target in targets:
            if isinstance(target, ast.Name):
                assigned[target.id] = value
    constants: dict[str, str] = {}
    for _ in range(len(assigned) + 1):
        progressed = False
        for name, value in assigned.items():
            if name not in constants:
                text = _read_text(value, constants)
                if text is not None:
                    constants[name] = text
                    progressed = True
        if not progressed:
            break
    return constants


def _manifest_publisher(node: ast.Call, constants: dict[str, str]) -> str:
    """The publisher one Manifest call names, as data: a keyword constant, a
    name or joined words this file plainly assigns, or a dict literal unpacked
    into the call. A call whose publisher cannot be read that way refuses."""
    if node.args:
        raise AdmissionRefused(_PUBLISHER_UNREADABLE)
    named: str | None = None
    for keyword in node.keywords:
        if keyword.arg == "publisher":
            named = _read_text(keyword.value, constants)
            if named is None:
                raise AdmissionRefused(_PUBLISHER_UNREADABLE)
        elif keyword.arg is None:
            if not isinstance(keyword.value, ast.Dict):
                raise AdmissionRefused(_PUBLISHER_UNREADABLE)
            unpacked: str | None = None
            for key, value in zip(keyword.value.keys, keyword.value.values):
                if key is None:  # a nested unpacking could carry the publisher
                    raise AdmissionRefused(_PUBLISHER_UNREADABLE)
                if isinstance(key, ast.Constant) and key.value == "publisher":
                    unpacked = _read_text(value, constants)
                    if unpacked is None:
                        raise AdmissionRefused(_PUBLISHER_UNREADABLE)
            if unpacked is None:
                raise AdmissionRefused(_PUBLISHER_UNREADABLE)
            named = unpacked
    if named is None:
        raise AdmissionRefused(_PUBLISHER_UNREADABLE)
    return named


def _publisher_claim(packages: list[Path]) -> str | None:
    """The publisher a Manifest call in the folder's package names, read as
    data before import. Every Manifest call counts, in every spelling above:
    if any of them names our publisher the folder refuses, and a call whose
    publisher cannot be read as plain text refuses too, rather than passing
    as no claim found (the loaded manifest is still checked afterwards)."""
    claims: list[str] = []
    for package in packages:
        for path in sorted(package.rglob("*.py")):
            try:
                tree = ast.parse(path.read_text(encoding="utf-8"))
            except (OSError, UnicodeError, SyntaxError):
                continue
            constants = _string_constants(tree)
            for node in ast.walk(tree):
                if not isinstance(node, ast.Call):
                    continue
                func = node.func
                called = func.id if isinstance(func, ast.Name) else getattr(func, "attr", None)
                if called == "Manifest":
                    claims.append(_manifest_publisher(node, constants))
    return PUBLISHER if PUBLISHER in claims else (claims[0] if claims else None)


def verify_approved(folder: Path, approval: Approval, *, marked: bool,
                    bundled_names: frozenset[str]) -> VerifiedFolder:
    """Check one approved folder against its approval row, as data only.

    The distribution, name, version, manifest and files digests and the
    signature id must match the checked package; every file's digest is
    recomputed; a signed statement verifies against the shipped keys and
    revocations; the dependencies in its metadata must fit this engine; a
    bundled distribution, a bundled app name or our own publisher claimed
    from the folder refuses here, before the folder joins the import path.
    An unsigned approval (empty signature id) runs only in demo books (`marked`: the books were made as demo
    books)."""
    try:
        digest = files_digest(folder, exclude=_STATEMENT_FILES)
    except AdmissionRefused as exc:
        raise _named(approval, str(exc)) from exc
    if digest != approval.files_digest:
        raise _named(approval, "its files do not match the digest its approval binds.")
    try:
        infos = sorted(p for p in folder.iterdir() if p.is_dir() and p.name.endswith(".dist-info"))
        roots = [p for p in folder.iterdir() if p.is_dir() and not p.name.endswith(".dist-info")]
    except OSError:
        raise _named(approval, "its folder cannot be read.") from None
    if len(infos) != 1 or len(roots) != 1:
        raise _named(approval, "its folder must hold one top-level package and its distribution metadata.")
    dist_info = infos[0]

    def _folder_message(name: str) -> EmailMessage:
        try:
            content = (dist_info / name).read_bytes()
        except OSError:
            content = b""
        return _message({f"{dist_info.name}/{name}": content}, f"{dist_info.name}/{name}")

    try:
        distribution = canonicalize_name(_header(_folder_message("METADATA"), "Name"), validate=True)
        version = str(Version(_header(_folder_message("METADATA"), "Version")))
    except (AdmissionRefused, ValueError) as exc:
        raise _named(approval, "its distribution metadata is missing or malformed.") from exc
    if distribution != canonicalize_name(approval.distribution) or version != approval.version:
        raise _named(approval, "its distribution and version do not match its approval.")
    try:
        bundled = build_record().bundled
        installed = _engine_installation()
    except (BuildRecordBad, metadata.PackageNotFoundError) as exc:
        raise _named(approval, "this engine's build record cannot be read.") from exc
    if distribution in bundled:
        raise _named(approval, "it claims a bundled distribution.")
    try:
        entry_content = (dist_info / "entry_points.txt").read_bytes()
    except OSError:
        entry_content = b""
    try:
        entry_name, target = _app_entry_target(entry_content, roots[0].name)
    except AdmissionRefused as exc:
        raise _named(approval, str(exc)) from exc
    if entry_name != approval.name:
        raise _named(approval, "its entry point does not match its approval.")
    if canonicalize_name(entry_name) in bundled_names or entry_name == "core":
        raise _named(approval, "it claims a bundled app name.")
    try:
        _check_dependencies(_folder_message("METADATA"), bundled, installed)
    except AdmissionRefused as exc:
        raise _named(approval, str(exc)) from exc
    statement_obj: SigningStatement | None = None
    verified_signature_id = ""
    statement_path, signature_path = folder / STATEMENT_FILE, folder / SIGNATURE_FILE
    if not approval.signature_id:
        if statement_path.exists() or signature_path.exists():
            raise _named(approval, "its approval is unsigned but its folder carries a signing statement.")
        if not marked:
            raise _named(approval, "it is not signed, so it runs only in demo books.")
    else:
        if not statement_path.is_file() or not signature_path.is_file():
            raise _named(approval, "its signing statement is missing from its folder.")
        try:
            statement_bytes = statement_path.read_bytes()
            signature = signature_path.read_bytes()
        except OSError:
            raise _named(approval, "its signing statement cannot be read.") from None
        try:
            statement_obj = verify_signature(statement_bytes, signature, digest)
        except SignatureRefused as exc:
            if "revoked" in str(exc):
                raise RevokedApp(f"The app {approval.name}: {exc}") from exc
            raise _named(approval, str(exc)) from exc
        verified_signature_id = signature_id(signature)
        if verified_signature_id != approval.signature_id:
            raise _named(approval, "its signature does not match the signature id its approval binds.")
        if (statement_obj.distribution, statement_obj.name, statement_obj.version,
                statement_obj.manifest_digest, statement_obj.files_digest) != (
                canonicalize_name(approval.distribution), approval.name, approval.version,
                approval.manifest_digest, approval.files_digest):
            raise _named(approval, "its signing statement does not match its approval.")
    try:
        claim = _publisher_claim(roots)
    except AdmissionRefused as exc:
        raise _named(approval, str(exc)) from exc
    if claim == PUBLISHER:
        raise _named(approval, f"it claims our publisher {PUBLISHER!r}.")
    return VerifiedFolder(distribution, entry_name, version, digest, target, statement_obj,
                          verified_signature_id, statement_obj.key_id if statement_obj is not None else "")


# --- staged candidates: a checked copy waiting for its card ------------------
#
# The checks leave a copy in the staged root at
# `<root>/<candidate id>/app/` (the wheel's files), with the signing
# statement and signature beside it and one record file naming what was
# checked: the wheel check's digests and signature id, the card data the
# manifest check read and the trial that passed on a copy of the books.
# The card reads that record and the statement as
# data, with the folder off every import path, and checks the folder
# against the digests again; nothing in the folder runs.

STAGED_APPS_ENV = "ERPCLAW_STAGED_APPS"
CANDIDATE_FILE = "erpclaw-candidate.json"
_CANDIDATE_FOLDER = "app"
_SHA256 = re.compile(r"[0-9a-f]{64}")
_CARD_TEXT = ("name", "version", "adds", "sends", "publisher", "distribution", "tier", "key_header")
_CARD_TEXTS = ("network_hosts", "key_names", "slots", "planned_areas")


def staged_root() -> Path | None:
    """The one reader for the staged root: the folder a start option names
    (through `ERPCLAW_STAGED_APPS`), or None when this process has none."""
    value = os.environ.get(STAGED_APPS_ENV)
    return Path(value) if value else None


@dataclass(frozen=True)
class StagedCandidate:
    """One checked outside app waiting for its card, read as data."""

    candidate_id: str
    folder: Path
    distribution: str
    name: str
    version: str
    manifest_digest: str
    files_digest: str
    signature_id: str
    statement: SigningStatement
    statement_bytes: bytes
    signature: bytes
    card: dict
    trial_backup_digest: str


def _card_matches(card: object, *, distribution: str, name: str, version: str) -> bool:
    """Whether the manifest check's card data is whole and names this app and version."""
    if not isinstance(card, dict):
        return False
    if any(not isinstance(card.get(key), str) for key in _CARD_TEXT):
        return False
    if card.get("title") is not None and not isinstance(card.get("title"), str):
        return False
    if card.get("setup_action") is not None and not isinstance(card.get("setup_action"), str):
        return False
    if type(card.get("person_host")) is not bool:
        return False
    beside = card.get("beside", [])
    if not isinstance(beside, list) or any(
            not isinstance(entry, list) or len(entry) != 4 or any(not isinstance(value, str) for value in entry)
            for entry in beside):
        return False
    for key in _CARD_TEXTS:
        values = card.get(key)
        if not isinstance(values, list) or any(not isinstance(value, str) for value in values):
            return False
    return (canonicalize_name(card["distribution"]) == canonicalize_name(distribution)
            and card["name"] == name and card["version"] == version)


def stage_candidate(staging: Path, record: AdmissionRecord, card: dict, *, statement: bytes,
                    signature: bytes, staged_apps: Path, trial: object = None) -> str:
    """Stage a checked copy for its card and return the candidate ID the card takes.

    The folder must still match the signing record, the statement and
    signature must verify against it and name the same app, and the card
    data must name that app and version. `trial` is the `TrialResult` that
    `restore_upgrade.trial` returned for these exact files; without it nothing
    is staged. The copy stays off every import path; staging it runs none of
    its code."""
    from .restore_upgrade import TrialResult

    if not isinstance(record, AdmissionRecord):
        raise AdmissionRefused("Staging an app candidate needs the signing record from the wheel check.")
    try:
        digest = files_digest(staging)
        relative = [path.relative_to(staging).as_posix()
                    for parent, _, names in Path(staging).walk(on_error=_raise_walk_error)
                    for path in (parent / name for name in names)]
    except (AdmissionRefused, OSError) as exc:
        raise AdmissionRefused("The staged app cannot be read for its card.") from exc
    if digest != record.files_digest:
        raise AdmissionRefused("The staged app does not match the signing record.")
    try:
        signed = verify_signature(statement, signature, record.files_digest)
    except SignatureRefused as exc:
        raise AdmissionRefused(str(exc)) from exc
    if (signed.distribution, signed.name, signed.version, signed.manifest_digest, signed.files_digest) != (
            canonicalize_name(record.distribution), record.name, record.version,
            record.statement.manifest_digest, record.files_digest):
        raise AdmissionRefused("The signing statement does not match the signing record.")
    if signature_id(signature) != record.signature_id:
        raise AdmissionRefused("The signature does not match the signing record.")
    if not _card_matches(card, distribution=record.distribution, name=record.name, version=record.version):
        raise AdmissionRefused("The card data does not match the signing record.")
    if not (isinstance(trial, TrialResult) and trial.candidate == record.name
            and trial.candidate_files_digest == record.files_digest and record.name in trial.installs
            and _SHA256.fullmatch(trial.digest)):
        raise AdmissionRefused("Staging an app candidate needs a passed trial of these exact files "
                               "on a copy of the books.")
    candidate_id = uuid.uuid4().hex
    base = Path(staged_apps) / candidate_id
    written = False
    try:
        Path(staged_apps).mkdir(parents=True, exist_ok=True)
        if base.exists():
            raise AdmissionRefused("That app candidate ID is already staged.")
        for path in relative:
            target = base / _CANDIDATE_FOLDER / path
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes((Path(staging) / path).read_bytes())
        written = True
        (base / STATEMENT_FILE).write_bytes(statement)
        (base / SIGNATURE_FILE).write_bytes(signature)
        body = {"candidate_id": candidate_id, "distribution": record.distribution, "name": record.name,
                "version": record.version, "manifest_digest": record.statement.manifest_digest,
                "files_digest": record.files_digest, "signature_id": record.signature_id, "card": card,
                "trial": {"passed": True, "files_digest": record.files_digest, "backup_digest": trial.digest}}
        (base / CANDIDATE_FILE).write_bytes(json.dumps(body, sort_keys=True, separators=(",", ":")).encode())
    except AdmissionRefused:
        raise
    except OSError:
        if written or base.exists():
            shutil.rmtree(base, ignore_errors=True)
        raise AdmissionRefused("The checked app candidate cannot be staged.") from None
    return candidate_id


def read_staged_candidate(candidate_id: str, *, staged_apps: Path | None = None) -> StagedCandidate:
    """One staged candidate by its ID, checked as data: the record, the signed
    statement verified against its digests, and the folder's files digest
    recomputed. An unknown ID, a missing or failed check, or changed files
    or a changed record refuse here, before anything is imported."""
    if (refusal := outside_apps_refusal()) is not None:  # no card for an app that the next start would refuse
        raise AdmissionRefused(refusal)
    root = Path(staged_apps) if staged_apps is not None else staged_root()
    if root is None:
        raise AdmissionRefused("No checked app candidate folder is known, so no outside app can be added.")
    try:
        wanted = uuid.UUID(str(candidate_id)).hex
    except (ValueError, AttributeError, TypeError):
        raise AdmissionRefused("ERPClaw has no checked app candidate with that ID.") from None
    base = root / wanted
    record_path = base / CANDIDATE_FILE
    if not record_path.is_file():
        raise AdmissionRefused("ERPClaw has no checked app candidate with that ID.")
    try:
        body = json.loads(_read_bounded(record_path, MAX_WHEEL_BYTES,
                                        "The checked app candidate record cannot be read."))
        fields = {key: body[key] for key in ("candidate_id", "distribution", "name", "version",
                                             "manifest_digest", "files_digest", "signature_id", "card")}
    except (OSError, ValueError, KeyError, TypeError, RecursionError):
        raise AdmissionRefused("The checked app candidate record cannot be read.") from None
    if (fields["candidate_id"] != wanted
            or any(not isinstance(fields[key], str) for key in
                   ("distribution", "name", "version", "manifest_digest", "files_digest", "signature_id"))
            or not _SHA256.fullmatch(fields["manifest_digest"])
            or not _SHA256.fullmatch(fields["files_digest"])
            or not _SHA256.fullmatch(fields["signature_id"])):
        raise AdmissionRefused("The checked app candidate record cannot be read.")
    trial = body.get("trial")
    if not (isinstance(trial, dict) and trial.get("passed") is True
            and trial.get("files_digest") == fields["files_digest"]
            and isinstance(trial.get("backup_digest"), str) and _SHA256.fullmatch(trial["backup_digest"])):
        raise AdmissionRefused("The checked app candidate has no passed trial on a copy of the books.")
    statement_path, signature_path = base / STATEMENT_FILE, base / SIGNATURE_FILE
    if not statement_path.is_file() or not signature_path.is_file():
        raise AdmissionRefused("The checked app candidate signing statement is missing.")
    try:
        statement_bytes = _read_bounded(statement_path, MAX_WHEEL_BYTES,
                                        "The checked app candidate signing statement cannot be read.")
        signature = _read_bounded(signature_path, MAX_WHEEL_BYTES,
                                  "The checked app candidate signing statement cannot be read.")
    except OSError:
        raise AdmissionRefused("The checked app candidate signing statement cannot be read.") from None
    try:
        signed = verify_signature(statement_bytes, signature, fields["files_digest"])
    except SignatureRefused as exc:
        raise AdmissionRefused(str(exc)) from exc
    if (signed.distribution, signed.name, signed.version, signed.manifest_digest, signed.files_digest) != (
            canonicalize_name(fields["distribution"]), fields["name"], fields["version"],
            fields["manifest_digest"], fields["files_digest"]):
        raise AdmissionRefused("The signing statement does not match the checked app candidate record.")
    if signature_id(signature) != fields["signature_id"]:
        raise AdmissionRefused("The signature does not match the checked app candidate record.")
    if not _card_matches(fields["card"], distribution=fields["distribution"], name=fields["name"],
                         version=fields["version"]):
        raise AdmissionRefused("The checked app candidate card data is missing or does not match the checked app.")
    folder = base / _CANDIDATE_FOLDER
    try:
        digest = files_digest(folder)
    except AdmissionRefused as exc:
        raise AdmissionRefused("The checked app candidate files have changed since they were checked.") from exc
    if digest != fields["files_digest"]:
        raise AdmissionRefused("The checked app candidate files have changed since they were checked.")
    return StagedCandidate(wanted, folder, fields["distribution"], fields["name"], fields["version"],
                           fields["manifest_digest"], fields["files_digest"], fields["signature_id"],
                           signed, statement_bytes, signature, fields["card"], trial["backup_digest"])


def waiting_candidates(*, staged_apps: Path | None = None) -> tuple[StagedCandidate, ...]:
    """Every staged candidate that still passes its checks, in candidate ID order."""
    root = Path(staged_apps) if staged_apps is not None else staged_root()
    if root is None or not root.is_dir():
        return ()
    try:
        children = sorted((p for p in root.iterdir() if p.is_dir()), key=lambda p: p.name)
    except OSError:
        return ()
    found = []
    for child in children:
        try:
            found.append(read_staged_candidate(child.name, staged_apps=root))
        except AdmissionRefused:
            continue
    return tuple(found)


# --- the check command: one signed app file, three checks, one kept candidate -
#
# The app file is the wheel with its signing envelope (the statement text and
# the signature in hex) in the wheel zip comment: one file to ship and pick.
# Check 1 verifies the signature and stages the files off every import path.
# Checks 2 and 3 run in one child process: the app is loaded beside the
# installed apps, then its migrations run on a private copy of the books made
# from the owner's backup. This process makes the copy and drops it on every
# path; the child gets one open session on it and no login. Only a passed
# trial of these exact files keeps a candidate for the add-app card.

_APP_FILE_LIMIT = MAX_WHEEL_BYTES + 65536  # the wheel and the zip comment
_CHECK_FAILED = {
    "signature": "The signature check failed.",
    "manifest": "The check of what the app declares failed.",
    "trial": "The trial on a copy of your books failed.",
    "candidate": "The checked app could not be kept.",
}
NO_STAGED_WORDS = "No folder for checked apps is known, so no outside app can be checked."
_NO_REPLY = "The app check child exited without a valid reply."
_UNCONFIRMED = "ERPClaw could not confirm that the private copy of your books was removed."
_URL_PASSWORD = re.compile(r"([a-zA-Z][a-zA-Z0-9+.\-]*://[^\s:/?#@'\"]*:)[^\s@'\"]+@")


def app_file_signature(app_file: Path) -> tuple[bytes, bytes]:
    """The signing statement and signature carried in the app file's zip comment."""
    unreadable = "The app file cannot be read."
    try:
        if not Path(app_file).is_file():
            raise AdmissionRefused(unreadable)
        data = _read_bounded(Path(app_file), _APP_FILE_LIMIT, f"The app file exceeds {_APP_FILE_LIMIT} bytes.")
    except OSError:
        raise AdmissionRefused(unreadable) from None
    try:
        stream = BytesIO(data)
        _check_member_budget(stream, memoryview(data))  # before ZipFile reads the whole directory
        with zipfile.ZipFile(stream) as archive:
            envelope = json.loads(archive.comment.decode("utf-8"))
        if not isinstance(envelope, dict) or set(envelope) != {"statement", "signature"}:
            raise ValueError
        statement = envelope["statement"].encode("utf-8")
        signature = bytes.fromhex(envelope["signature"])
    except AdmissionRefused:
        raise
    except (AttributeError, TypeError, ValueError, RecursionError, OverflowError, EOFError, OSError,
            NotImplementedError, struct.error, zipfile.BadZipFile):
        raise AdmissionRefused("The app file carries no signing statement.") from None
    return statement, signature


def _shown(exc: BaseException) -> str:
    """A failure as one line fit to show, with any address password hidden."""
    return _URL_PASSWORD.sub(r"\1***@", " ".join(str(exc).split())) or type(exc).__name__


def _check_refused(step: str, words: str) -> dict:
    return {"ok": False, "step": step, "refusal": f"{_CHECK_FAILED[step]} {words}"}


@dataclass(frozen=True)
class _ChildRun:
    reply: dict | None
    words: str  # why there is no reply
    reached_trial: bool
    note: str  # about a private copy that stayed, or could not be confirmed gone


_TRIAL_LINE = "check 3 of 3: trial"
_COPY_OPEN = b"copy open\n"  # the child's first word: it holds its session, so the copy's login can close


class _Terminated(BaseException):
    """The terminate signal, raised in the check so that the run ends and its cleanup follows."""


class _Terminate:
    """A terminate signal that arrived during a check. It ends the run only inside `ends_the_run`; while the
    private copy is made or dropped it is noted, so neither is cut short."""

    def __init__(self):
        self.asked = False
        self._running = False

    def handle(self, signum, frame) -> None:
        first, self.asked = not self.asked, True
        if first and self._running:
            raise _Terminated

    @contextmanager
    def ends_the_run(self) -> Iterator[None]:
        self._running = True
        try:
            if self.asked:
                raise _Terminated
            yield
        finally:
            self._running = False


@contextmanager
def _terminate_after_cleanup() -> Iterator[_Terminate]:
    """Hold the terminate signal back until the block has cleaned up, then let it do what it would have done.

    Only the main thread may set a handler, and a process that ignores the signal goes on ignoring it; the
    block then runs with signal handling as it is. The earlier handler is back when the block ends."""
    terminate = _Terminate()
    previous = signal.getsignal(signal.SIGTERM)
    if threading.current_thread() is not threading.main_thread() or previous in (None, signal.SIG_IGN):
        yield terminate
        return
    signal.signal(signal.SIGTERM, terminate.handle)
    try:
        yield terminate
    finally:
        signal.signal(signal.SIGTERM, previous)
        if terminate.asked:
            signal.raise_signal(signal.SIGTERM)


def _run_check_child(request: dict, *, server_url: str, digest: str, timeout: float, say) -> _ChildRun:
    """Run the check child once on a private copy made here, forwarding its progress lines.

    This process never imports the app. It makes the copy and a login that opens it, waits until the child holds
    its one session on the copy, and closes that login before it sends the request that names the app. So no login
    to the books is in the child's input, frames, engine or environment at any time its app can run, and the
    owner's address is never sent. Whatever way the child ends, the copy and its role are dropped before this
    returns or raises, on a terminate signal too."""
    from .restore_upgrade import TrialCopy

    note = ""
    try:
        with _terminate_after_cleanup() as terminate:
            copy = TrialCopy(server_url, digest)
            try:
                with terminate.ends_the_run():
                    run = _talk_to_child(request, copy=copy, timeout=timeout, say=say)
            finally:
                left = copy.drop()
                if left:
                    note = f"A private copy of your books could not be removed ({', '.join(left)})."
                elif left is None:
                    note = _UNCONFIRMED
                if note:
                    say(note)
    except _Terminated:  # reached only when this process goes on after the signal
        raise AdmissionRefused(f"The app check was stopped. {note}".strip()) from None
    return replace(run, note=note)


def _talk_to_child(request: dict, *, copy, timeout: float, say) -> _ChildRun:
    try:
        proc = subprocess.Popen(
            [sys.executable, "-I", "-B", "-c",
             "import sys; from erpclaw_core.admission import _check_child_main; sys.exit(_check_child_main())"],
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
            env=_child_env(), close_fds=True,
        )
    except OSError:
        return _ChildRun(None, "The app check child cannot be started.", False, "")
    reached, spoke = threading.Event(), threading.Event()
    out: list[bytes] = []

    def _forward() -> None:
        for raw in proc.stderr:
            line = raw.decode("utf-8", "replace").rstrip("\n")
            if line == _TRIAL_LINE:
                reached.set()
            if line:
                say(line)

    def _listen() -> None:
        out.append(proc.stdout.readline())
        spoke.set()
        out.append(proc.stdout.read())

    readers = [threading.Thread(target=_forward, daemon=True), threading.Thread(target=_listen, daemon=True)]
    words = _NO_REPLY
    late = f"The app check timed out after {timeout:g} seconds and the child process was stopped."
    deadline = time.monotonic() + timeout
    try:
        for reader in readers:
            reader.start()
        try:
            proc.stdin.write(json.dumps(copy.login).encode() + b"\n")
            proc.stdin.flush()
            if not spoke.wait(timeout):
                words = late
            elif out[0] == _COPY_OPEN:
                copy.close_login()
                proc.stdin.write(json.dumps(request).encode())
            proc.stdin.close()
        except OSError:
            pass  # the child ended early; its missing reply says so
        try:
            proc.wait(timeout=max(deadline - time.monotonic(), 0))
        except subprocess.TimeoutExpired:
            words = late
    finally:
        if proc.poll() is None:
            proc.kill()
            proc.wait()
        for reader in readers:
            reader.join(timeout=5)
    said = b"".join(out)
    try:
        reply = json.loads(said.removeprefix(_COPY_OPEN).decode("utf-8"))
    except (ValueError, UnicodeDecodeError, RecursionError):
        reply = None
    if not isinstance(reply, dict) or not isinstance(reply.get("ok"), bool) or proc.returncode != 0:
        reply = None
    return _ChildRun(reply, words, reached.is_set(), "")


def _check_child_main() -> int:
    """The check child: open the private copy, then load the app beside the installed apps, read its card data
    and try its migrations on that copy. The copy's login comes on the first line of stdin, and the request
    only once that login is closed; one reply goes to stdout, progress to stderr."""
    from .admission_child import _card, load_candidate_set
    from .restore_upgrade import OpenCopy, trial

    # The reply has its own handle: nothing the app or a migration prints can join it.
    answer = os.fdopen(os.dup(1), "w", encoding="utf-8")
    sink = open(os.devnull, "w", encoding="utf-8")
    os.dup2(sink.fileno(), 1)
    sys.stdout = sink

    def say(line: str) -> None:
        print(line, file=sys.stderr, flush=True)

    step = "trial"
    try:
        copy = OpenCopy(json.loads(sys.stdin.readline()))
        answer.write(_COPY_OPEN.decode())
        answer.flush()
        request = json.loads(sys.stdin.read())  # comes after the copy's login is closed
        step = "manifest"
        record, asked = request["record"], request["trial"]
        card = _card(load_candidate_set(request))
        card["version"] = record["version"]  # the signed record's spelling of the same version
        step = "trial"
        say(_TRIAL_LINE)
        result = trial(
            Path(asked["backup"]), copy,
            candidate=AdmissionRecord(record["distribution"], record["name"], record["version"],
                                      record["files_digest"], SigningStatement(**request["statement"]),
                                      request["signature_id"]),
            timeout_seconds=asked["timeout"], progress=lambda line: say(f"trial: {line}"))
        reply = {"ok": True, "card": card, "trial": asdict(result)}
    except Exception as exc:  # noqa: BLE001 (every failure answers in words, never a bare exit)
        reply = {"ok": False, "step": step, "refusal": _shown(exc)}
    answer.write(json.dumps(reply) + "\n")
    answer.flush()
    return 0


def _backup_digest(backup: Path) -> str | None:
    """The digest a trial names this backup by, or None when its manifest cannot be read (the trial says why)."""
    from .backup import _digest as manifest_digest

    try:
        return manifest_digest(json.loads((backup / "MANIFEST.json").read_text(encoding="utf-8")))
    except (OSError, ValueError, RecursionError):
        return None


def run_check_app(app_file: Path, *, backup: Path, staged_apps: Path | None = None, server_url: str | None = None,
                  trial_timeout: float = 600.0, timeout: float | None = None, progress=None) -> dict:
    """Check one signed app file against the owner's backup; answer as data.

    On success the answer holds the kept candidate's ID and its card data; on
    refusal, the step that refused and words that name the check. The three
    checks run in order, and only a passed trial of these exact files keeps a
    candidate. Nothing is approved, the check writes neither the backup nor the books,
    and a refusal keeps nothing of this attempt.

    The check runs the app's code as your own system user, before you approve it. It runs in the child
    process, which is given no login to your books, but it is not a sandbox and can read what your user
    can read, password files included. If the PostgreSQL server lets local users in without a password,
    the app's code can open the books as their owner. The folder for checked apps
    and the approved apps folder come from their one readers. The books server
    address is the owner's when one is set, since the trial makes a database and a temporary role."""
    def say(line: str) -> None:
        if progress is not None:
            progress(line)

    refusal = outside_apps_refusal()
    if refusal is not None:
        return {"ok": False, "step": "build", "refusal": refusal}
    staged = Path(staged_apps) if staged_apps is not None else staged_root()
    if staged is None:
        return {"ok": False, "step": "setup", "refusal": NO_STAGED_WORDS}
    step, folder = "signature", None
    try:
        say("check 1 of 3: signature")
        approved = approved_root()
        statement, signature = app_file_signature(app_file)
        folder, record = check_signature(Path(app_file), statement, signature, approved_apps=approved or staged)

        step = "manifest"
        say("check 2 of 3: manifest")
        if approved is None:
            say("No approved apps folder is named, so the app is checked beside the bundled apps only.")
        checked = candidate_request(folder, record)
        url = (server_url or os.environ.get("ERPCLAW_MIGRATION_URL")
               or os.environ.get("ERPCLAW_DATABASE_URL"))
        if not url:
            return _check_refused("trial", "No books server address is set, so no copy can be made.")
        checked.update(statement=asdict(record.statement), signature_id=record.signature_id, trial={
            "backup": str(Path(backup).absolute()), "timeout": trial_timeout})
        digest = _backup_digest(Path(backup))
        try:
            run = _run_check_child(checked, server_url=url, digest=digest or "unread",
                                   timeout=trial_timeout + 180 if timeout is None else timeout, say=say)
        except Exception as exc:  # noqa: BLE001 (the copy could not be made or its login closed; it is dropped)
            return _check_refused("trial", " ".join([_shown(exc), *getattr(exc, "__notes__", ())]))
        if run.reached_trial:
            step = "trial"
        reply = run.reply
        if reply is not None and not reply["ok"]:
            said, words = reply.get("step"), reply.get("refusal")
            if said in ("manifest", "trial") and isinstance(words, str) and words:
                return _check_refused(said, f"{words} {run.note}".strip())
            reply = None
        if reply is None:
            return _check_refused(step, f"{run.words} {run.note}".strip())
        if run.note:
            return _check_refused("trial", run.note)

        step = "trial"
        passed = _passed_trial(reply.get("trial"))
        card = reply.get("card")
        if passed is None or not isinstance(card, dict) or not run.reached_trial or passed.digest != digest:
            return _check_refused("trial", "The app check gave no passed trial.")
        card.pop("beside", None)  # as in the manifest check: this process's to say
        if checked["beside"]:
            card["beside"] = checked["beside"]

        step = "candidate"
        if approved is not None:
            staged.mkdir(parents=True, exist_ok=True)
            _check_staging_location(staged.resolve(), approved)
        candidate_id = stage_candidate(folder, record, card, statement=statement, signature=signature,
                                       staged_apps=staged, trial=passed)
        return {"ok": True, "candidate_id": candidate_id, "card": card}
    except AdmissionRefused as exc:
        return _check_refused(step, str(exc))
    except Exception as exc:  # noqa: BLE001 (the caller reads one answer, whatever failed)
        return _check_refused(step, _shown(exc))
    finally:
        if folder is not None:
            shutil.rmtree(folder, ignore_errors=True)


def _passed_trial(data: object):
    """The trial result the child reported, or None when it reported none."""
    from .restore_upgrade import TrialResult

    try:
        return TrialResult(data["digest"], data["recorded"], data["migrated"], dict(data["installs"]),
                           data["candidate"], data["candidate_files_digest"])
    except (KeyError, TypeError, ValueError):
        return None
