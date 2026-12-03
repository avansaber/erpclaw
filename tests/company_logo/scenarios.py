"""The no-money scenario of setting the company logo from a held upload."""
from __future__ import annotations


def set_company_logo(request, engine):
    from io import BytesIO

    from PIL import Image

    from erpclaw_core import uploads
    from erpclaw_core.common import company_ctx

    buf = BytesIO()
    Image.new("RGB", (1, 1), color=(30, 120, 200)).save(buf, format="PNG")
    with engine.begin() as conn:
        uploads.hold(company_ctx(conn), "owner", "logo.png", buf.getvalue())
    return ({"file": "logo.png"}, "Set the company logo to logo.png.")


NO_MONEY_SCENARIOS = {"set_company_logo": set_company_logo}
