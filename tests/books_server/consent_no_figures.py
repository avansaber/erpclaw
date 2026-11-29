"""Search books figures in card values only, never in random ids.

``test_consent_card_holds_no_books_data`` failed by chance when a random hex
text held a books figure as a substring (for example the card id
``...cb548707e9c3`` holds ``4870``). This helper walks the parsed JSON of
the tool answer or the stored card and checks every string and number
value, except the values that are random or fixed by construction.

Skipped keys, read from the shapes:

- the tool answer (``card_waits`` with ``waits_for`` "you",
  ``cards.card_waits_you``): ``link`` (the public URL with the random page
  token), plus ``token`` and ``*_token`` when a token appears as its own
  key (for example ``page_token``);
- the stored card (the door card result, ``door._card_result``): ``card_id``
  (the random UUID), every digest field (``digest`` and ``*_digest``, here
  ``digest`` and ``fields.route_digest``, both hex), and the timestamps
  (``*_at``, here ``prepared_at``).

A figure is found as a whole amount in a string value (``4870``,
``4870.00`` and ``4,870.00`` all match the figure ``4870``; ``14870`` or
``a4870b`` do not), as an equal number value (``360`` matches the figure
``360``), and ``INV-`` (or ``INV-2026``) anywhere in a string value.
"""
from __future__ import annotations

import re
from decimal import Decimal, InvalidOperation

_AMOUNT_RE = re.compile(
    r"(?<![0-9A-Za-z_,])"
    r"(?:\d{1,3}(?:,\d{3})+(?:\.\d+)?|\d+(?:\.\d+)?)"
    r"(?![0-9A-Za-z_,])"
)
"""Amount-like tokens with word boundaries.

The lookarounds keep a figure inside a longer digit or word run from
matching (``14870``, ``a4870b``, hex ``cb548707e9c3``). The pattern itself
matches plain (``4870``), decimal (``4870.00``) and grouped (``4,870.00``)
forms; the caller compares numeric values, so all three equal ``4870``.
"""


def _is_skipped_key(key: str) -> bool:
    """Whether a dict key holds a random or fixed-by-construction value."""
    if key in ("link", "card_id"):
        return True
    if key == "token" or key.endswith("_token"):
        return True
    if key == "digest" or key.endswith("_digest"):
        return True
    if key.endswith("_at"):
        return True
    return False


def _as_decimal(text: str) -> Decimal | None:
    try:
        return Decimal(text.replace(",", ""))
    except InvalidOperation:
        return None


def _string_holds_figure(value: str, figure: str) -> bool:
    if figure.startswith("INV-"):
        return figure in value
    want = _as_decimal(figure)
    if want is None:
        return figure in value
    for match in _AMOUNT_RE.finditer(value):
        got = _as_decimal(match.group(0))
        if got is not None and got == want:
            return True
    return False


def _number_holds_figure(value: object, figure: str) -> bool:
    if figure.startswith("INV-"):
        return False
    want = _as_decimal(figure)
    if want is None:
        return False
    if isinstance(value, Decimal):
        got = value
    else:
        try:
            got = Decimal(str(value))
        except InvalidOperation:
            return False
    return got == want


def find_books_figures(obj: object, figures: tuple[str, ...] | list[str]) -> list[tuple[str, object, str]]:
    """Walk parsed JSON and return each (path, value, figure) hit.

    Every string and number value is checked, except the values under a
    skipped key (see the module docstring), whose whole subtree is left
    out. ``figures`` holds the books figures (``4870``) and markers
    (``INV-``, ``INV-2026``).
    """
    wanted = tuple(figures)
    hits: list[tuple[str, object, str]] = []

    def walk(node: object, path: str) -> None:
        if isinstance(node, dict):
            for key, item in node.items():
                if isinstance(key, str) and _is_skipped_key(key):
                    continue
                child = f"{path}.{key}" if path else str(key)
                walk(item, child)
        elif isinstance(node, (list, tuple)):
            for index, item in enumerate(node):
                walk(item, f"{path}[{index}]")
        elif isinstance(node, str):
            for figure in wanted:
                if _string_holds_figure(node, figure):
                    hits.append((path, node, figure))
        elif isinstance(node, bool):
            return
        elif isinstance(node, (int, float, Decimal)):
            for figure in wanted:
                if _number_holds_figure(node, figure):
                    hits.append((path, node, figure))

    walk(obj, "")
    return hits


def assert_no_books_figures(
    obj: object, figures: tuple[str, ...] | list[str], *, route: str | None = None
) -> None:
    """Assert that none of ``figures`` appears in the walked values."""
    hits = find_books_figures(obj, figures)
    assert not hits, (route, [(figure, path, value) for path, value, figure in hits[:5]])
