"""No-money scenario for import_statement."""

CSV = "date,amount,description,reference\n2026-01-05,270.00,Bright Dental payment,PAY-7\n"


def import_statement(request, engine):
    return ({"account": "1100", "file_name": "january.csv", "content": CSV},
            "Import january.csv into 1100.")


NO_MONEY_SCENARIOS = {"import_statement": import_statement}
