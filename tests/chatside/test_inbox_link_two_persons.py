"""Two persons, one set of books: each header counts the cards that wait for that person's OK.

Ana keeps the books (view and draft): she may prepare a card and never
approve one. The owner approves. The header's inbox control, "Waiting for
your OK (N)", counts the cards in the books server's waiting answer that
wait for this person's OK: ``others`` (cards other people prepared that
this person may approve) and this person's own waiting cards that this
person may approve (the ``mine`` entries the answer does not mark
``approvable`` false). A card of one's own that waits for another person
is not counted.

The books server runs in signed-in mode on the demo books. Each person's
chat prepares through the books tools; each person signs in at the books
server and reads the waiting answer that the header reads through the
chat's /books proxy. The control is the patched source's own header
control, drawn under bun once for each person and step, with that
person's answer and csrf cookie.

1. Ana's chat prepares an invoice; it waits for another person.
   The owner's control shows (1); Ana's shows (0).
2. The owner's chat prepares a new customer; it waits for the owner.
   The owner's control shows (2); Ana's still shows (0).
3. The owner says Yes to Ana's invoice from the waiting list; it posts.
   The owner's control shows (1), the customer card; Ana's shows (0), and
   the invoice is under her done.
"""
from __future__ import annotations

import asyncio
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest
from mcp import Client
from sqlalchemy import select

REPO = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO / "tests" / "chatside"))
sys.path.insert(0, str(REPO / "tests" / "books_server"))

from _opencode_tree import PIN, make_tree, remove_tree, source_dir  # noqa: E402
from test_books_server_helpers import make_settings, meta, tool_payload  # noqa: E402

from erpclaw_books_server.app import build_app  # noqa: E402
from erpclaw_core import administration, door  # noqa: E402
from erpclaw_core import models as m  # noqa: E402

INVOICE = {"customer": "Acme Corporation", "items": [{"item": "Copper Wire", "quantity": "2"}]}
CUSTOMER = {"name": "Harbor Supplies"}

APP = Path("packages") / "app"
SUITE = Path("src") / "session" / "requests" / "books-inbox-link-answers.test.ts"

# Draws the header control once for each waiting answer in LINK_ANSWERS,
# with that person's csrf cookie and a books fetch that gives the answer
# for the waiting path, and writes what each control shows, and what it
# asked, to LINK_SHOWN.
CONTROL_SUITE = r"""
import { test } from "bun:test"
import { render } from "solid-js/web"
import { BOOKS_INBOX_PATH } from "./books-inbox"
import { BooksInboxLink } from "./books-inbox-link-control"
import type { BooksFetch } from "./books-sign-in"

;(window as unknown as { happyDOM?: { setURL(url: string): void } }).happyDOM?.setURL("http://localhost/")

type Answer = { key: string; csrf: string; body: unknown }
const SLOT = '[data-slot="erpclaw-inbox-link-count"]'

async function shownWithin(host: HTMLElement, ms: number): Promise<string | null> {
  const deadline = Date.now() + ms
  while (Date.now() < deadline) {
    const control = host.querySelector(SLOT)
    if (control) return control.textContent?.trim() ?? ""
    await new Promise((resolve) => setTimeout(resolve, 10))
  }
  return null
}

test("each person's header control from that person's waiting answer", async () => {
  const answers = JSON.parse(await Bun.file(process.env.LINK_ANSWERS ?? "").text()) as Answer[]
  const shown: Record<string, { text: string | null; asked: string[] }> = {}
  for (const answer of answers) {
    document.cookie = `erpclaw_csrf=${answer.csrf}; path=/`
    const asked: string[] = []
    const fetchBooks: BooksFetch = async (path, init) => {
      asked.push(`${init?.method ?? "GET"} ${path}`)
      return path === BOOKS_INBOX_PATH ? Response.json(answer.body) : new Response("{}", { status: 404 })
    }
    const host = document.createElement("div")
    document.body.appendChild(host)
    const dispose = render(() => BooksInboxLink({ fetchBooks, openInbox: () => {}, pollMs: 60000 }), host)
    try {
      shown[answer.key] = { text: await shownWithin(host, 5000), asked }
    } finally {
      dispose()
      host.remove()
      document.cookie = "erpclaw_csrf=; path=/; expires=Thu, 01 Jan 1970 00:00:00 GMT"
    }
  }
  await Bun.write(process.env.LINK_SHOWN ?? "", JSON.stringify(shown))
})
"""


