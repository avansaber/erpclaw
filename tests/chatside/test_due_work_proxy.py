"""The due-work routes through the one-origin proxy.

The proxy lists ``GET /api/due-work`` and ``POST /api/due-work/prepare``
with their methods, beside the eight routes it already lists; another
method on either answers 405, and nothing else is listed. Static checks
read the patch file; the bun check runs the proxy module from a patched
copy of the pinned source; the live check serves the built program
against a stub books server.
"""
from __future__ import annotations

import os
import re
import shutil
import subprocess
import sys
import threading
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO))
sys.path.insert(0, str(REPO / "tests" / "chatside"))

from test_books_proxy import (  # noqa: E402
    _request,
    _resolve_chat_binary,
    _start_serve,
    _stop,
    _StubBooks,
)
from test_chatside_route_header import _resolve_source_dir  # noqa: E402

from _opencode_tree import make_tree, remove_tree  # noqa: E402

PATCHES = REPO / "chatside" / "patches"
PATCH = PATCHES / "12-erpclaw-books-proxy.patch"
PROXY_FILE = "packages/cli/src/services/books-proxy.ts"
PROXY_TEST = "packages/cli/src/services/books-proxy.test.ts"

PIN = (REPO / "chatside" / "PIN").read_text(encoding="utf-8").strip()

WANT = [
    ("POST", "/api/sign-in"),
    ("POST", "/api/sign-out"),
    ("GET", "/api/me"),
    ("GET", "/api/waiting"),
    ("GET", "/api/due-work"),
    ("POST", "/api/due-work/prepare"),
    ("GET", "/api/cards/{token}"),
    ("POST", "/api/cards/{token}/yes"),
    ("POST", "/api/cards/{token}/no"),
    ("POST", "/api/cards/{token}/change"),
]


def _run(argv, **kwargs):
    r = subprocess.run(argv, capture_output=True, text=True, **kwargs)
    assert r.returncode == 0, f"{' '.join(argv)} failed: {r.stderr.strip()}"
    return r


def _section(name: str) -> str:
    """The part of the patch file that changes one file."""
    out: list[str] = []
    inside = False
    for line in PATCH.read_text(encoding="utf-8").splitlines():
        if line.startswith("diff --git "):
            inside = line.endswith(f" b/{name}")
            continue
        if inside:
            out.append(line)
    assert out, f"{PATCH.name} changes no {name}"
    return "\n".join(out)


def _added(name: str) -> list[str]:
    return [line[1:] for line in _section(name).splitlines()
            if line.startswith("+") and not line.startswith("+++")]


def test_allow_list_holds_both_due_work_routes_and_nothing_else():
    added = "\n".join(_added(PROXY_FILE))
    start = added.index("export const ALLOW_LIST")
    block = added[start:added.index("\n]", start)]
    routes = re.findall(r'\{ method: "([A-Z]+)", pattern: "([^"]+)" \}', block)
    assert routes == WANT, routes


def test_patch_test_pins_both_due_work_routes():
    added = "\n".join(_added(PROXY_TEST))
    for pin in ('{ method: "GET", pattern: "/api/due-work" }',
                '{ method: "POST", pattern: "/api/due-work/prepare" }',
                'checkAllowList("/api/due-work", "POST")).toBe("method-not-allowed")',
                'checkAllowList("/api/due-work/prepare", "GET")).toBe("method-not-allowed")',
                "for (const route of ALLOW_LIST)"):
        assert pin in added, pin


def _resolve_bun() -> str:
    found = shutil.which("bun")
    if found:
        return found
    cand = Path.home() / ".bun" / "bin" / "bun"
    if cand.is_file():
        return str(cand)
    pytest.skip("bun is missing: the proxy bun check needs it")


CHECK = """import { describe, expect, test } from "bun:test"
import {
  ALLOW_LIST,
  allowedMethodFor,
  answerBooksRequest,
  checkAllowList,
} from "./books-proxy"

describe("due-work routes through the proxy", () => {
  test("both routes are listed with their methods, and nothing else", () => {
    expect(ALLOW_LIST).toContainEqual({ method: "GET", pattern: "/api/due-work" })
    expect(ALLOW_LIST).toContainEqual({ method: "POST", pattern: "/api/due-work/prepare" })
    // Ten of the proxy's own list, and the card photo and the upload routes of the receipt photo patch.
    expect(ALLOW_LIST).toHaveLength(12)
  })

  test("both routes pass with their methods", () => {
    expect(checkAllowList("/api/due-work", "GET")).toBe("allow")
    expect(checkAllowList("/api/due-work/prepare", "POST")).toBe("allow")
    expect(allowedMethodFor("/api/due-work")).toBe("GET")
    expect(allowedMethodFor("/api/due-work/prepare")).toBe("POST")
  })

  test("another method is refused as such", () => {
    expect(checkAllowList("/api/due-work", "POST")).toBe("method-not-allowed")
    expect(checkAllowList("/api/due-work", "PUT")).toBe("method-not-allowed")
    expect(checkAllowList("/api/due-work/prepare", "GET")).toBe("method-not-allowed")
    expect(checkAllowList("/api/due-work/prepare", "DELETE")).toBe("method-not-allowed")
  })

  test("near paths stay unknown", () => {
    for (const rest of [
      "/api/due-work/",
      "/api/due-work/extra",
      "/api/due-work/prepare/extra",
      "/api/due-works",
    ]) {
      expect(checkAllowList(rest, "GET")).toBe("not-found")
      expect(checkAllowList(rest, "POST")).toBe("not-found")
    }
  })

  test("both routes pass to the fixed target; another method makes no request", async () => {
    const calls: Array<{ url: string; init: RequestInit }> = []
    const impl = (async (url: unknown, init?: RequestInit) => {
      calls.push({ url: String(url), init: init ?? {} })
      return Response.json({ line: "3 recurring invoices are due today." })
    }) as typeof fetch
    const answered = await answerBooksRequest(
      "/books/api/due-work", "GET", new Headers(), undefined, "http://127.0.0.1:8101", impl,
    )
    expect(answered.status).toBe(200)
    const prepared = await answerBooksRequest(
      "/books/api/due-work/prepare", "POST",
      new Headers({ "content-type": "application/json", "x-csrf": "csrf-value" }),
      new TextEncoder().encode("{}").buffer as ArrayBuffer,
      "http://127.0.0.1:8101", impl,
    )
    expect(prepared.status).toBe(200)
    expect(calls.map((call) => call.url)).toEqual([
      "http://127.0.0.1:8101/api/due-work",
      "http://127.0.0.1:8101/api/due-work/prepare",
    ])
    expect(calls[1]?.init.method).toBe("POST")
    expect((calls[1]?.init.headers as Headers).get("x-csrf")).toBe("csrf-value")
    const refused = await answerBooksRequest(
      "/books/api/due-work", "POST", new Headers(), undefined, "http://127.0.0.1:8101", impl,
    )
    expect(refused.status).toBe(405)
    expect(refused.headers.get("allow")).toBe("GET")
    const refusedPrepare = await answerBooksRequest(
      "/books/api/due-work/prepare", "GET", new Headers(), undefined, "http://127.0.0.1:8101", impl,
    )
    expect(refusedPrepare.status).toBe(405)
    expect(refusedPrepare.headers.get("allow")).toBe("POST")
    expect(calls).toHaveLength(2)
  })
})
"""


