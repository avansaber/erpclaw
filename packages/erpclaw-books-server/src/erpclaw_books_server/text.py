"""The one short text the tool server says at the handshake.

The text is built for each connection from the books as they are then, so a
chat that opens after the set-up does not hear that the company is not set up.
On books with the test or demo mark it names the company, the books currency
and the books date. On other books it holds no value from the books: those go
to a hosted model only once a consent for its route is live, and the
handshake knows no route (the chat program sends the route with each tool
call). The server asks for it at each connection; this module only builds it.
"""
from __future__ import annotations

from erpclaw_core import common, db, dialect, dimensions, door, people
from erpclaw_core.administration import ROLE_SENTENCE
from erpclaw_core.common import Refusal

TOOLS = ("A read tool answers at once. A change tool prepares a card, "
         "and a signed-in person answers it on the card page.")
#: Added to TOOLS when the loader is on. The loader's description holds the
#: same rule, so both places say it in the same words.
LOADER = ("Some tools are not loaded: load_tools names them or their areas, and you load one before "
          "you call it. Say that no tool fits only when your tool list, load_tools and "
          "switch_on_plugin all have nothing for what the person asks.")
#: Said on every set-up books, with no value of the books in it.
ROLE_GENERAL = ("What a person may do depends on the role: viewer, bookkeeper, manager or owner. When the books "
                "refuse a person for the role, say that the role may not do it, and do not say that the program "
                "has no tool for it.")
ROLE_OF_PERSON = ("You act for {who}, who holds the role {role}. {sentence} When the person asks for what the role "
                  "may not do, say that the role may not do it and that a person with another role must, and do "
                  "not say that the program has no tool for it.")
ROLE_CUSTOM = ("You act for {who}, who holds a set of rights of their own: {rights}. For anything else, say that "
               "the person's rights do not cover it, and do not say that the program has no tool for it.")
#: Said when the books have a tag kind. It holds no value of the books.
TAGS = ("Books can tag income and cost lines with a job, a grant, a house or another kind. When you do not find a "
        "name, or a line is for one of them, look in list_dimensions.")
ONE_PERSON = "This is the one-file edition: it has one person only, the owner, and a second person cannot be added."
SET_UP = "Books of {company}. Currency: {currency}. Books date: {today}. " + TOOLS
NOT_SET_UP = "The company is not set up yet. The only tool is set_up_company."
#: Said at the end on books made as demo books, and nowhere else.
DEMO_BOOKS = "These are demo books for trying an app, not the books of a business."


def _role_words(engine, person: dict | None, marked: bool) -> str:
    """The sentence about the person's role. The role of a named person only on books with the test or demo mark;
    on other books the general sentence, which holds no value from the books."""
    if person is None or not marked or not person.get("id"):
        return ROLE_GENERAL
    try:
        with db.read_only(engine) as conn:
            ctx = common.company_ctx(conn)
            role = people.role_here(conn, person["id"], ctx.company_id)
            rights = sorted(people._rights_here(conn, person["id"], ctx.company_id))
    except (Refusal, KeyError):
        return ROLE_GENERAL
    who = person.get("name") or "the person"
    if role in ROLE_SENTENCE:
        return ROLE_OF_PERSON.format(who=who, role=role, sentence=ROLE_SENTENCE[role])
    return ROLE_CUSTOM.format(who=who, rights=", ".join(rights) or "none")


def _has_tags(engine) -> bool:
    try:
        with db.read_only(engine) as conn:
            return dimensions.any_kind(common.company_ctx(conn))
    except Refusal:
        return False


def _demo_books(engine) -> bool:
    """Whether these books were made as demo books (not whether they carry the plain mark)."""
    with db.read_only(engine) as conn:
        return db.demo_from_birth(conn)


def build(engine, loader: bool = False, person: dict | None = None) -> str:
    """The handshake text for these books, as they are now.

    Books without the test or demo mark get the text with no books data
    (no company, no currency, no books date): no consent can be live for a
    route that the handshake does not know. With the loader on, the two
    sentences of the loader follow the sentences of the tools.
    """
    info = door.books(engine)
    if not info["set_up"]:
        return NOT_SET_UP + (" " + DEMO_BOOKS if _demo_books(engine) else "")
    marked = door.books_marked(engine)
    extra = " " + _role_words(engine, person, marked)
    if _has_tags(engine):
        extra += " " + TAGS
    if dialect.is_sqlite(engine):
        extra += " " + ONE_PERSON
    if loader:
        extra += " " + LOADER
    if _demo_books(engine):
        extra += " " + DEMO_BOOKS
    if not marked:
        return TOOLS + extra
    return SET_UP.format(company=info["company"], currency=info["currency"],
                         today=info["today"]) + extra
