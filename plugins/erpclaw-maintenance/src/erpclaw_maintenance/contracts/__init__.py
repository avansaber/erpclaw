"""Inputs shared by the maintenance record cards."""
from typing import Annotated

from pydantic import Field

from erpclaw_core.common import Ctx
from erpclaw_core.contracts import Input

Name = Annotated[str, Field(min_length=1, max_length=200)]
Number = Annotated[str, Field(min_length=1, max_length=40)]
Note = Annotated[str, Field(max_length=500)]


class RecordInput(Input):
    def takes_no_date(self, ctx: Ctx) -> bool:
        return True
