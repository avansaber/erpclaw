"""The declarations a manifest makes about its plugin: where its contracts sit, what they own and what they need,
what its due work is, for a connector, what its poll reads, and which of its voucher types change what a party
is owed.

Every model is frozen and refuses unknown fields, like the manifest itself. Report and ExportFile are plain
objects, built like Metric: the manifest names them, the plugin carries them, and the loader checks the names
against the objects.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Callable, Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

NAME = r"[a-z][a-z0-9_]{1,39}"
NAME_COLUMN = r"^[a-z][a-z0-9_]*\.[a-z][a-z0-9_]*$"  # "<table>.<column>"


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class AreaDecl(_Strict):
    """An area this plugin owns in the tool index: its key, its words, its place."""

    key: str = Field(pattern=rf"^{NAME}$")
    words: str
    place: int


class ToolPlace(_Strict):
    """Where one of the plugin's contracts sits in the tool index: its area and its place in it."""

    area: str
    place: int


class PostingType(_Strict):
    """Whether a voucher type's lines move to another account, and the words when they do not.

    A protected type names what it is (`label`), how its undo reads (`undo`), and the contract that undoes it;
    `source` is what the control-account refusal names instead of "that document". `direct_lines_move` keeps a
    posting with no document id movable.
    """

    moves: Literal["protected", "movable"]
    label: str | None = None
    undo: str | None = None
    undo_action: str | None = None
    source: str | None = None
    direct_lines_move: bool = False

    @model_validator(mode="after")
    def _protected_needs_words(self) -> PostingType:
        if self.moves == "protected" and (not self.label or not self.undo):
            raise ValueError("a protected posting type needs its label and its undo")
        return self


class RoleDecl(_Strict):
    """An account role this plugin owns: its name, and the root type and normal side it fixes, if any."""

    name: str = Field(pattern=rf"^{NAME}$")
    root: str | None = None
    side: str | None = None

    @model_validator(mode="after")
    def _root_and_side_pair(self) -> RoleDecl:
        if (self.root is None) != (self.side is None):
            raise ValueError("root and side are both set or both empty")
        return self


class DocumentDecl(_Strict):
    """A numbered document this plugin declares: its kind, its number series, and the read service its model."""

    kind: str
    series: str
    model: str


@dataclass
class Report:
    name: str
    title: str
    build: Callable


@dataclass
class ExportFile:
    area: str
    file: str
    place: int
    build: Callable


class DueBatch(_Strict):
    """One batch card the shared daily run may prepare: the write contract that makes it, and the read
    contract that gates it (only a kind with due work gets a card)."""

    action: str = Field(pattern=rf"^{NAME}$")
    gate: str = Field(pattern=rf"^{NAME}$")


class DueWork(_Strict):
    """One due-work kind of a plugin: its read service, and the batch cards the run may prepare for it.

    A kind with no batch is read only: it is in the daily line, and the run prepares no card for it.
    """

    service: str = Field(pattern=rf"^{NAME}$")
    batches: list[DueBatch] = Field(default_factory=list)


class Poll(_Strict):
    """A connector's one poll: the read contract that fetches and stages findings, the outside calls it may
    make in one run, and the seconds one run may last."""

    read: str = Field(pattern=rf"^{NAME}$")
    calls: int = Field(ge=1, le=100)
    seconds: int = Field(ge=1, le=300)


class OwedSource(_Strict):
    """A voucher type of this plugin that may change what a party is owed: a line naming a party on the payable
    account (`side` "payable") or the receivable account (`side` "receivable"). The type is one of the plugin's
    voucher types, or one of them with ":reversal". `item` marks a payable type that opens a supplier's open item
    (never a reversal). Each (type, side) has one owner among the loaded plugins.

    The database keeps its own fixed lists of these types as a backstop, beside this declaration. A plugin that
    declares a new owed type widens that backstop in its own migration, as the sales branch did for its discount,
    write-off and refund; without it the database refuses the posting that the declaration allows.

    Given by name or by position: `OwedSource("supplier_bill", "payable", item=True)`.
    """

    voucher_type: str = Field(min_length=1, max_length=60)
    side: Literal["payable", "receivable"]
    item: bool = False

    def __init__(self, voucher_type: str | None = None, side: str | None = None, /, **data) -> None:
        if voucher_type is not None:
            data["voucher_type"] = voucher_type
        if side is not None:
            data["side"] = side
        super().__init__(**data)
