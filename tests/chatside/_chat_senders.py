"""Find every place in the chat's source that can send, and say which follow no redirect.

``find_sites`` reads one file's text. It reports a place where a request can leave without the redirect rule:

``fetch``    a ``fetch`` call that does not itself ask for ``redirect: "manual"`` or ``"error"``
``value``    ``fetch`` taken as a value (handed to a library, kept as a default), so its calls are not seen here
``client``   an HTTP client built apart from the shared one, or a redirect asked to be followed
``socket``   a WebSocket or another transport of its own
``node-net`` a Node network module used for more than listening
``program``  a download program started with options
``by-name``  code loaded by a name that is not in the text
``sdk``      a model package's client built without the options that carry the ruled fetch
``location`` a response's ``location`` header is read: that code can follow a redirect by hand, also on a client
             that was asked to follow none

It reads the chat's own source. What a package does inside is not read: ``LIBRARIES`` says what is known of each.

``find_imports`` lists the packages a file imports from outside the chat's own source. Every one is either in
``QUIET`` (it sends nothing on its own) or in ``LIBRARIES`` with the files that use it and the reason. A new one is
in neither.
"""
from __future__ import annotations

import json
import os
import re
from pathlib import Path

CODE_SUFFIXES = (".ts", ".tsx", ".js", ".jsx", ".mjs", ".cjs", ".mts", ".cts")
# Folders and files that are not part of the built program or its web page.
NOT_AT_RUN_TIME_FOLDERS = {
    "node_modules", "dist", ".turbo", ".cache", "test", "tests", "test-browser", "component-tests", "e2e", "perf",
    "script", "scripts", "dev", "example",
}
NOT_AT_RUN_TIME_FILES = re.compile(r"\.(test|stories)\.[a-z]+$|\.d\.ts$|^(vite|playwright|drizzle)\b.*\.ts$|^happydom\.ts$")
# The program the chat ships, and the web page it embeds.
RUNTIME_ROOTS = ("@opencode/cli", "@opencode/app")


def workspace(tree: Path) -> dict[str, tuple[Path, dict]]:
    out: dict[str, tuple[Path, dict]] = {}
    for pattern in ("packages/*/package.json", "packages/*/*/package.json", "services/*/package.json"):
        for manifest in sorted(tree.glob(pattern)):
            if "node_modules" in manifest.parts:
                continue
            data = json.loads(manifest.read_text(encoding="utf-8"))
            if data.get("name"):
                out[data["name"]] = (manifest.parent, data)
    return out


def runtime_packages(tree: Path) -> dict[str, Path]:
    """The workspace packages that the program and its web page depend on, however deep."""
    packages = workspace(tree)
    seen, todo = set(RUNTIME_ROOTS), list(RUNTIME_ROOTS)
    while todo:
        data = packages[todo.pop()][1]
        for kind in ("dependencies", "optionalDependencies", "peerDependencies"):
            for name in data.get(kind, {}):
                if name in packages and name not in seen:
                    seen.add(name)
                    todo.append(name)
    return {name: packages[name][0] for name in seen}


def source_files(tree: Path) -> list[str]:
    """Every code file of those packages, as paths from the tree."""
    out: set[str] = set()
    for folder in runtime_packages(tree).values():
        for root, folders, files in os.walk(folder):
            folders[:] = [one for one in folders if one not in NOT_AT_RUN_TIME_FOLDERS]
            for name in files:
                if name.endswith(CODE_SUFFIXES) and not NOT_AT_RUN_TIME_FILES.search(name):
                    out.add((Path(root) / name).relative_to(tree).as_posix())
    return sorted(out)


# ---------------------------------------------------------------------------
# Reading the text
# ---------------------------------------------------------------------------

_BEFORE_A_PATTERN = set("(,=:[!&|?{};+-*%<>~^")


