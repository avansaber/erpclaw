from sqlalchemy import select

from erpclaw_core import door
from erpclaw_core.credentials import CREDENTIAL_REFUSED
from erpclaw_sales import tables

from open_items_helpers import INVOICE_MAP, hold_csv


def test_key_check_reads_what_the_invoice_card_does_not_show_of_the_file(engine):
    """An invoice card never shows a row's note, which the invoice line would keep: the check reads it all the same.
    The password is short words, which the upload check lets through."""
    note = "password: red fox"
    hold_csv(engine, "owner", "open.csv", (
        "Cust,Old,Orig,Due,Amt,Note\n"
        "Acme Corporation,QB-301,2025-12-10,2026-01-09,100.00,December balance\n"
        f"Hooli,QB-302,2025-12-10,2026-01-09,200.00,{note}\n"
    ).encode())
    owner = door.person(engine)
    out = door.act(engine, "import_movein_open_invoices", {
        "file": "open.csv", "source": "spreadsheet", "column_map": dict(INVOICE_MAP, Note="note"),
    }, owner)
    assert out["kind"] == "refusal" and out["code"] == "credential_refused", out
    assert out["text"] == f"open.csv, row 3, column 6. {CREDENTIAL_REFUSED}", out
    assert note not in str(out)
    with engine.connect() as conn:
        assert conn.execute(select(tables.invoice.c.id).where(
            tables.invoice.c.old_number.in_(["QB-301", "QB-302"]))).all() == []
