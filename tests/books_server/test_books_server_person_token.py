"""The owner makes a token and a code for a person.

On fresh made-up books. The tests run as owner, so the owner login is the
trial database URL. The code is checked through the engine tables, never
through the page sign-in (it runs in parallel).
"""
from __future__ import annotations

import os
import subprocess
import sys
from datetime import timezone

import pytest
from sqlalchemy import select

from erpclaw_books_server.users import main
from erpclaw_core import administration, principals
from erpclaw_core import models as m
from erpclaw_core.common import Refusal, now
from tests.conftest import PG_URL

TOKEN_PREFIX = "token: "
CODE_PREFIX = "code: "
MISSING_OWNER_URL = "ERPCLAW_OWNER_DATABASE_URL is not set. This command needs the owner login."


@pytest.fixture(autouse=True)
def owner_login(monkeypatch):
    monkeypatch.setenv("ERPCLAW_OWNER_DATABASE_URL", PG_URL)


@pytest.fixture
def ana(engine):
    """Ana on the trial books; returns her first API token."""
    with engine.begin() as conn:
        cid = conn.execute(select(m.company.c.id)).scalar_one()
        return administration.add_principal(conn, "Ana", ["view", "draft"], [cid])


def _no_address(text: str) -> None:
    assert "postgres" not in text and "://" not in text


def _secret(line: str, prefix: str, length: int) -> str:
    assert line.startswith(prefix)
    assert len(line) == len(prefix) + length
    return line[len(prefix):]


def _sign_in_row(conn, code: str):
    return conn.execute(select(m.principal_sign_in, m.principal.c.name).join(
        m.principal, m.principal_sign_in.c.principal_id == m.principal.c.id).where(
        m.principal_sign_in.c.code_sha256 == principals.code_digest(code))).mappings().one()


@pytest.mark.postgres_only("roles and grants")
def test_both_secrets(engine, ana, capsys):
    assert main(["--name", "Ana"]) == 0
    captured = capsys.readouterr()
    assert captured.err == ""
    _no_address(captured.out)
    lines = captured.out.splitlines()
    assert len(lines) == 2
    token = _secret(lines[0], TOKEN_PREFIX, 43)
    code = _secret(lines[1], CODE_PREFIX, 26)
    assert captured.out == f"{lines[0]}\n{lines[1]}\n"
    with engine.connect() as conn:
        assert principals.authenticate(conn, token)["name"] == "Ana"
        row = _sign_in_row(conn, code)
        assert row["name"] == "Ana"
        assert row["used_at"] is None
        expires = row["expires_at"]
        if expires.tzinfo is None:
            expires = expires.replace(tzinfo=timezone.utc)
        assert expires > now()


@pytest.mark.postgres_only("roles and grants")
def test_second_run_replaces_the_token(engine, ana, capsys):
    assert main(["--name", "Ana"]) == 0
    first = _secret(capsys.readouterr().out.splitlines()[0], TOKEN_PREFIX, 43)
    assert main(["--name", "Ana"]) == 0
    captured = capsys.readouterr()
    _no_address(captured.out)
    second = _secret(captured.out.splitlines()[0], TOKEN_PREFIX, 43)
    assert first != second
    with engine.connect() as conn:
        with pytest.raises(Refusal) as refused:
            principals.authenticate(conn, first)
        assert refused.value.code == "unauthenticated"
        assert principals.authenticate(conn, second)["name"] == "Ana"


@pytest.mark.postgres_only("roles and grants")
def test_code_only_keeps_the_token(engine, ana, capsys):
    assert main(["--name", "Ana", "--code-only"]) == 0
    captured = capsys.readouterr()
    assert captured.err == ""
    _no_address(captured.out)
    lines = captured.out.splitlines()
    assert len(lines) == 1
    code = _secret(lines[0], CODE_PREFIX, 26)
    with engine.connect() as conn:
        assert principals.authenticate(conn, ana)["name"] == "Ana"
        assert _sign_in_row(conn, code)["name"] == "Ana"