def strip(source: str) -> tuple[str, str]:
    """``(text, code)``, both as long as ``source``: ``text`` has comments blanked, ``code`` also has the inside of
    strings and patterns blanked. What a template string substitutes stays in ``code``."""
    text, code = list(source), list(source)
    size = len(source)

    def blank(chars: list[str], start: int, end: int) -> None:
        for at in range(start, min(end, size)):
            if chars[at] != "\n":
                chars[at] = " "

    def quoted(at: int, quote: str) -> int:
        end = at + 1
        while end < size and source[end] not in (quote, "\n"):
            end += 2 if source[end] == "\\" else 1
        return end

    def template(at: int) -> int:
        start = at + 1
        end = start
        while end < size and source[end] != "`":
            if source[end] == "\\":
                end += 2
            elif source.startswith("${", end):
                blank(code, start, end)
                end = scan(end + 2, "}")
                start = end = end + 1
            else:
                end += 1
        blank(code, start, end)
        return end

    def scan(at: int, closing: str | None) -> int:
        depth = 0
        last = ""
        while at < size:
            char = source[at]
            if source.startswith("//", at):
                end = source.find("\n", at)
                end = size if end < 0 else end
                blank(text, at, end)
                blank(code, at, end)
                at = end
                continue
            if source.startswith("/*", at):
                end = source.find("*/", at + 2)
                end = size if end < 0 else end + 2
                blank(text, at, end)
                blank(code, at, end)
                at = end
                continue
            if char in "\"'":
                end = quoted(at, char)
                # A lone apostrophe in the text of a page's markup is not a string.
                if end < size and source[end] == char:
                    blank(code, at + 1, end)
                    at, last = end + 1, char
                    continue
            elif char == "`":
                at, last = template(at) + 1, char
                continue
            elif char == "/" and (not last or last in _BEFORE_A_PATTERN
                                  or re.search(r"\breturn\s*$", source[max(0, at - 8):at])):
                end, inside = at + 1, False
                while end < size and source[end] != "\n" and (inside or source[end] != "/"):
                    if source[end] == "\\":
                        end += 1
                    elif source[end] == "[":
                        inside = True
                    elif source[end] == "]":
                        inside = False
                    end += 1
                # "</" closes markup; it opens no pattern.
                if last != "<" and end < size and source[end] == "/":
                    blank(code, at + 1, end)
                    at, last = end + 1, "/"
                    continue
            elif char == "{":
                depth += 1
            elif char == "}":
                if closing == "}" and depth == 0:
                    return at
                depth -= 1
            if not char.isspace():
                last = char
            at += 1
        return size

    scan(0, None)
    return "".join(text), "".join(code)


_IMPORT = re.compile(r"\b(import|export)\b(\s+type\b)?([\w*${},\s]*?)\bfrom\s*([\"'])([^\"'\n]+)\4"
                     r"|\bimport\s*([\"'])([^\"'\n]+)\6"
                     r"|\b(?:import|require)\s*\(\s*([\"'])([^\"'\n]+)\8\s*\)")


def _imports(text: str, code: str):
    """``(match, specifier, names)`` for each import of running code; ``names`` is None where it takes the module."""
    for match in _IMPORT.finditer(text):
        if code[match.start():match.start() + 6].strip() == "":
            continue  # inside a string
        if match.group(5) is not None:
            if match.group(2):
                continue  # types only
            names = match.group(3).strip()
            if names.startswith("{"):
                named = [one.strip() for one in names.strip("{} \n").split(",") if one.strip()]
                named = [one.split()[0] for one in named if not one.startswith("type ")]
                if not named:
                    continue
                yield match, match.group(5), named
            else:
                yield match, match.group(5), None
        elif match.group(7) is not None:
            yield match, match.group(7), None
        else:
            before = text[max(0, match.start() - 120):match.start()]
            if re.search(r"typeof\s*$", before):
                continue  # a type
            taken = re.search(r"\{([^{}]*)\}\s*=\s*(?:yield\*\s*)?(?:await\s*|Effect\.promise\(\(\)\s*=>\s*)?$", before)
            names = [one.split(":")[0].strip() for one in taken.group(1).split(",") if one.strip()] if taken else None
            yield match, match.group(9), names


def package_of(specifier: str) -> str:
    parts = specifier.split("/")
    return "/".join(parts[:2]) if specifier.startswith("@") else parts[0]


