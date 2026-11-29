"""Money scenario for the manual journal the journal plugin posts."""


def record_journal(request, engine):
    return ({"memo": "Reclassify the October electricity top-up.",
             "lines": [{"account": "6200", "debit": "300.00"},
                       {"account": "1100", "credit": "300.00"}]},
            "Book a journal moving 300.00 from bank to electricity.")


MONEY_SCENARIOS = {"record_journal": record_journal}
