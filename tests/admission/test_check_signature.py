"""Check a reviewed wheel as data before making any candidate files available."""

import hashlib
import json
import stat
import sys
import tomllib
from contextlib import nullcontext
from dataclasses import asdict
from pathlib import Path
from struct import pack_into
from types import SimpleNamespace
from zipfile import ZipInfo
from zlib import crc32

import pytest
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from wheels import (DIST_INFO, DISTRIBUTION, KEY_ID, MAKER, MANIFEST_DIGEST, NAME, SIGNED_AT, VERSION, build_wheel,
                    sign_wheel, trust_key, wheel_members)


@pytest.fixture
def locations(tmp_path):
    staging = tmp_path / "staging"
    staging.mkdir()
    approved = tmp_path / "approved"
    approved.mkdir()
    return {"approved_apps": approved, "staging_root": staging}


def test_a_signed_wheel_passes(tmp_path, monkeypatch, locations):
    """Wheel 1. The record binds all wheel files and the wheel names one matching entry point."""
    from erpclaw_core.admission import AdmissionRefused, check_signature, files_digest
    from erpclaw_core.app_signature import signature_id

    members = wheel_members()
    members[f"{DIST_INFO}/METADATA"] = members[f"{DIST_INFO}/METADATA"].rstrip() + b"\nRequires-Python: >=3.12,<3.13\n"
    members[f"{DIST_INFO}/WHEEL"] = members[f"{DIST_INFO}/WHEEL"].replace(b"py3-none-any", b"py2.py3-none-any")
    wheel = build_wheel(tmp_path / "reviewed.whl", [(f"{NAME}/", b""), *reversed(members.items())])
    statement, signature = sign_wheel(wheel, monkeypatch)
    staging, record = check_signature(wheel, statement, signature, **locations)
    assert staging.parent == locations["staging_root"]
    assert not staging.is_relative_to(locations["approved_apps"])
    assert all(not staging.is_relative_to(Path(p).resolve()) for p in sys.path)
    hashes = [[path, hashlib.sha256(content).hexdigest()] for path, content in sorted(members.items())]
    expected_digest = hashlib.sha256(json.dumps(hashes, separators=(",", ":")).encode()).hexdigest()
    assert files_digest(staging) == expected_digest
    assert asdict(record) == {
        "distribution": DISTRIBUTION, "name": NAME, "version": VERSION, "files_digest": expected_digest,
        "statement": {"distribution": DISTRIBUTION, "name": NAME, "version": VERSION,
                      "manifest_digest": MANIFEST_DIGEST, "files_digest": expected_digest,
                      "key_id": KEY_ID, "signed_at": SIGNED_AT, "maker": MAKER},
        "signature_id": signature_id(signature),
    }
    assert {p.relative_to(staging).as_posix(): p.read_bytes() for p in staging.rglob("*") if p.is_file()} == members

    for entries in (b"", b"[erpclaw.plugins]\ntip_jar = tip_jar:PLUGIN\nextra = tip_jar:PLUGIN\n"):
        members = wheel_members()
        members[f"{DIST_INFO}/entry_points.txt"] = entries
        build_wheel(wheel, members.items())
        with pytest.raises(AdmissionRefused, match="exactly one app entry point"):
            check_signature(wheel, statement, signature, **locations)

    for path, content, words in [
        ("METADATA", b"Metadata-Version: 2.1\nName: tip-jar\n", "metadata is missing or malformed"),
        ("WHEEL", b"Wheel-Version: 1.0\nRoot-Is-Purelib: false\n", "pure Python wheel"),
        ("entry_points.txt", b"[erpclaw.plugins]\ntip_jar = erpclaw_core:PLUGIN\n", "object in the wheel's package"),
        ("entry_points.txt", b"[erpclaw.plugins]\n; review\ntip_jar = tip_jar:PLUGIN\n", "malformed entry points"),
    ]:
        members = wheel_members()
        members[f"{DIST_INFO}/{path}"] = content
        build_wheel(wheel, members.items())
        with pytest.raises(AdmissionRefused, match=words):
            check_signature(wheel, statement, signature, **locations)
    assert list(locations["staging_root"].iterdir()) == [staging]