def find_imports(source: str, own: set[str]) -> set[str]:
    """The packages ``source`` imports at run time that are not the chat's own and not part of the runtime."""
    text, code = strip(source)
    out = set()
    for _match, specifier, _names in _imports(text, code):
        if specifier.startswith((".", "/", "@/", "~", "node:", "bun:", "virtual:", "#/")):
            continue
        name = package_of(specifier)
        if name not in own and name not in _NODE and name != "bun":
            out.add(name)
    return out


_NODE = {"assert", "buffer", "child_process", "cluster", "console", "crypto", "dgram", "dns", "events", "fs", "http",
         "http2", "https", "module", "net", "os", "path", "process", "querystring", "readline", "stream",
         "string_decoder", "timers", "tls", "tty", "url", "util", "v8", "vm", "worker_threads", "zlib"}
_NODE_NET = {"http", "http2", "https", "net", "tls", "dgram"}
# What a Node network module gives to a program that only listens or reads an address.
_LISTENS = {"createServer", "isIP", "isIPv4", "isIPv6", "STATUS_CODES"}


def _closing(code: str, at: int) -> int:
    """The index of the bracket that closes the one at ``at``."""
    depth = 0
    for end in range(at, len(code)):
        if code[end] in "([{":
            depth += 1
        elif code[end] in ")]}":
            depth -= 1
            if depth == 0:
                return end
    return len(code)


_ASKS_NOTHING_FOLLOWED = re.compile(r"(?<![\w.])redirect\s*:\s*([\"'])(manual|error)\1")


def _asks_no_redirect(text: str, code: str, start: int, end: int) -> bool:
    """Whether the call's options ask for no redirect, with nothing spread over that answer after it."""
    for found in _ASKS_NOTHING_FOLLOWED.finditer(text, start, end):
        opened = sum(code.count(one, start, found.start()) for one in "([{")
        closed = sum(code.count(one, start, found.start()) for one in ")]}")
        # A key of the options object itself: inside the call's bracket and one brace.
        if code[found.start():found.start() + 8] != "redirect" or opened - closed != 2:
            continue
        depth = 0
        for at in range(found.end(), end):
            if code[at] in "([{":
                depth += 1
            elif code[at] in ")]}":
                depth -= 1
                if depth < 0:
                    return True
            elif depth == 0 and code.startswith("...", at):
                break
    return False


_FETCH = re.compile(r"(?<![\w$-])(fetch|erpclawFetch|noTimeoutFetch)(?![\w$-])")
_OTHERS = (
    ("value", re.compile(r"(?<!provideService\()\bFetchHttpClient\.Fetch\b(?!\s+as\b)")),
    ("client", re.compile(r"\bFetchHttpClient\.layer\b|\b(?:Node|Bun|Undici)HttpClient\.\w+|\bHttpClient\.make\b"
                          r"|\bHttpClient\.followRedirects\b|\bfollowRedirects\s*:\s*true\b")),
    ("socket", re.compile(r"\bnew\s+[\w.]*WebSocket(?!Server)\w*\s*\(|\bXMLHttpRequest\s*\(|\bnew\s+EventSource\w*\s*\("
                          r"|\.sendBeacon\s*\(|\bBun\.(?:connect|udpSocket)\s*\(|\bnet\.(?:request|fetch)\s*\("
                          r"|\bNodeSocket\.\w*WebSocket\w*")),
    ("by-name", re.compile(r"(?<![\w$.])import\s*\(\s*(?![\"'\s)])")),
)
_REQUIRE_BY_NAME = re.compile(r"(?<![\w$.])require\s*\(\s*(?![\"'\s)])")
# A file that has a function of its own by that name does not load code with it.
_OWN_REQUIRE = re.compile(r"\b(?:const|function)\s+require\b|\brequire\(\w+\s*:")
_SDK = re.compile(r"\b(?:evt|event)\.sdk\s*=(?![=>])")
_FOLLOWS = re.compile(r"(?<![\w.])redirect\s*:\s*([\"'])follow\1")
_PROGRAM = re.compile(r"\[\s*([\"'])(?:curl|wget)\1\s*,\s*([\"'])-")
# A read of the header: as a member, by name (in brackets, or through a getter) or taken out of the headers.
_LOCATION = re.compile(
    r"(?i:headers)\??\.location\b(?!\s*=(?!=))"
    r"|(?:(?i:headers)\??(?:\.get\(|(?:\?\.)?\[)|\b(?:getHeader|getResponseHeader)\(|\bHeaders\.get\([\w$.?]+,)"
    r"\s*([\"'`])(?i:location)\1"
    r"|\{[^{}]*\blocation\b[^{}]*\}\s*=\s*[\w$.?]*(?i:headers)\b(?!\??\.)"
)


