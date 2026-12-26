"""Read the figures of a stored card: each row's text and the amounts recorded for it, in the order of the text.

A card reaches the store only after `check_card_amounts` has found every recorded amount in its string, in order.
So a row whose figures are all recorded is a row whose text and amounts agree; a row with figures that no amount
names shows as an empty list here.
"""
import json

from sqlalchemy import select

from erpclaw_core import models as m


def stored(engine, card_id: str) -> dict:
    with engine.connect() as conn:
        return json.loads(conn.scalar(select(m.approval.c.card_json).where(m.approval.c.id == card_id)))


def figures_of(card: dict, where: str, label: str = "") -> list[tuple[str, list[str]]]:
    """For each string of `where` ("lines", "books", "warnings") with the label: its text and its amounts."""
    out = []
    for index, item in enumerate(card[where]):
        row_label, text = item if where == "lines" else ("", item)
        if row_label == label:
            out.append((text, [a["value"] for a in card["amounts"] if (a["where"], a["index"]) == (where, index)]))
    return out


def row_figures(engine, card_id: str, label: str) -> list[tuple[str, list[str]]]:
    return figures_of(stored(engine, card_id), "lines", label)