def _bun() -> str:
    cand = Path.home() / ".bun" / "bin" / "bun"
    if cand.is_file():
        return str(cand)
    found = shutil.which("bun")
    if found:
        return found
    pytest.skip("bun is missing: the header control draw needs it")


@pytest.fixture(scope="module")
def draw_controls(tmp_path_factory):
    """The patched source with every patch, and a function that draws the
    header control for each given waiting answer under bun."""
    bun = _bun()
    src = source_dir()
    if not (src / "node_modules").is_dir():
        pytest.skip("opencode source folder has no installed packages")
    tree = tmp_path_factory.mktemp("opencode-inbox-link-two-persons") / "src"
    patches = sorted((REPO / "chatside" / "patches").glob("*.patch"), key=lambda p: p.name)
    make_tree(tree, PIN, patches)
    for rel in ["node_modules", *[f"packages/{p}/node_modules" for p in os.listdir(src / "packages")]]:
        link, target = tree / rel, src / rel
        if target.is_dir() and not link.exists():
            link.parent.mkdir(parents=True, exist_ok=True)
            link.symlink_to(target)
    app = tree / APP
    (app / SUITE).write_text(CONTROL_SUITE, encoding="utf-8")
    work = tmp_path_factory.mktemp("inbox-link-answers")

    def draw(answers: list[dict]) -> dict:
        given, shown = work / "answers.json", work / "shown.json"
        given.write_text(json.dumps(answers), encoding="utf-8")
        shown.unlink(missing_ok=True)
        env = dict(os.environ, LINK_ANSWERS=str(given), LINK_SHOWN=str(shown))
        r = subprocess.run(
            [bun, "test", "--conditions=browser", "--isolate",
             "--preload", "./happydom.ts",
             "--preload", "./src/session/requests/books-inbox-tsx-preload.ts",
             f"./{SUITE.as_posix()}"],
            cwd=app, capture_output=True, text=True, timeout=240, env=env)
        out = r.stdout + r.stderr
        assert r.returncode == 0, f"bun test failed:\n{out}"
        assert "1 pass" in out and "0 fail" in out, out
        return json.loads(shown.read_text(encoding="utf-8"))

    yield draw
    remove_tree(tree)


async def _call(app, method: str, path: str, body: dict | None = None,
                cookies: dict | None = None) -> tuple[int, list[str], bytes]:
    """One HTTP call to the books server's web program, with cookies."""
    messages: list = []
    raw = b"" if body is None else json.dumps(body).encode()
    headers = [(b"content-type", b"application/json"),
               (b"content-length", str(len(raw)).encode())]
    if cookies:
        headers.append((b"cookie", "; ".join(f"{k}={v}" for k, v in cookies.items()).encode()))
    scope = {"type": "http", "http_version": "1.1", "method": method, "scheme": "http",
             "path": path, "raw_path": path.encode(), "query_string": b"",
             "headers": headers, "client": ("testclient", 50000), "server": ("testserver", 80)}

    async def receive():
        nonlocal raw
        chunk, raw = raw, b""
        return {"type": "http.request", "body": chunk, "more_body": False}

    async def send(message):
        messages.append(message)

    await app(scope, receive, send)
    start = next(item for item in messages if item["type"] == "http.response.start")
    payload = b"".join(item.get("body", b"") for item in messages
                       if item["type"] == "http.response.body")
    set_cookies = [value.decode() for key, value in start.get("headers", [])
                   if key.decode().lower() == "set-cookie"]
    return start["status"], set_cookies, payload


async def _sign_in(app, engine, name: str) -> dict:
    with engine.begin() as conn:
        code = administration.mint_sign_in_code(conn, name, "owner")
    status, set_cookies, payload = await _call(
        app, "POST", "/api/sign-in", {"name": name, "code": code})
    assert status == 200, payload.decode()
    cookies = {}
    for line in set_cookies:
        key, value = line.split(";", 1)[0].strip().split("=", 1)
        cookies[key] = value.strip('"')
    assert {"erpclaw_session", "erpclaw_csrf"} <= set(cookies), cookies
    return cookies