def find_sites(source: str) -> list[tuple[str, int]]:
    """``(kind, line)`` of every place in ``source`` that can send without the redirect rule."""
    text, code = strip(source)
    found: list[tuple[str, int]] = []

    def add(kind: str, at: int) -> None:
        found.append((kind, source.count("\n", 0, at) + 1))

    imported: list[tuple[int, int]] = []
    for match, specifier, names in _imports(text, code):
        imported.append(match.span())
        if re.search(r"\b(?:fetch|erpclawFetch|noTimeoutFetch)\s+as\s", match.group(0)):
            add("value", match.start())  # its calls go by another name
        module = specifier.removeprefix("node:")
        if module in _NODE_NET and (names is None or set(names) - _LISTENS):
            add("node-net", match.start())
    imported += [m.span() for m in re.finditer(r"\bimport\b[\w*${},\s]*?\bfrom\b", code)]

    for match in _FETCH.finditer(text):
        start, end = match.span()
        if any(a <= start < b for a, b in imported):
            continue
        name = match.group(1)
        before = text[max(0, start - 40):start]
        after = text[end:end + 40]
        if before.endswith(".") and not before.endswith("...") \
                and not re.search(r"(?<![\w$.])(globalThis|window|self|Bun)\??\.$", before):
            continue  # a member of something that was handed a fetch
        if re.search(r"\b(typeof|function\*?|const|let|var)\s+$", before) or re.match(r"\s*\??\.preconnect\b", after):
            continue
        call = re.match(r"\s*(?:\?\.)?\)?\s*\(", after)
        line_start = re.search(r"(?:^|[{,;(]|\basync|\breadonly)\s*$", before)
        if call:
            opening = end + call.end() - 1
            closing = _closing(code, opening)
            if line_start and re.match(r"\s*[{:]", text[closing + 1:closing + 20]):
                continue  # a method that is being defined
            if not _asks_no_redirect(text, code, opening, closing):
                add("fetch", start)
            continue
        if code[start:end] != name:
            continue  # a word inside a string
        if line_start and re.match(r"\s*\??:", after):
            continue  # the name of a property or a parameter
        add("value", start)

    for kind, pattern in _OTHERS:
        for match in pattern.finditer(code):
            if not any(a <= match.start() < b for a, b in imported):
                add(kind, match.start())
    if not _OWN_REQUIRE.search(code):
        for match in _REQUIRE_BY_NAME.finditer(code):
            add("by-name", match.start())
    for match in _SDK.finditer(code):
        # The whole expression: its first bracket and every call that follows it, else the rest of the line.
        opening = re.compile(r"[^\n({]*[({]").match(code, match.end())
        end = code.find("\n", match.end())
        if opening:
            end = _closing(code, opening.end() - 1)
            while code[end + 1:end + 2] == "(":
                end = _closing(code, end + 1)
        if not re.search(r"\b(?:evt|event)\.options\b", code[match.end():end + 1]):
            add("sdk", match.start())
    for kind, pattern in (("client", _FOLLOWS), ("program", _PROGRAM), ("location", _LOCATION)):
        for match in pattern.finditer(text):
            add(kind, match.start())
    return sorted(found, key=lambda one: (one[1], one[0]))


# ---------------------------------------------------------------------------
# The exceptions: every place found above that stays without the rule, with its reason
# ---------------------------------------------------------------------------

def _under(folder: str, files: dict[str, dict[str, int]]) -> dict[str, dict[str, int]]:
    return {f"packages/{folder}/src/{name}": kinds for name, kinds in files.items()}


