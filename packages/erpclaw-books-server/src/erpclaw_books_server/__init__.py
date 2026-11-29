"""The books server: the door's actions as MCP tools, with an approval page.

One process serves the tool server at ``/mcp`` (Streamable HTTP, with
sessions), the approval page at ``/a/{token}`` and ``/api/cards/...``, and
``GET /health``. A read tool answers at once; a change tool makes a card,
asks the chat side to show the card's link, waits for the person's answer
on the page, and returns the outcome. The card id and digest never leave
this process.
"""
from __future__ import annotations