def test_a_changed_file_is_refused_and_nothing_is_kept(tmp_path, monkeypatch, locations):
    """Wheel 2. Changing either package data or distribution data breaks the review binding."""
    from erpclaw_core.admission import AdmissionRefused, check_signature

    wheel = build_wheel(tmp_path / "reviewed.whl")
    statement, signature = sign_wheel(wheel, monkeypatch)
    for path in (f"{NAME}/__init__.py", f"{DIST_INFO}/RECORD"):
        members = wheel_members()
        members[path] += b"\n"
        build_wheel(wheel, members.items())
        with pytest.raises(AdmissionRefused, match="The app files do not match the signing statement"):
            check_signature(wheel, statement, signature, **locations)
        assert not list(locations["staging_root"].iterdir())


@pytest.mark.parametrize(("metadata_file", "header"), [
    ("METADATA", b"Requires-Python: >=3.13"),
    ("METADATA", b"Requires-Python: later"),
    ("WHEEL", b"Tag: cp313-none-any"),
])
def test_the_wheel_supports_the_engine_python(tmp_path, locations, metadata_file, header):
    """Wheel 1. Refuse incompatible interpreter requirements and tags before checking the signature."""
    from erpclaw_core.admission import AdmissionRefused, check_signature

    members = wheel_members()
    path = f"{DIST_INFO}/{metadata_file}"
    members[path] = members[path].replace(b"Tag: py3-none-any\n", b"").rstrip() + b"\n" + header + b"\n\n"
    wheel = build_wheel(tmp_path / "outside.whl", members.items())
    with pytest.raises(AdmissionRefused, match="Python interpreter"):
        check_signature(wheel, b"", b"", **locations)
    assert not list(locations["staging_root"].iterdir())


def test_a_second_top_level_package_is_refused(tmp_path, locations):
    """Wheel 3. A second package and extra root files are both refused."""
    from erpclaw_core.admission import AdmissionRefused, check_signature

    for extra in ("another/__init__.py", "loose.py", f"{DISTRIBUTION}.data/purelib/loose.py"):
        wheel = build_wheel(tmp_path / "outside.whl", [*wheel_members().items(), (extra, b"")])
        with pytest.raises(AdmissionRefused, match="one top-level package"):
            check_signature(wheel, b"", b"", **locations)
        assert not list(locations["staging_root"].iterdir())


def test_native_code_and_bytecode_are_refused(tmp_path, locations):
    """Wheel 4. File hygiene checks both file names and native headers."""
    from erpclaw_core.admission import AdmissionRefused, check_signature

    for path, content, word in (("ext.so", b"", "native code"), ("data", b"MZ", "native code"),
                                ("__pycache__/app", b"", "bytecode cache"), ("main.pyc", b"", "bytecode cache")):
        wheel = build_wheel(tmp_path / "outside.whl", [*wheel_members().items(), (f"{NAME}/{path}", content)])
        with pytest.raises(AdmissionRefused, match=word):
            check_signature(wheel, b"", b"", **locations)
        assert not list(locations["staging_root"].iterdir())


def test_a_revoked_signature_is_refused(tmp_path, monkeypatch, locations):
    """Wheel 5. A revoked signature refuses before staging."""
    from erpclaw_core.admission import AdmissionRefused, check_signature
    from erpclaw_core.app_signature import signature_id

    wheel = build_wheel(tmp_path / "reviewed.whl")
    private = Ed25519PrivateKey.generate()
    statement, signature = sign_wheel(wheel, monkeypatch, private=private)
    trust_key(monkeypatch, private, revoked_signatures=[signature_id(signature)])
    with pytest.raises(AdmissionRefused, match="The app signature is revoked"):
        check_signature(wheel, statement, signature, **locations)
    assert not list(locations["staging_root"].iterdir())


