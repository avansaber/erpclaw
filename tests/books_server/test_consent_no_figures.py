"""The figure helper finds books data in values, never in random ids."""
from __future__ import annotations

import pytest

from consent_no_figures import assert_no_books_figures, find_books_figures


def test_finds_whole_amount_in_a_card_field():
    card = {
        "kind": "card",
        "card_id": "00e81a43-7602-4a86-9f4d-87d212eb1581",
        "digest": "a" * 64,
        "prepared_at": "2026-11-20T21:21:09Z",
        "fields": {"provider": "muse", "total": "4870.00"},
    }
    hits = find_books_figures(card, ("4870",))
    assert hits, "4870.00 in a field must match the figure 4870"
    assert any(path == "fields.total" and figure == "4870" for path, _, figure in hits)
    with pytest.raises(AssertionError):
        assert_no_books_figures(card, ("4870",), route="muse/muse-spark-1.3")


def test_finds_grouped_and_plain_amount_forms():
    assert find_books_figures({"v": "4,870.00"}, ("4870",))
    assert find_books_figures({"v": "4870"}, ("4870",))
    assert find_books_figures({"v": "Total 4,870.00 USD"}, ("4870",))
    assert find_books_figures({"v": "3170.00"}, ("3170",))
    assert find_books_figures({"v": "1340"}, ("1340",))
    assert find_books_figures({"v": "360.00"}, ("360",))


def test_ignores_a_figure_inside_a_longer_number_or_word():
    assert find_books_figures({"v": "14870"}, ("4870",)) == []
    assert find_books_figures({"v": "48701"}, ("4870",)) == []
    assert find_books_figures({"v": "a4870b"}, ("4870",)) == []
    assert find_books_figures({"v": "cb548707e9c3"}, ("4870",)) == []
    assert find_books_figures({"v": "1360"}, ("360",)) == []


def test_finds_an_invoice_number_in_a_row():
    card = {
        "kind": "card",
        "rows": [{"label": "Total", "value": "INV-2026-0001", "amounts": []}],
    }
    hits = find_books_figures(card, ("INV-",))
    assert hits, "INV-2026-0001 in a row must match INV-"
    assert any(path == "rows[0].value" for path, _, _ in hits)
    assert find_books_figures(card, ("INV-2026",))
    with pytest.raises(AssertionError):
        assert_no_books_figures(card, ("INV-",))


def test_finds_a_number_value():
    assert find_books_figures({"count": 360}, ("360",))
    assert find_books_figures({"count": 360.0}, ("360",))
    assert find_books_figures({"nested": [{"n": 4870}]}, ("4870",))
    assert find_books_figures({"count": 360}, ("4870",)) == []
    with pytest.raises(AssertionError):
        assert_no_books_figures({"count": 360}, ("360",))


def test_finds_nothing_when_4870_is_only_in_random_or_fixed_values():
    out = {
        "kind": "card_waits",
        "action": "consent_hosted_model",
        "waits_for": "you",
        "link": "http://127.0.0.1:8001/a/Xq4870EGpktUchrHHoZphfHbA-KQhJiHDspJn9UwWCbk",
        "text": "The card is ready. Open the link to answer. Then ask for the status.",
    }
    card = {
        "kind": "card",
        "card_id": "00e81a43-7602-4a86-9f4d-cb548707e9c3",
        "digest": "a37d4870bf239a698ad8c7352e0f1e7b0e3dcd974dd7c4187e823d83390ddcc5",
        "prepared_at": "2026-11-20T21:21:09Z",
        "fields": {
            "provider": "muse",
            "route_digest": "419a487073a53f76abdb5f8021152d93acdf7f2206a312ab6fdaa144260cab1a7bfd",
        },
        "rows": [{"label": "Details", "value": "api.meta.ai, muse-spark-1.3, muse", "amounts": []}],
    }
    figures = ("4870", "3170", "1340", "360", "INV-")
    assert find_books_figures(out, figures) == []
    assert find_books_figures(card, figures) == []
    assert_no_books_figures(out, figures, route="muse/muse-spark-1.3")
    assert_no_books_figures(card, figures, route="muse/muse-spark-1.3")


def test_still_ignores_a_whole_amount_inside_a_skipped_key():
    out = {"link": "http://127.0.0.1:8001/a/abc-4870-def", "text": "ok"}
    assert find_books_figures(out, ("4870",)) == []
    card = {
        "card_id": "00e81a43-4870-4a86-9f4d-87d212eb1581",
        "digest": "4870",
        "fields": {"route_digest": "see 4870 here", "provider": "muse"},
        "prepared_at": "4870",
        "title": "Use a hosted model",
    }
    assert find_books_figures(card, ("4870",)) == []
    assert find_books_figures({"page_token": "xx-4870-yy", "text": "ok"}, ("4870",)) == []