@pytest.fixture(scope="module")
def patched_tree(tmp_path_factory):
    dst = tmp_path_factory.mktemp("opencode-due-work-proxy") / "src"
    make_tree(dst, PIN)
    patches = sorted(PATCHES.glob("*.patch"), key=lambda p: p.name)
    assert PATCH in patches
    for one in patches:
        _run(["git", "-C", str(dst), "apply", str(one)])
    yield dst
    remove_tree(dst)


def test_bun_both_routes_pass_with_their_methods(patched_tree):
    """The proxy module from the patched tree: both due-work routes pass
    with their methods to the fixed target, another method answers 405
    with no request, and near paths stay unknown."""
    bun = _resolve_bun()
    src = _resolve_source_dir()
    if not (src / "node_modules").is_dir():
        pytest.skip("opencode source folder has no installed packages")
    for rel in ["node_modules", *[f"packages/{p}/node_modules"
                                   for p in os.listdir(src / "packages")]]:
        link, target = patched_tree / rel, src / rel
        if target.is_dir() and not link.exists():
            link.parent.mkdir(parents=True, exist_ok=True)
            link.symlink_to(target)
    check = patched_tree / "packages" / "cli" / "src" / "services" / "due-work-proxy-check.test.ts"
    check.write_text(CHECK, encoding="utf-8")
    env = dict(os.environ)
    env["PATH"] = os.path.dirname(bun) + os.pathsep + env.get("PATH", "")
    try:
        r = subprocess.run([bun, "test", "src/services/due-work-proxy-check.test.ts"],
                           cwd=str(patched_tree / "packages" / "cli"),
                           capture_output=True, text=True, timeout=300, env=env)
    finally:
        check.unlink(missing_ok=True)
    out = r.stdout + r.stderr
    assert r.returncode == 0, f"bun test failed:\n{out[-4000:]}"
    assert "5 pass" in out, out[-2000:]
    assert "0 fail" in out, out[-2000:]


@pytest.fixture(scope="module")
def served(tmp_path_factory):
    """Serve pointed at a stub books server, with its output drain."""
    chat_path = _resolve_chat_binary()
    trial_dir = str(tmp_path_factory.mktemp("due-work-proxy-trial"))
    password = "-".join(["due", "work", "proxy", "password"])
    server = _StubBooks()
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        books_url = f"http://127.0.0.1:{server.server_address[1]}"
        proc, drain, base_url, _port = _start_serve(chat_path, trial_dir, password, books_url)
        try:
            yield {"base": base_url, "stub": server, "drain": drain}
        finally:
            _stop(proc)
    finally:
        server.shutdown()
        server.server_close()


def test_live_both_routes_pass_to_the_books_server(served):
    for method, rest, body in (("GET", "/api/due-work", None),
                               ("POST", "/api/due-work/prepare", {})):
        before = served["stub"].count()
        status, _, payload = _request(method, served["base"] + "/books" + rest, body)
        assert status == 200, f"{method} /books{rest} gave {status}: {payload[:200]!r}"
        assert served["stub"].count() == before + 1
        seen = served["stub"].calls[-1]
        assert seen["method"] == method
        assert seen["path"] == rest, seen


def test_live_another_method_answers_405_and_makes_no_request(served):
    for method, rest, allow in (("POST", "/books/api/due-work", "GET"),
                                ("PUT", "/books/api/due-work", "GET"),
                                ("GET", "/books/api/due-work/prepare", "POST"),
                                ("DELETE", "/books/api/due-work/prepare", "POST")):
        before = served["stub"].count()
        status, headers, _ = _request(method, served["base"] + rest)
        assert status == 405, f"{method} {rest} gave {status}"
        assert headers.get("Allow") == allow, f"{method} {rest}: Allow={headers.get('Allow')!r}"
        assert served["stub"].count() == before, f"{method} {rest} reached the books server"
