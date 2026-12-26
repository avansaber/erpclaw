"""An invoice to a customer with an open job says so when no line carries the job."""
from test_projects_time import Books, HARBOR

ITEM = {"item": "circuit board", "quantity": 1}


def _job_line(card):
    return [row["value"] for row in card["rows"] if row["label"] == "Job"]


def test_an_invoice_without_the_open_job_names_it(base_books):
    books = Books(base_books)
    books.start_projects()
    assert _job_line(books.card("create_invoice", customer="Hooli", items=[ITEM])) == []
    books.play("add_project", **HARBOR)
    plain = books.card("create_invoice", customer="Hooli", items=[ITEM])
    assert len(_job_line(plain)) == 1
    assert "Harbor" in _job_line(plain)[0] and "open job" in _job_line(plain)[0]
    other = books.card("create_invoice", customer="Initech", items=[ITEM])
    assert _job_line(other) == []
    tagged = books.card("create_invoice", customer="Hooli", items=[{**ITEM, "dimensions": {"Project": "Harbor"}}])
    assert _job_line(tagged) == []
    books.play("close_project", project="Harbor")
    assert _job_line(books.card("create_invoice", customer="Hooli", items=[ITEM])) == []