def test_a_bundled_name_is_refused_before_import(tmp_path, monkeypatch, locations):
    """Wheel 6. Neither its metadata, its entry point, nor a trusted statement can claim a bundled identity."""
    from erpclaw_core import admission, plugins
    from erpclaw_core.admission import AdmissionRefused, check_signature

    wheel = build_wheel(tmp_path / "outside.whl")
    statement, signature = sign_wheel(wheel, monkeypatch, name="sales")
    with pytest.raises(AdmissionRefused, match="claims a bundled app name"):
        check_signature(wheel, statement, signature, **locations)

    members = wheel_members()
    entries = f"{DIST_INFO}/entry_points.txt"
    members[entries] = members[entries].replace(b"tip_jar =", b"sales =")
    build_wheel(wheel, members.items())
    with pytest.raises(AdmissionRefused, match="claims a bundled app name"):
        check_signature(wheel, b"", b"", **locations)

    installed = admission._engine_installation()
    sales = installed["erpclaw-sales"]
    running = plugins.load_plugins().plugins
    digests = {name: app.artifact_digest for name, app in running.items()}
    changed_digest = hashlib.sha256(b"changed sales package").hexdigest()
    assert changed_digest != digests["sales"]
    read_text = sales.read_text
    with monkeypatch.context() as patch:
        read_digest = plugins.artifact_digest
        patch.setattr(plugins, "artifact_digest", lambda path: (
            changed_digest if path.name == "erpclaw_sales" else read_digest(path)
        ))
        patch.setattr(running["sales"], "artifact_digest", digests["sales"])
        patch.setattr(sales, "read_text", lambda path: (
            "[erpclaw.plugins]\nrenamed = erpclaw_sales:PLUGIN\n" if path == "entry_points.txt" else read_text(path)
        ))
        patch.setattr(admission, "_engine_installation", lambda: installed)
        with pytest.raises(AdmissionRefused, match="claims a bundled app name"):
            check_signature(wheel, b"", b"", **locations)
        assert {name: app.artifact_digest for name, app in running.items()} == digests

    for sales_metadata in ({}, {"erpclaw-sales": SimpleNamespace(entry_points=[])}):
        incomplete = {name: dist for name, dist in installed.items() if name != "erpclaw-sales"} | sales_metadata
        with monkeypatch.context() as patch:
            patch.setattr(admission, "_engine_installation", lambda: incomplete)
            with pytest.raises(AdmissionRefused, match="installed app set is incomplete"):
                check_signature(wheel, b"", b"", **locations)

    members = wheel_members()
    metadata = f"{DIST_INFO}/METADATA"
    members[metadata] = members[metadata].replace(b"Name: tip-jar", b"Name: ErpClaw_Sales")
    build_wheel(wheel, [(name.replace(DIST_INFO, f"erpclaw_sales-{VERSION}.dist-info"), content)
                        for name, content in members.items()])
    with pytest.raises(AdmissionRefused, match="claims a bundled distribution"):
        check_signature(wheel, b"", b"", **locations)
    assert NAME not in sys.modules
    assert not list(locations["staging_root"].iterdir())


def test_a_dependency_outside_the_engine_is_refused(tmp_path, monkeypatch, locations):
    """Wheel 7. Dependencies and requested extras must be satisfied by the locked engine set."""
    from erpclaw_core import admission

    def wheel_requiring(requirement, filename="outside.whl"):
        members = wheel_members()
        path = f"{DIST_INFO}/METADATA"
        members[path] = members[path].removesuffix(b"\n") + b"Requires-Dist: " + requirement + b"\n\n"
        return build_wheel(tmp_path / filename, members.items())

    for requirement in (b"separate-app", b"pytest", b'pytest; python_version < "3"',
                        b"erpclaw-core @ https://example.com/core.whl", b"erpclaw-core>=9999", b"pydantic[email]",
                        b"pydantic[unknown-extra]"):
        with pytest.raises(admission.AdmissionRefused, match="dependency.*engine"):
            admission.check_signature(wheel_requiring(requirement), b"", b"", **locations)

    wheel = wheel_requiring(b"pyjwt[crypto]")
    private = Ed25519PrivateKey.generate()
    statement, signature = sign_wheel(wheel, monkeypatch, private=private)
    installed = admission._engine_installation()
    with monkeypatch.context() as patch:
        pydantic = installed["pydantic"]
        drifted = SimpleNamespace(version="2.14.2", requires=pydantic.requires, metadata=pydantic.metadata)
        patch.setattr(admission, "_engine_installation", lambda: installed | {"pydantic": drifted})
        with pytest.raises(admission.AdmissionRefused, match="dependency pydantic requires a different version"):
            admission.check_signature(wheel_requiring(b"pydantic==2.14.2", "pydantic.whl"), b"", b"", **locations)
    # Keep the release versions installed. Only the extra asks for a newer cryptography.
    pyjwt = installed["pyjwt"]
    crypto_extra = SimpleNamespace(version=pyjwt.version, metadata=pyjwt.metadata,
                                   requires=[*pyjwt.requires, 'cryptography>50.0.2; extra == "crypto"'])
    monkeypatch.setattr(admission, "_engine_installation", lambda: installed | {"pyjwt": crypto_extra})
    with pytest.raises(admission.AdmissionRefused, match="dependency cryptography requires a different version"):
        admission.check_signature(wheel, statement, signature, **locations)
    assert not list(locations["staging_root"].iterdir())

    wheel = wheel_requiring(b"pyjwt")
    statement, signature = sign_wheel(wheel, monkeypatch, private=private)
    staging, record = admission.check_signature(wheel, statement, signature, **locations)
    assert staging.is_dir() and record.name == NAME


