"""A lead is read by its name as well as by its number."""
from test_lead_conversion import books, books_off  # noqa: F401  (fixtures)


def test_get_lead_takes_the_name_of_the_lead(books):
    ruth = books.save("add_lead", name="Ruth Okafor")["number"]
    books.save("add_lead", name="Dale Preston")
    assert books.read("get_lead", lead="Ruth Okafor")["number"] == ruth
    assert books.read("get_lead", lead="okafor")["number"] == ruth
    books.refuse("get_lead", "crm_unknown_lead", "There is no lead Nobody Here.", lead="Nobody Here")


def test_two_leads_that_fit_a_name_come_back_as_choices(books):
    first = books.save("add_lead", name="Ana Silva")["number"]
    second = books.save("add_lead", name="Ana Souza")["number"]
    answer = books.refuse("get_lead", "crm_number_ambiguous", lead="Ana")
    assert {c["label"] for c in answer["choices"]} == {first, second}