ALLOWED: list[tuple[str, dict[str, dict[str, int]]]] = [
    ("The redirect rule's own code: it builds the client, or hands a fetch to a request that runs under the rule, "
     "with whatever that request carries (a model request: the words, the books' figures and the key).", {
        **_under("ai", {"route/executor.ts": {"client": 2, "value": 3}, "route/media.ts": {"value": 2},
                        "schema/options.ts": {"value": 1}}),
        **_under("core", {"aisdk.ts": {"value": 1}, "effect/app-node-platform.ts": {"client": 1},
                          "effect/client-tls/client-tls.ts": {"value": 1},
                          "effect/client-tls/client-tls.bun.ts": {"value": 1},
                          "effect/client-tls/client-tls.node.ts": {"value": 2},
                          "plugin/internal.ts": {"value": 1}}),
        **_under("util", {"effect/app-node-platform.ts": {"client": 1, "value": 8}}),
    }),
    ("The fetch is handed to Copilot's title request (the conversation's words and the Copilot sign-in), which asks "
     "for no redirect where it calls it.",
     _under("core", {"plugin/provider/github-copilot.ts": {"value": 1}})),
    ("The loopback call that stops another sign-in listener on this computer: no words and no key.",
     _under("core", {"plugin/provider/openai.ts": {"fetch": 1}})),
    ("A WebSocket of a model request (the words, the books' figures and the key): the runtime follows no redirect "
     "of its upgrade, and the other library is told not to.",
     _under("core", {"effect/websocket-constructor.ts": {"socket": 3}})),
    ("The web page, in the person's browser. The person's words, attached files, terminal input, the books card's "
     "answers, the chat password and what the person types into its settings (a key among it) go to the chat server "
     "that served it, or to one the person added or paired. A public changelog or a file of its own is read with none "
     "of those.", {
         **_under("app", {
             "composer/attachments/destination.ts": {"socket": 1},
             "runtime/persistence/drafts.ts": {"fetch": 2},
             "runtime/platform/platform.tsx": {"value": 1},
             "runtime/server/api.ts": {"value": 1},
             "runtime/server/client.tsx": {"value": 3},
             "runtime/server/health.ts": {"value": 4},
             "runtime/server/request-queue.ts": {"value": 3},
             "servers/connect/pairing.ts": {"value": 1},
             "session/requests/books-card.ts": {"fetch": 1},
             "settings/about/about.tsx": {"value": 1},
             "workspaces/files/artifact.ts": {"fetch": 1},
             "workspaces/files/model.tsx": {"value": 1}}),
         **_under("client", {"solid/pty.ts": {"socket": 1}}),
         **_under("gui-plugins", {"microsoft-office/word-images.ts": {"fetch": 1},
                                  "updater/whats-new.tsx": {"fetch": 1}}),
     }),
    ("The script of the sign-in page that the chat serves on this computer: it posts the sign-in's answer (an access "
     "token or an error) to the page's own address.",
     _under("core", {"oauth/page.ts": {"fetch": 1}})),
    ("A client of the chat's own server, the one the person started or named: the person's words and the chat "
     "password go there (with the `api` command, whatever the person types). Not a model request.", {
        **_under("cli", {"commands/handlers/acp.ts": {"client": 1}, "commands/handlers/api.ts": {"fetch": 2},
                         "mini.ts": {"value": 1}, "run/run.ts": {"value": 1}}),
        **_under("client", {"promise/generated/client.ts": {"fetch": 1, "value": 3},
                            "service-probe.ts": {"fetch": 1}}),
        **_under("tui", {"app.tsx": {"value": 2}}),
        **_under("util", {"erpclaw-outbound.ts": {"value": 1}, "no-timeout-fetch.ts": {"fetch": 1}}),
    }),
    ("A session import: one call reads an address the person types, with no key and no words; one sends the session "
     "(its words and books figures) with the chat password to the chat's own server.",
     _under("cli", {"commands/handlers/session/import.ts": {"fetch": 2}})),
    ("The books proxy of the chat server: it sends the books card's requests (the card's answers and the books "
     "sign-in) to the books server. Its one call asks for no redirect where it calls what it was handed.",
     _under("cli", {"services/books-proxy.ts": {"value": 1}})),
    ("A tool server that the settings name (the books server), and its sign-in: the books calls, with what the "
     "model passes to them, and the books sign-in go there. Not a model provider, and no provider key goes there.",
     _under("core", {"mcp/client.ts": {"value": 1}, "mcp/connection.ts": {"value": 1}, "mcp/index.ts": {"value": 4},
                     "mcp/oauth.ts": {"fetch": 1, "value": 1}, "mcp/pool.ts": {"value": 2}})),
    ("A name of the file's own that reads like fetch (a function, a parameter, a flag); it opens no connection.", {
        **_under("app", {"home/sessions/load-machine.ts": {"fetch": 2},
                         "session/timeline/turn-diffs.ts": {"fetch": 1, "value": 3},
                         "shell/titlebar/route-sync.ts": {"fetch": 2}}),
        **_under("core", {"git.ts": {"value": 1}, "models-dev.ts": {"value": 2}}),
        **_under("gui-plugins", {"goal/machine.ts": {"fetch": 2}, "review/folder-machine.ts": {"fetch": 5},
                                 "review/machine.ts": {"fetch": 6}}),
        **_under("plugin", {"gui/reactive.ts": {"fetch": 1}}),
    }),
    ("The fetch of the model's own code, a tool that our settings switch off: it sends whatever that code puts into "
     "the request (method, headers, body). It follows redirects by hand and asks the rules for web pages at each one; "
     "a body goes on with a 307 or 308, and authorization and cookie headers stay with their origin.",
     _under("core", {"codemode/fetch.ts": {"value": 1, "location": 1}})),
    ("The web page tool, which our settings switch off: it follows redirects by hand, with a GET of the address the "
     "model asks for and no key, sign-in or body, and asks the rules for web pages at each one.",
     _under("core", {"tool/plugin/webfetch.ts": {"location": 1}})),
    ("The OpenCode Console's web search and skill download follow redirects by hand. A web search (the search words "
     "and the Console sign-in) follows only within the Console's origin. A skill download (a GET with no body, with "
     "the Console sign-in and the organization) also follows to another origin, without those two.",
     _under("core", {"plugin/provider/opencode.ts": {"location": 1}})),
    ("The update check reads a public release number, with no key and no books data; patch 03 ends the upgrade "
     "command and the checks before they reach it.",
     _under("cli", {"services/updater.ts": {"fetch": 1, "program": 2}})),
    ("The program's traces and logs, with whatever it writes into them, go to an address that the owner's own "
     "environment sets; without one nothing is sent.",
     _under("util", {"observability.ts": {"client": 1}})),
    ("A connection on this computer or through the browser panel's own tunnel: terminal input and output, the pages "
     "that panel loads, the editor's sign-in; the port check opens nothing. Not a model request, no provider key.", {
         **_under("cli", {"services/port-owner.ts": {"node-net": 1}}),
         **_under("core", {"persistent-pty/daemon.ts": {"node-net": 1}}),
         **_under("plugin-browser", {"proxy.ts": {"node-net": 1}, "tunnel.ts": {"node-net": 1}}),
         **_under("tui", {"context/editor.ts": {"socket": 2}}),
     }),
    ("Only in the desktop app, which is not built here, so nothing is sent by it.",
     _under("gui-plugins", {"browser/network.ts": {"client": 1, "socket": 1}, "browser/pane.ts": {"client": 1},
                            "ssh/main.ts": {"client": 1}, "wsl/sidecar.ts": {"fetch": 1}})),
    ("Only in a simulated run, where this client stands in for the network, so nothing leaves.",
     _under("simulation", {"backend/network.ts": {"client": 1}})),
    ("A model package's client built without the chat's options, so without its fetch: its requests (the words, the "
     "books' figures and the key) do not follow this rule. Real books refuse these models (they cannot read an address "
     "for them).",
     _under("core", {"plugin/provider/sap-ai-core.ts": {"sdk": 1},
                     "plugin/provider/claude-agent/aisdk.ts": {"sdk": 1}})),
    ("The client that a plugin the person installed builds for itself, with whatever that plugin puts into its "
     "requests: that code is not the chat's source.",
     _under("core", {"plugin/host.ts": {"sdk": 1}})),
    ("Loads installed code (plugins, model packages) by name, which sends nothing itself; a model package gets the "
     "fetch under the rule.", {
        **_under("plugin", {"runtime-modules.ts": {"by-name": 5}}),
        **_under("util", {"runtime/import.bun.ts": {"by-name": 1}}),
    }),
]