def test_packaged_dependency_versions_match_the_release():
    """Wheel 7. Core carries the runtime pins for the platforms in the workspace lock."""
    from erpclaw_core.admission import _RELEASE_VERSIONS

    lock = Path(__file__).resolve().parents[2] / "uv.lock"
    rows = tomllib.loads(lock.read_text(encoding="utf-8"))["package"]
    packages = {row["name"]: row for row in rows}
    assert len(packages) == len(rows), "Multiple lock entries for one distribution need separate release pins"
    pending = [("erpclaw-workspace", "")]
    seen = set()
    while pending:
        name, extra = pending.pop()
        if (name, extra) in seen:
            continue
        seen.add((name, extra))
        row = packages[name]
        dependencies = row.get("dependencies", []) + row.get("optional-dependencies", {}).get(extra, [])
        for dependency in dependencies:
            pending.extend((dependency["name"], option) for option in ("", *dependency.get("extra", [])))
    assert _RELEASE_VERSIONS == {name: packages[name]["version"] for name, _ in seen if name != "erpclaw-workspace"}


def test_unsafe_paths_and_oversized_wheels_are_refused(tmp_path, monkeypatch, locations):
    """Wheel 8. Refuse unsafe paths, links, excess archive bytes, expanded bytes and members."""
    from erpclaw_core import admission

    assert admission.MAX_WHEEL_BYTES == 32 * 1024 * 1024
    assert admission.MAX_WHEEL_FILES == 2048
    link = ZipInfo(f"{NAME}/latest")
    link.create_system = 3
    link.external_attr = (stat.S_IFLNK | 0o777) << 16
    for path, words in [
        ("/absolute", "unsafe path"), ("C:/absolute", "unsafe path"), (f"{NAME}/../escape", "unsafe path"),
        (f"{NAME}/./data", "unsafe path"), (f"{NAME}//data", "unsafe path"), (f"{NAME}\\file", "unsafe path"),
        (f"{NAME}/one/COM1", "unsafe path"), (f"{NAME}/a" + "/b" * 65, "unsafe path"),
        (f"{NAME}/__init__.py", "duplicate path"), (f"{NAME}/__INIT__.py", "duplicate path"),
        (f"{NAME}/__init__.py/subfile", "both a file and a directory"),
        (link, "link or special file"),
    ]:
        with pytest.warns(UserWarning) if path == f"{NAME}/__init__.py" else nullcontext():
            wheel = build_wheel(tmp_path / "outside.whl", [*wheel_members().items(), (path, b"")])
        with pytest.raises(admission.AdmissionRefused, match=words):
            admission.check_signature(wheel, b"", b"", **locations)

    wheel = build_wheel(wheel, [*wheel_members().items(), (f"{NAME}/encoded-é.txt", b"")])
    wheel.write_bytes(wheel.read_bytes().replace("encoded-é".encode(), b"encoded-\xff\xff"))
    with pytest.raises(admission.AdmissionRefused, match="cannot be read as a ZIP archive"):
        admission.check_signature(wheel, b"", b"", **locations)

    with wheel.open("wb") as stream:
        stream.truncate(admission.MAX_WHEEL_BYTES + 1)
    with pytest.raises(admission.AdmissionRefused, match="wheel exceeds.*bytes"):
        admission.check_signature(wheel, b"", b"", **locations)

    monkeypatch.setattr(admission, "MAX_WHEEL_BYTES", 64 * 1024)
    wheel = build_wheel(wheel, [*wheel_members().items(), (f"{NAME}/large.txt", b"a" * (64 * 1024))])
    with pytest.raises(admission.AdmissionRefused, match="expanded wheel exceeds.*bytes"):
        admission.check_signature(wheel, b"", b"", **locations)

    # The declared size and checksum describe only a prefix of this member.
    path = f"{NAME}/large.txt"
    data = bytearray(wheel.read_bytes())
    entry = data.rindex(b"PK\x01\x02")
    assert data[entry + 46:entry + 46 + len(path)] == path.encode()
    pack_into("<I", data, entry + 16, crc32(b"a"))
    pack_into("<I", data, entry + 24, 1)
    wheel.write_bytes(data)
    with pytest.raises(admission.AdmissionRefused, match="cannot be read as a ZIP archive"):
        admission.check_signature(wheel, b"", b"", **locations)

    monkeypatch.setattr(admission, "MAX_WHEEL_FILES", len(wheel_members()))
    build_wheel(wheel, [*wheel_members().items(), (f"{NAME}/one-more.txt", b"")])
    with pytest.raises(admission.AdmissionRefused, match="wheel exceeds.*files"):
        admission.check_signature(wheel, b"", b"", **locations)

    # The central directory contains more members than the trailer reports.
    data = bytearray(wheel.read_bytes())
    trailer = data.rindex(b"PK\x05\x06")
    pack_into("<HH", data, trailer + 8, admission.MAX_WHEEL_FILES, admission.MAX_WHEEL_FILES)
    wheel.write_bytes(data)

    def unexpected_zip_file(*args, **kwargs):
        pytest.fail("ZipFile allocated member metadata before the member limit was checked")

    monkeypatch.setattr(admission.zipfile, "ZipFile", unexpected_zip_file)
    with pytest.raises(admission.AdmissionRefused, match="wheel exceeds.*files"):
        admission.check_signature(wheel, b"", b"", **locations)
    assert not list(locations["staging_root"].iterdir())