async def _waiting(app, cookies: dict) -> dict:
    status, _, payload = await _call(app, "GET", "/api/waiting", None, cookies)
    assert status == 200, payload.decode()
    return json.loads(payload.decode())


def _bookkeeper(engine, name: str) -> dict:
    with engine.begin() as conn:
        company_id = conn.execute(select(m.company.c.id)).scalar_one()
        administration.add_principal(conn, name, ["view", "draft"], [company_id])
    return door.person(engine, name)


async def _books_steps(engine) -> list[dict]:
    """The three steps on the books; each person's waiting answer after each."""
    owner = door.person(engine)
    ana = _bookkeeper(engine, "Ana")
    chat_of = {"person": ana}
    built = build_app(engine, settings=make_settings(open_page=False),
                      person_resolver=lambda ctx: chat_of["person"])
    cookies = {name: await _sign_in(built.app, engine, name) for name in ("owner", "Ana")}
    answers: list[dict] = []

    async def read(step: int) -> dict:
        got = {}
        for name in ("owner", "Ana"):
            body = await _waiting(built.app, cookies[name])
            answers.append({"key": f"{name}-{step}", "csrf": cookies[name]["erpclaw_csrf"],
                            "body": body})
            got[name] = body
        return got

    # 1. Ana's chat prepares an invoice: it waits for another person.
    async with Client(built.mcp_server, mode="legacy") as chat:
        out = tool_payload(await chat.call_tool("create_invoice", dict(INVOICE),
                                                meta=meta("s-ana")))
    assert (out["kind"], out["waits_for"]) == ("card_waits", "another person"), out
    one = await read(1)
    assert one["owner"]["mine"] == []
    assert [c["prepared_by"] for c in one["owner"]["others"]] == ["Ana"]
    assert [(c["prepared_by"], c["approvable"]) for c in one["Ana"]["mine"]] == [("Ana", False)]
    assert one["Ana"]["others"] == []

    # 2. The owner's chat prepares a new customer: it waits for the owner.
    chat_of["person"] = owner
    async with Client(built.mcp_server, mode="legacy") as chat:
        out = tool_payload(await chat.call_tool("add_customer", dict(CUSTOMER),
                                                meta=meta("s-owner")))
    assert (out["kind"], out["waits_for"]) == ("card_waits", "you"), out
    two = await read(2)
    assert [(c["prepared_by"], c["approvable"]) for c in two["owner"]["mine"]] == [("owner", True)]
    assert [c["prepared_by"] for c in two["owner"]["others"]] == ["Ana"]
    assert two["Ana"]["others"] == []

    # 3. The owner says Yes to Ana's invoice from the waiting list: it posts.
    invoice = two["owner"]["others"][0]
    token = invoice["link"][len("/a/"):]
    status, _, payload = await _call(
        built.app, "POST", f"/api/cards/{token}/yes",
        {"csrf": cookies["owner"]["erpclaw_csrf"], "version": invoice["version"]},
        cookies["owner"])
    assert status == 200, payload.decode()
    assert json.loads(payload.decode())["state"] == "posted"
    three = await read(3)
    assert three["owner"]["others"] == []
    assert [c["action"] for c in three["owner"]["mine"]] == ["add_customer"]
    assert three["Ana"]["mine"] == []
    assert [(c["action"], c["state"]) for c in three["Ana"]["done"]] == [("create_invoice", "posted")]
    return answers


@pytest.mark.postgres_only("more than one person in one books file")
def test_each_header_counts_the_cards_that_wait_for_that_persons_ok(engine, draw_controls):
    answers = asyncio.run(_books_steps(engine))
    shown = draw_controls(answers)
    assert {key: got["asked"] for key, got in shown.items()} == {
        answer["key"]: ["GET /books/api/waiting"] for answer in answers}
    assert {key: got["text"] for key, got in shown.items()} == {
        "owner-1": "Waiting for your OK (1)", "Ana-1": "Waiting for your OK (0)",
        "owner-2": "Waiting for your OK (2)", "Ana-2": "Waiting for your OK (0)",
        "owner-3": "Waiting for your OK (1)", "Ana-3": "Waiting for your OK (0)",
    }