# Packages that can send on their own: the files that may import each, and why it is let be.
LIBRARIES: dict[str, tuple[tuple[str, ...], str]] = {
    "#claude-agent-sdk": (("packages/core/src/plugin/provider/claude-agent/claude/sdk.ts",),
                          "Sends through the local `claude` program, not under the rule; real books refuse it."),
    "@anthropic-ai/claude-agent-sdk": (("packages/core/src/plugin/provider/claude-agent/claude/agent-sdk.ts",),
                                       "The same program's library."),
    "@aws-sdk/credential-providers": (("packages/ai/src/protocols/utils/bedrock-auth.ts",),
                                      "AWS's own sign-in: its token requests hold no words and no books data."),
    "google-auth-library": (("packages/ai/src/providers/google-vertex-shared.ts",),
                            "Google's own sign-in: its token requests hold no words and no books data."),
    "aws4fetch": (("packages/ai/src/protocols/utils/bedrock-auth.ts",), "Only its signer is used; it sends nothing."),
    "gitlab-ai-provider": (("packages/core/src/plugin/provider/gitlab.ts",),
                           "Discovery and token requests get a fetch that follows none. Its chat models build clients "
                           "of their own, which do not follow this rule; real books refuse them."),
    "@modelcontextprotocol/client": (tuple(f"packages/core/src/mcp/{name}.ts"
                                           for name in ("client", "oauth", "socket-client", "stdio")),
                                     "Tool servers that the settings name (the books server), not a model provider."),
    "@modelcontextprotocol/core": (("packages/core/src/mcp/oauth.ts",), "The sign-in of those tool servers."),
    "@modelcontextprotocol/server": (("packages/core/src/plugin/provider/claude-agent/tools/server.ts",),
                                     "Answers the local `claude` program; it sends nowhere."),
    "@npmcli/arborist": (("packages/util/src/npm.ts",), "Installs packages from the registry: no books data."),
    "@npmcli/config": (("packages/util/src/npm-config.ts",), "Reads npm's settings; it sends nothing."),
    "pacote": (("packages/util/src/npm.ts",), "Reads packages from the registry: no books data."),
    "@effect/opentelemetry": (("packages/util/src/observability/otlp.ts",),
                              "Traces, to an address the owner's own environment sets."),
    "@opentelemetry/exporter-trace-otlp-http": (("packages/util/src/observability/otlp.ts",), "The same traces."),
    "@opentelemetry/sdk-trace-base": (("packages/util/src/observability/otlp.ts",), "The same traces."),
    "@opentunnel/client": (("packages/cli/src/services/remote-tunnel.ts",),
                           "The tunnel to a phone that the person pairs: not a model request."),
    "undici": (("packages/core/src/effect/client-tls/client-tls.node.ts",),
               "Sends with a client certificate; its callers ask for no redirect."),
    "ws": (("packages/simulation/src/control-server.ts",), "Listens, in a simulated run only."),
    "http-proxy-agent": (("packages/core/src/effect/websocket-constructor.ts",), "The owner's own proxy."),
    "https-proxy-agent": (("packages/core/src/effect/websocket-constructor.ts",), "The owner's own proxy."),
    "electron": (tuple(f"packages/gui-plugins/src/{name}.ts" for name in (
        "browser/chromium", "browser/icon", "browser/network", "browser/pane", "debug/main", "debug/memory-log",
        "pairing/main", "updater/main", "updater/platform")), "The desktop app, which is not built here."),
    "electron-updater": (("packages/gui-plugins/src/updater/platform.ts",), "The desktop app, not built here."),
    "lighthouse": (("packages/gui-plugins/src/browser/lighthouse.ts",), "The desktop app, not built here."),
    "open": (("packages/util/src/open.ts",), "Opens a link in the person's browser."),
}

