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

from erpclaw_core import door

TOOLS = ("A read tool answers at once. A change tool prepares a card, "
         "and a signed-in person answers it on the card page.")
#: Added to TOOLS when the loader is on. The loader's description holds the
#: same rule, so both places say it in the same words.
LOADER = ("Some tools are not loaded: load_tools names them, and you load one before "
          "you call it. Say that no tool fits only when your tool list, load_tools and "
          "switch_on_plugin all have nothing for what the person asks.")
SET_UP = "Books of {company}. Currency: {currency}. Books date: {today}. " + TOOLS
NOT_SET_UP = "The company is not set up yet. The only tool is set_up_company."


def build(engine, loader: bool = False) -> str:
    """The handshake text for these books, as they are now.

    Books without the test or demo mark get the text with no books data
    (no company, no currency, no books date): no consent can be live for a
    route that the handshake does not know. With the loader on, the two
    sentences of the loader follow the sentences of the tools.
    """
    info = door.books(engine)
    if not info["set_up"]:
        return NOT_SET_UP
    extra = " " + LOADER if loader else ""
    if not door.books_marked(engine):
        return TOOLS + extra
    return SET_UP.format(company=info["company"], currency=info["currency"],
                         today=info["today"]) + extra
