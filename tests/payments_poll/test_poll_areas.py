"""The check's declarations: its poll, its places, and the gate's place.
"""
from __future__ import annotations

import pytest


@pytest.fixture
def books(engine, monkeypatch, tmp_path):
    from payments_poll_support import TODAY, ensure_on

    monkeypatch.setenv("ERPCLAW_TODAY", TODAY)
    ensure_on(engine)
    return engine


def test_poll_declaration_and_places(books):
    from erpclaw_books_server import areas
    from erpclaw_core.plugins import REGISTRY

    manifest = REGISTRY.plugins["payments"].manifest
    assert manifest.poll.read == "check_payments"
    assert manifest.poll.calls == 20
    assert manifest.poll.seconds == 120
    placed = manifest.tool_areas
    assert placed["check_payments"].area == "payments"
    assert placed["check_payments"].place == 30
    assert placed["list_provider_results"].area == "payments"
    assert placed["list_provider_results"].place == 50
    assert areas.area_of("check_payments") == "payments"
    assert areas.area_of("list_provider_results") == "payments"


def test_poll_input_takes_no_provider(books):
    from erpclaw_payments.poll import CheckInput

    assert CheckInput.model_validate({}).provider is None