# Packages that send nothing on their own: screens, parsers, databases, files and terminals on this computer. A sending
# part of `effect` shows up above as a client or a socket, and a fetch that a package is handed shows up as a value.
QUIET = frozenset("""
    @agentclientprotocol/sdk @ai-sdk/provider @betteroffice/docx @betteroffice/fonts @betteroffice/pptx
    @betteroffice/xlsx @clack/core @clack/prompts @corvu/drawer @dnd-kit/abstract @dnd-kit/dom @dnd-kit/solid
    @effect/platform-node @effect/sql-sqlite-bun @effect/sql-sqlite-node @ff-labs/fff-bun @ff-labs/fff-node
    @kitlangton/solid-motion @kobalte/core @lydell/node-pty @opentelemetry/api @opentelemetry/context-async-hooks
    @opentui/core @opentui/keymap @opentui/solid @parcel/watcher @pierre/diffs @pierre/highlights @pierre/trees
    @silvia-odwyer/photon-node @smithy/eventstream-codec @smithy/util-utf8 @solid-primitives/event-bus
    @solid-primitives/event-listener @solid-primitives/keyed @solid-primitives/media @solid-primitives/resize-observer
    @solid-primitives/scheduled @solid-primitives/storage @solidjs/meta @solidjs/router @tailwindcss/vite
    @tanstack/solid-query @tanstack/solid-virtual acorn bun-pty cross-spawn diff dompurify drizzle-orm effect entities
    fuzzysort get-east-asian-width ghostty-web glob gray-matter htmlparser2 immer jose jsonc-parser katex knobs marked
    mime-types minimatch npm-package-arg pele picocolors qr-scanner remeda solid-js solid-sonner string-width
    strip-ansi vite-plugin-solid which zod
""".split())


