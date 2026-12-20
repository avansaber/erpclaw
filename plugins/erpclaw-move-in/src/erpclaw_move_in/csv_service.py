"""The held CSV reader as a read service, for another app that imports a held file."""
from __future__ import annotations

from pydantic import Field

from erpclaw_core.common import Ctx
from erpclaw_core.contracts import Service, ServiceModel

from .csv_file import parse_csv
from .held import held_file


class ReadCsvIn(ServiceModel):
    file: str = Field(description="The name of the held upload to read.")


class CsvRowOut(ServiceModel):
    number: int
    cells: dict[str, str] = Field(default_factory=dict)


class ReadCsvOut(ServiceModel):
    header: list[str] = Field(default_factory=list)
    rows: list[CsvRowOut] = Field(default_factory=list)
    delimiter: str


def read_csv_fn(ctx: Ctx, inp: ReadCsvIn) -> dict:
    """A held upload parsed: its header, numbered rows of text cells and delimiter, with the reader's
    limits and refusals word for word."""
    parsed = parse_csv(held_file(ctx, inp.file))
    return {"header": list(parsed.header),
            "rows": [{"number": row.number, "cells": dict(row.cells)} for row in parsed.rows],
            "delimiter": parsed.delimiter}


SERVICE = Service("read_csv", "read", ReadCsvIn, ReadCsvOut, read_csv_fn)
SERVICES = [SERVICE]
