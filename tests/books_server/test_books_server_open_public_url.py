"""The open page starts only when the listen address and the public
address are both loopback, on marked books.

The links the server makes start with ``ERPCLAW_BOOKS_PUBLIC_URL``. A public
address that is not loopback means the page is meant to be reached from
outside (a tunnel or a proxy in front of the loopback port), where the open
page would answer every card with no sign-in. The start check refuses it.
"""
from __future__ import annotations

import os

import pytest

from erpclaw_books_server.app import main
from erpclaw_books_server.settings import StartupRefused, check_open_mode
from erpclaw_core import door
from test_books_server_helpers import build_open, make_settings
from conftest import PG_URL

OUTSIDE = [
    "https://books-test.example.com",
    "http://books-test.example.com:8001",
    "http://10.0.0.5:8001",
    "http://0.0.0.0:8001",
    "http://192.168.1.20:8001",
    "http://127.0.0.1.nip.io:8001",
    "http://localhost.example.com:8001",
    "http://[2001:db8::1]:8001",
    "127.0.0.1:8001",
    "http://[::1:8001",
    "",
]

LOOPBACK = [
    "http://127.0.0.1:8001",
    "http://127.0.0.1",
    "https://127.0.0.1:8443",
    "http://127.0.0.2:8001",
    "http://localhost:8001",
    "http://LOCALHOST:8001",
    "http://[::1]:8001",
]


@pytest.mark.parametrize("public_url", OUTSIDE)
def test_open_page_refuses_an_outside_public_url(public_url):
    settings = make_settings(public_url=public_url)
    with pytest.raises(StartupRefused, match="ERPCLAW_BOOKS_PUBLIC_URL"):
        check_open_mode(settings, True)


@pytest.mark.parametrize("public_url", LOOPBACK)
def test_open_page_starts_on_a_loopback_public_url(public_url):
    check_open_mode(make_settings(public_url=public_url), True)


@pytest.mark.parametrize("public_url", OUTSIDE[:3])
def test_sign_in_mode_keeps_any_public_url(public_url):
    check_open_mode(make_settings(public_url=public_url, open_page=False), True)


def test_open_page_still_refuses_an_outside_listen_address():
    settings = make_settings(listen="0.0.0.0:8001", host="0.0.0.0", port=8001)
    with pytest.raises(StartupRefused, match="ERPCLAW_BOOKS_LISTEN"):
        check_open_mode(settings, True)


def test_open_page_still_refuses_unmarked_books():
    with pytest.raises(StartupRefused, match="mark"):
        check_open_mode(make_settings(), False)


def test_build_refuses_open_page_behind_an_outside_public_url(engine):
    owner = door.person(engine)
    with pytest.raises(StartupRefused, match="ERPCLAW_BOOKS_PUBLIC_URL"):
        build_open(engine, owner, public_url="https://books-test.example.com")
    built = build_open(engine, owner, public_url="http://127.0.0.1:8001")
    assert built.settings.open_page is True


def test_server_start_refuses_open_page_behind_an_outside_public_url(
        engine, monkeypatch, capsys):
    """The review's example: a loopback listen address, a public address
    of a tunnel. The server must not start."""
    monkeypatch.setenv("ERPCLAW_DATABASE_URL", PG_URL)
    monkeypatch.setenv("ERPCLAW_BOOKS_OPEN_PAGE", "1")
    monkeypatch.setenv("ERPCLAW_BOOKS_LISTEN", "127.0.0.1:8001")
    monkeypatch.setenv("ERPCLAW_BOOKS_PUBLIC_URL", "https://books-test.example.com")
    code = main(["--check"])
    out = capsys.readouterr().out
    assert code == 2
    assert "ERPCLAW_BOOKS_PUBLIC_URL" in out and "loopback" in out
    assert "open_page=on" not in out
