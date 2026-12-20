"""The consent check's answer of a stand-in books server.

The chat program asks the books server before every model request whether a live consent covers the request's route
(the books call ``check_consent``, never offered to the model). A stand-in books server stands for books that need no
consent (the test or demo mark), so it answers live, as the books server does there, and does not count the check
among the tool calls it records.
"""
from __future__ import annotations

import json

CHECK_TOOL = "check_consent"
LIVE = {"kind": "consent", "consent": "live"}


def is_check(params) -> bool:
    """Whether one tools/call is the chat program's consent check."""
    return getattr(params, "name", None) == CHECK_TOOL


def live_result():
    """The books server's answer to the check on books that need no consent."""
    from mcp.types import CallToolResult, TextContent

    return CallToolResult(content=[TextContent(type="text", text=json.dumps(LIVE))], is_error=False)
