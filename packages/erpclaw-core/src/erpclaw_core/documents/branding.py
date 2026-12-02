"""The branding of a document: the company name, profile, paper and logo.

A plugin's model never carries the company. The hub reads it here, once per
render, from the same rows the company profile card maintains.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Literal

from sqlalchemy import select

from .. import models as m
from ..common import Ctx
from .. import files as file_store

PROFILE_COLUMNS = (
    "address_line1",
    "address_line2",
    "city",
    "postcode",
    "country",
    "email",
    "phone",
    "tax_number",
)

Paper = Literal["Letter", "A4"]


@dataclass(frozen=True)
class Branding:
    """What the renders need beside the model: the company name, its eight
    profile fields, the paper, and the logo bytes when one is set."""

    company_name: str
    profile: dict
    paper: Paper
    logo: bytes | None = None
    logo_sha256: str | None = None
    logo_media_type: str | None = None


def _paper(profile: dict) -> Paper:
    """Letter for a US profile, else A4."""
    return "Letter" if (profile.get("country") or "").strip().upper() == "US" else "A4"


def branding_from_dict(company_name: str, profile: dict) -> Branding:
    """The branding of a company name and a profile dict, with no connection:
    its eight profile fields, its paper, and no logo."""
    kept = {column: (profile or {}).get(column) for column in PROFILE_COLUMNS}
    return Branding(company_name=company_name, profile=kept, paper=_paper(kept))


def branding(ctx: Ctx) -> Branding:
    """The company's branding: its name, profile, paper (Letter for a US
    profile, else A4) and logo. With no logo set, the logo fields stay None
    and the renders match their no-logo bytes."""
    row = dict(
        ctx.conn.execute(select(m.company).where(m.company.c.id == ctx.company_id)).mappings().one()
    )
    profile = {column: row.get(column) for column in PROFILE_COLUMNS}
    paper = _paper(profile)
    wanted = row.get("logo_sha256")
    if not wanted:
        return Branding(company_name=ctx.company_name, profile=profile, paper=paper)
    found = ctx.conn.execute(
        select(m.file_object).where(
            m.file_object.c.company_id == ctx.company_id,
            m.file_object.c.voucher_type == "company_logo",
            m.file_object.c.voucher_id == ctx.company_id,
            m.file_object.c.sha256 == wanted,
        )
    ).mappings().first()
    if found is None:
        return Branding(company_name=ctx.company_name, profile=profile, paper=paper)
    data = file_store.get(ctx, found["id"])
    return Branding(
        company_name=ctx.company_name,
        profile=profile,
        paper=paper,
        logo=data,
        logo_sha256=found["sha256"],
        logo_media_type=found["media_type"],
    )