def expected_sites() -> dict[tuple[str, str], int]:
    out: dict[tuple[str, str], int] = {}
    for _reason, files in ALLOWED:
        for name, kinds in files.items():
            for kind, count in kinds.items():
                assert (name, kind) not in out, (name, kind)
                out[(name, kind)] = count
    return out


def read_tree(tree: Path) -> tuple[dict[tuple[str, str], list[int]], dict[str, set[str]]]:
    """Every place that can send, as ``(file, kind) -> lines``, and every outside package with the files that import
    it, over the whole runtime source of the tree."""
    own = set(workspace(tree))
    sites: dict[tuple[str, str], list[int]] = {}
    imported: dict[str, set[str]] = {}
    for name in source_files(tree):
        source = (tree / name).read_text(encoding="utf-8", errors="replace")
        for kind, line in find_sites(source):
            sites.setdefault((name, kind), []).append(line)
        for package in find_imports(source, own):
            imported.setdefault(package, set()).add(name)
    return sites, imported


def differences(sites: dict[tuple[str, str], list[int]], imported: dict[str, set[str]]) -> list[str]:
    """What the tree has that the lists above do not allow, and what they allow that the tree no longer has."""
    out = []
    expected = expected_sites()
    for key in sorted(set(sites) | set(expected)):
        lines, count = sites.get(key, []), expected.get(key, 0)
        if len(lines) != count:
            out.append(f"{key[0]}: {key[1]} at lines {lines}, {count} allowed")
    for package in sorted(set(imported) | set(LIBRARIES)):
        files = imported.get(package, set())
        if package in LIBRARIES:
            if files != set(LIBRARIES[package][0]):
                out.append(f"library {package}: imported by {sorted(files)}, listed for {sorted(LIBRARIES[package][0])}")
        # A `#` name is one a package's own manifest points at a file of its own (see ``foreign_subpaths``).
        elif package not in QUIET and not package.startswith("#"):
            out.append(f"library {package} is not listed: imported by {sorted(files)}")
    return out


def foreign_subpaths(tree: Path) -> list[str]:
    """``#`` names that a runtime package points at something outside itself."""
    def targets(value):
        if isinstance(value, str):
            yield value
        elif isinstance(value, dict):
            for one in value.values():
                yield from targets(one)

    packages = workspace(tree)
    return [f"{name}: {key} -> {target}" for name in sorted(runtime_packages(tree))
            for key, value in packages[name][1].get("imports", {}).items()
            for target in targets(value) if not target.startswith("./")]