@pytest.mark.postgres_only("roles and grants")
def test_token_only_mints_no_code(engine, ana, capsys):
    assert main(["--name", "Ana", "--token-only"]) == 0
    captured = capsys.readouterr()
    assert captured.err == ""
    _no_address(captured.out)
    lines = captured.out.splitlines()
    assert len(lines) == 1
    token = _secret(lines[0], TOKEN_PREFIX, 43)
    with engine.connect() as conn:
        assert conn.execute(select(m.principal_sign_in.c.code_sha256)).scalars().all() == []
        assert principals.authenticate(conn, token)["name"] == "Ana"


@pytest.mark.postgres_only("roles and grants")
def test_unknown_person(engine, capsys):
    assert main(["--name", "Zed"]) == 1
    captured = capsys.readouterr()
    assert captured.out == ""
    assert captured.err == "There is no person called Zed.\n"
    _no_address(captured.err)
    with engine.connect() as conn:
        assert conn.execute(select(m.principal.c.id).where(
            m.principal.c.name == "Zed")).first() is None
        assert conn.execute(select(m.principal_sign_in.c.code_sha256)).scalars().all() == []


@pytest.mark.postgres_only("roles and grants")
def test_disabled_person(engine, ana, capsys):
    with engine.begin() as conn:
        administration.disable(conn, "Ana")
    assert main(["--name", "Ana"]) == 1
    captured = capsys.readouterr()
    assert captured.out == ""
    assert captured.err == "The person Ana is disabled.\n"
    with engine.connect() as conn:
        assert conn.execute(select(m.principal_sign_in.c.code_sha256)).scalars().all() == []


@pytest.mark.postgres_only("roles and grants")
def test_missing_owner_url_is_never_a_fallback(engine, monkeypatch, capsys):
    monkeypatch.delenv("ERPCLAW_OWNER_DATABASE_URL")
    monkeypatch.setenv("ERPCLAW_DATABASE_URL", PG_URL)
    assert main(["--name", "Ana"]) == 2
    captured = capsys.readouterr()
    assert captured.out == ""
    assert captured.err == f"{MISSING_OWNER_URL}\n"


@pytest.mark.postgres_only("roles and grants")
def test_runtime_url_is_never_read(engine, ana, monkeypatch, capsys):
    monkeypatch.setenv("ERPCLAW_DATABASE_URL", "postgresql://127.0.0.1:1/unused")
    assert main(["--name", "Ana"]) == 0
    captured = capsys.readouterr()
    assert captured.err == ""
    assert len(captured.out.splitlines()) == 2


def test_both_flags_and_missing_name_are_usage_errors(capsys):
    with pytest.raises(SystemExit) as both:
        main(["--name", "Ana", "--code-only", "--token-only"])
    assert both.value.code == 2
    with pytest.raises(SystemExit) as missing:
        main([])
    assert missing.value.code == 2
    captured = capsys.readouterr()
    assert captured.out == ""


@pytest.mark.postgres_only("roles and grants")
def test_module_form(engine, ana):
    env = dict(os.environ, ERPCLAW_DATABASE_URL="postgresql://127.0.0.1:1/unused")
    proc = subprocess.run([sys.executable, "-m", "erpclaw_books_server.users", "--name", "Ana"],
                          capture_output=True, text=True, env=env, timeout=180)
    assert proc.returncode == 0, proc.stderr
    assert proc.stderr == ""
    _no_address(proc.stdout)
    lines = proc.stdout.splitlines()
    assert len(lines) == 2
    token = _secret(lines[0], TOKEN_PREFIX, 43)
    code = _secret(lines[1], CODE_PREFIX, 26)
    with engine.connect() as conn:
        assert principals.authenticate(conn, token)["name"] == "Ana"
        assert _sign_in_row(conn, code)["name"] == "Ana"
