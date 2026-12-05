"""Money scenario for the bank line entry the bank plugin posts."""

CSV = "date,amount,description,reference\n2026-10-05,-45.50,Office supplies,SEED-9\n"


def post_line_entry(request, engine):
    from erpclaw_core import approvals
    from erpclaw_core.plugins import REGISTRY

    card = approvals.propose(engine, REGISTRY.contracts["import_statement"],
                             {"account": "1100", "file_name": "october.csv",
                              "content": CSV})
    out = approvals.approve(engine, card.approval_id, card.digest)
    assert out.status == "committed", out
    return ({"account": "1100", "statement": "october.csv", "line_no": 1,
             "entry_kind": "expense", "to_account": "6300"},
            "Post the 45.50 office supplies line from october.csv as an expense.")


MONEY_SCENARIOS = {"post_line_entry": post_line_entry}
