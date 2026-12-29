"""When the approved apps of the books cannot be read, the refusal says why in a safe way.

The candidate is checked beside the apps already approved for these books. When the books cannot
be read, the refusal names the kind of the error. It never repeats the driver's own words, which can
hold the address of the books: a host, a user or a password.
"""

from __future__ import annotations

import pytest

from wheels import build_wheel, sign_wheel, wheel_members

_HOST = "127.0.0.1"
_PORT = "9"  # nothing answers on this port
_USER = "ledger_reader_x"
_PASSWORD = "Sesame-Not-Real-71"
_DATABASE = "books_nowhere"


def _staged(tmp_path, monkeypatch):
    from erpclaw_core.admission import check_signature

    staging = tmp_path / "staging"
    staging.mkdir()
    approved = tmp_path / "approved"
    approved.mkdir()
    wheel = build_wheel(tmp_path / "outside.whl", wheel_members().items())
    statement, signature = sign_wheel(wheel, monkeypatch)
    staged, record = check_signature(wheel, statement, signature, approved_apps=approved, staging_root=staging)
    # One app already approved for these books: the candidate must be checked beside it.
    (approved / "some-approved-app" / "1.0.0").mkdir(parents=True)
    monkeypatch.setenv("ERPCLAW_APPROVED_APPS", str(approved))
    return staged, record


def _refusal(staged, record) -> str:
    from erpclaw_core import admission

    assert admission._books_override is None
    with pytest.raises(admission.AdmissionRefused) as caught:
        admission.candidate_request(staged, record)
    return str(caught.value)


def test_books_that_do_not_answer_give_the_kind_of_the_error_and_no_address(tmp_path, monkeypatch):
    staged, record = _staged(tmp_path, monkeypatch)
    monkeypatch.setenv("ERPCLAW_DATABASE_URL",
                       f"postgresql+psycopg://{_USER}:{_PASSWORD}@{_HOST}:{_PORT}/{_DATABASE}")

    words = _refusal(staged, record)

    assert words.startswith("The apps already approved for these books cannot be read, so this app "
                            "cannot be checked beside them. The reason: OperationalError")
    assert words.endswith(".")
    for secret in (_HOST, _PORT + "/", _USER, _PASSWORD, _DATABASE, "postgresql", "connection"):
        assert secret not in words


def test_books_with_no_address_give_the_fixed_words_of_the_missing_address(tmp_path, monkeypatch):
    from erpclaw_core.db import NEEDS_POSTGRESQL

    staged, record = _staged(tmp_path, monkeypatch)
    monkeypatch.delenv("ERPCLAW_DATABASE_URL", raising=False)

    words = _refusal(staged, record)

    assert words == ("The apps already approved for these books cannot be read, so this app cannot be checked "
                     f"beside them. The reason: {NEEDS_POSTGRESQL} Set ERPCLAW_DATABASE_URL to the books' "
                     "postgresql:// URL.")