def test_no_candidate_code_is_imported(tmp_path, monkeypatch, locations):
    """Wheel 9. Stage inert bytes, never add an import path, and clean up a failed write."""
    from erpclaw_core.admission import AdmissionRefused, check_signature

    members = wheel_members()
    members[f"{NAME}/__init__.py"] = b"raise RuntimeError('the candidate ran')\n"
    wheel = build_wheel(tmp_path / "outside.whl", members.items())
    statement, signature = sign_wheel(wheel, monkeypatch)
    before = sys.path.copy()
    check_signature(wheel, statement, signature, **locations)
    assert NAME not in sys.modules
    assert sys.path == before

    approved = locations["approved_apps"]
    alias = tmp_path / "alias"
    alias.symlink_to(approved, target_is_directory=True)
    for root in (approved, alias, approved.with_name(approved.name.upper())):
        if root.exists():
            with pytest.raises(AdmissionRefused, match="outside the import paths and approved apps folder"):
                check_signature(wheel, statement, signature, **(locations | {"staging_root": root}))
            assert not list(approved.iterdir())
    with monkeypatch.context() as patch:
        patch.syspath_prepend(str(locations["staging_root"]))
        with pytest.raises(AdmissionRefused, match="outside the import paths and approved apps folder"):
            check_signature(wheel, statement, signature, **locations)

    kept = list(locations["staging_root"].iterdir())
    original_write = Path.write_bytes
    writes = []

    def failing_write(path, content):
        if writes:
            raise OSError("disk full")
        writes.append(path)
        return original_write(path, content)

    monkeypatch.setattr(Path, "write_bytes", failing_write)
    with pytest.raises(AdmissionRefused, match="could not stage"):
        check_signature(wheel, statement, signature, **locations)
    assert writes and not writes[0].exists()
    assert list(locations["staging_root"].iterdir()) == kept
