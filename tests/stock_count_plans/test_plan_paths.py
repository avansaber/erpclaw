"""The plan's card through the door, the books server's tool call, and a stand-in model."""
import asyncio
import json

from erpclaw_books_server import cards as cards_mod
from erpclaw_books_server import tools as tools_mod
from erpclaw_books_server.app import build_app
from erpclaw_books_server.settings import Settings
from erpclaw_core import door
from mcp import Client
from mcp.types import ElicitResult

from count_plan_helpers import DAY, opening, stocked, three_lines


def test_card_through_the_door(engine, monkeypatch):
    monkeypatch.setenv("ERPCLAW_TODAY", DAY)
    stocked(engine)
    opening(engine, three_lines())
    owner = door.person(engine)
    card = door.act(engine, "plan_stock_count", {"warehouse": "Main Warehouse"}, owner)
    assert card["kind"] == "card", card
    rows = {row["label"]: row["amounts"] for row in card["rows"]}
    assert rows["Circuit Board"] == ["40", "1200.00"]
    assert rows["Copper Wire"] == ["60", "1080.00"]
    assert rows["Motor Housing Unit"] == ["12", "792.00"]
    assert rows["Total"] == ["3072.00"]
    assert [(entry["field"], entry["value"]) for entry in card["filled_in"]] == [("date", "2026-11-15")]
    posted = door.approve(engine, card["card_id"], card["digest"], owner)
    assert posted["kind"] == "posted", posted
    assert posted["data"] == {"number": "CP-2026-00001"}
    assert posted["ledger"] == []


def _meta(session_id: str) -> dict:
    return {"ai.opencode/sessionID": session_id}


def _build_open(engine, person):
    from erpclaw_core.approvals import VALID_FOR

    settings = Settings(listen="127.0.0.1:8001", host="127.0.0.1", port=8001,
                        public_url="http://127.0.0.1:8001", tools=None,
                        link_request="auto", open_page=True, open_token="5" * 43)
    return build_app(engine, settings=settings, person_resolver=lambda ctx: person,
                     valid_for=VALID_FOR)


class _Elicitation:
    """An elicitation callback that records each request and answers one way."""

    def __init__(self, action: str = "accept"):
        self.action = action
        self.requests: list = []

    async def __call__(self, ctx, params):
        self.requests.append(params)
        return ElicitResult(action=self.action)


async def _wait_for(predicate, timeout: float = 10.0, step: float = 0.02):
    import time

    deadline = time.monotonic() + timeout
    while True:
        if predicate():
            return
        if time.monotonic() >= deadline:
            raise TimeoutError("waited too long")
        await asyncio.sleep(step)


def _newest_card(built, session_id: str):
    conv = tools_mod.conversation_id_from_meta(_meta(session_id))
    return built.store.newest_for(conv, cards_mod.utcnow())


async def _asgi(app, method: str, path: str, body: dict | None = None):
    data = b"" if body is None else json.dumps(body).encode()
    messages: list = []
    scope = {"type": "http", "http_version": "1.1", "method": method, "scheme": "http",
             "path": path, "raw_path": path.encode(), "query_string": b"",
             "headers": [(b"content-type", b"application/json"),
                         (b"content-length", str(len(data)).encode()),
                         (b"cookie", b"erpclaw_open=" + b"5" * 43)],
             "client": ("testclient", 50000), "server": ("testserver", 80)}

    async def receive(data=data):
        chunk, data = data, b""
        return {"type": "http.request", "body": chunk, "more_body": False}

    async def send(message):
        messages.append(message)

    await app(scope, receive, send)
    status = next(item["status"] for item in messages if item["type"] == "http.response.start")
    payload = b"".join(item.get("body", b"") for item in messages
                       if item["type"] == "http.response.body")
    return status, json.loads(payload.decode())


async def _call_and_approve(engine, args, session_id):
    """One tool call as the model makes it, approved on the page as the person does."""
    owner = door.person(engine)
    built = _build_open(engine, owner)
    elicit = _Elicitation("accept")
    async with Client(built.mcp_server, mode="legacy", elicitation_callback=elicit) as client:
        task = asyncio.ensure_future(client.call_tool("plan_stock_count", dict(args), meta=_meta(session_id)))
        await _wait_for(lambda: elicit.requests)
        card = _newest_card(built, session_id)
        assert card is not None and card.state == "waits"
        status, payload = await _asgi(built.app, "GET", f"/api/cards/{card.page_token}")
        assert status == 200
        assert payload["action"] == "plan_stock_count"
        status, answered = await _asgi(built.app, "POST", f"/api/cards/{card.page_token}/yes",
                                       {"version": payload["version"]})
        assert status == 200 and answered["state"] == "posted"
        result = await asyncio.wait_for(task, 15)
    assert result.is_error is False
    assert len(result.content) == 1 and result.content[0].type == "text"
    return json.loads(result.content[0].text)


def test_tool_call_through_the_books_server(engine, monkeypatch):
    async def scenario():
        monkeypatch.setenv("ERPCLAW_TODAY", DAY)
        stocked(engine)
        opening(engine, three_lines())
        out = await _call_and_approve(engine, {"warehouse": "Main Warehouse"}, "s-plan")
        assert out["kind"] == "posted" and out["action"] == "plan_stock_count"
        assert out["data"] == {"number": "CP-2026-00001"}

    asyncio.run(scenario())


def _stand_in_fill(sentence: str, schema: dict) -> dict:
    """A stand-in for the model: the one scripted sentence fills the required fields."""
    scripted = {"Plan the count of Main Warehouse.": {"warehouse": "Main Warehouse"}}
    if sentence not in scripted:
        raise AssertionError(f"the stand-in was given no script for {sentence!r}")
    args = scripted[sentence]
    assert set(schema["required"]) <= set(args)
    return args


def test_stand_in_model_finds_and_fills_the_tool(engine, monkeypatch):
    async def scenario():
        monkeypatch.setenv("ERPCLAW_TODAY", DAY)
        stocked(engine)
        opening(engine, three_lines())
        owner = door.person(engine)
        built = _build_open(engine, owner)
        async with Client(built.mcp_server, mode="legacy") as client:
            listed = await client.list_tools()
        offered = {tool.name: tool.input_schema for tool in listed.tools}
        assert "plan_stock_count" in offered
        args = _stand_in_fill("Plan the count of Main Warehouse.", offered["plan_stock_count"])
        out = await _call_and_approve(engine, args, "s-stand-in")
        assert out["kind"] == "posted" and out["action"] == "plan_stock_count"
        assert out["data"]["number"].startswith("CP-2026-")

    asyncio.run(scenario())
