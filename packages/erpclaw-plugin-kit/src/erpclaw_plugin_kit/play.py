"""One scenario through the card path, by the door as a person meets it: the owner asks for the write, and the
card that comes back is approved, or declined for a refused card.

An answer that is not a card is a problem, with its text; so is an approval that does not post, or a refusal that
does not decline. The door reads no words of the person, so a scenario's words go no further than its own setup.
"""
from __future__ import annotations

from erpclaw_core import door


class CardProblem(Exception):
    """A scenario's card did not go through, with the door's own words."""


def owner(engine) -> dict:
    """The owner of the books, as the door names a person."""
    return door.person(engine)


def propose_card(engine, action: str, args: dict) -> dict:
    """Ask the door for the write as the owner; anything but a card is a `CardProblem`, with its text."""
    try:
        answer = door.act(engine, action, dict(args), owner(engine))
    except Exception as e:  # noqa: BLE001 - a request that fails is a problem, with its text
        raise CardProblem(f"{action}: the proposal failed: {e}") from e
    if answer.get("kind") != "card":
        raise CardProblem(f"{action}: the proposal failed: it came back {answer.get('kind')}: {answer.get('text')}")
    return answer


def approve_card(engine, card: dict, action: str = "") -> dict:
    """Approve the card as the owner; anything but a posted answer is a `CardProblem`, with its text."""
    name = action or card["card_id"]
    try:
        answer = door.approve(engine, card["card_id"], card["digest"], owner(engine))
    except Exception as e:  # noqa: BLE001 - an approval that fails is a problem, with its text
        raise CardProblem(f"{name}: the approval failed: {e}") from e
    if answer.get("kind") != "posted":
        raise CardProblem(f"{name}: the approval came back {answer.get('kind')}: {answer.get('text')}")
    return answer


def decline_card(engine, card: dict, action: str = "") -> dict:
    """Decline the card as the owner; anything but a declined answer is a `CardProblem`, with its text."""
    name = action or card["card_id"]
    try:
        answer = door.decline(engine, card["card_id"], owner(engine))
    except Exception as e:  # noqa: BLE001 - a refusal that fails is a problem, with its text
        raise CardProblem(f"{name}: the refusal failed: {e}") from e
    if answer.get("kind") != "declined":
        raise CardProblem(f"{name}: the refusal came back {answer.get('kind')}: {answer.get('text')}")
    return answer


def play(engine, action: str, args: dict) -> tuple[dict, dict]:
    """Ask for the scenario's write and approve its card: the card and the posted answer."""
    card = propose_card(engine, action, args)
    return card, approve_card(engine, card, action)
