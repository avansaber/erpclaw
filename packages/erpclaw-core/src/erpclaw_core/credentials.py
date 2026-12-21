"""Credential shapes for cards, queued mail, books replies and instructions, chat drafts and messages, and feedback.

The chat keeps a copy of TYPED_SHAPES. It checks typed text before draft autosave and submission, and screens
replayed text, instructions and tool replies before sending a model request. At upload the browser checks the file name and uses
the leading bytes to decide whether the contents qualify for the image or PDF exemption.
Only shape labels may be retained from a refusal, never the value or the surrounding words.
"""
from __future__ import annotations

import json
import logging
import re
from collections.abc import Callable, Iterable
from contextlib import contextmanager
from contextvars import ContextVar
from html.parser import HTMLParser


CREDENTIAL_NAMES = (
    r"paypal[_ -]client[_ -](?:id|secret)|client[_-]?secret|"
    r"password|passwd|pwd|secret|api[_-]?key|api[_-]?token|token|access[_-]?key|secret[_-]?access[_-]?key|authorization"
)
# Each shape: its label, the kind in plain words for the person, its pattern, its flags. A label names what was found,
# so a refusal can be recorded without the value. The first shape that matches names the kind: the keys of our own
# connectors first (Stripe, the payments provider), then the other providers we connect to, then the other usual
# formats, a narrower shape before a broader one (Anthropic before OpenAI). The flags are re.IGNORECASE or 0, never an
# inline group, so the chat's copy reads the same pattern with its own flag.
SHAPES = [
    ("stripe_secret_key", "a Stripe key", r"sk_(?:live|test)_[0-9A-Za-z]{16,}", 0),
    ("stripe_restricted_key", "a Stripe key", r"rk_(?:live|test)_[0-9A-Za-z]{16,}", 0),
    ("stripe_webhook_secret", "a Stripe webhook secret", r"whsec_[0-9A-Za-z+/=]{16,}", 0),
    ("openrouter_key", "an OpenRouter key", r"sk-or-v1-[0-9a-f]{32,}", 0),
    ("anthropic_key", "an Anthropic key", r"sk-ant-[A-Za-z0-9_-]{16,}", 0),
    ("openai_key", "an OpenAI key", r"sk-(?:[A-Za-z0-9]{20,}[A-Za-z0-9_-]*|(?:proj-|svcacct-|admin-)[A-Za-z0-9_-]{20,})|(?<![A-Za-z0-9])sk-(?!or-v1-)[A-Za-z0-9_-]{20,}", 0),
    ("google_api_key", "a Google API key", r"AIza[0-9A-Za-z_-]{35}|(?<![A-Za-z0-9])AQ\.[A-Za-z0-9_-]{50,}", 0),
    ("xai_api_key", "an xAI key", r"(?<![A-Za-z0-9])xai-[A-Za-z0-9_]{80,}", 0),
    ("gitlab_token", "a GitLab token", r"glpat-[0-9A-Za-z_-]{20,}", 0),
    ("huggingface_token", "a Hugging Face token", r"hf_[A-Za-z0-9]{30,}", 0),
    ("private_key", "a private key", r"-----BEGIN [A-Z0-9 ]*PRIVATE KEY-----", 0),
    ("aws_access_key", "an AWS access key", r"(?:AKIA|ASIA)[A-Z2-7]{16}", 0),
    ("github_token", "a GitHub token", r"(?:gh[pousr]_[A-Za-z0-9]{30,}|github_pat_[A-Za-z0-9_]{30,})", 0),
    ("slack_token", "a Slack token", r"xox[abposr]-[A-Za-z0-9-]{10,}", 0),
    ("azure_account_key", "an Azure account key", r"\bAccountKey=[A-Za-z0-9+/]{40,}={0,2}", 0),
    # "the bearer of this invoice" is ordinary words
    ("bearer_token", "a sign-in token", r"(?<![A-Za-z0-9])bearer\s+\S{16,}", re.IGNORECASE),
    ("jwt", "a sign-in token", r"eyJ[A-Za-z0-9_-]{8,}\.eyJ[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}", 0),
    ("database_url_password", "a password in a web address", r"(?<![A-Za-z0-9])[a-z][a-z0-9+.-]*://[^\s:/@]+:[^\s@/]+@[^\s/]+", 0),
]
# A credential's name, its key quoted or not (escaped too), then ':' or '='.
_NAMED = r"""(?<![A-Za-z0-9])(?:\\?['"])?(?:""" + CREDENTIAL_NAMES + r""")(?:\\?['"])?\s*[:=]\s*"""
# What a change would save: then any value at all (password = 'a, b', "api_key": "x", {\"token\": 1}). The value's
# characters are never read, so no quoting, escape or punctuation can slip one through; a name with no ':' or '='
# after it is ordinary words.
NAME_RULE = ("password_assignment", "a password or key", _NAMED + r"(?=\S)", re.IGNORECASE)
# What a person types: then one unbroken token of 8 or more characters, so prose passes ("Secret: Santa gifts budget
# 200", "Token: 4 bus tokens at 2.50") and a value such as a password does not.
TYPED_NAME_RULE = ("password_assignment", "a password or key", _NAMED + r"\S{8,}", re.IGNORECASE)
# What a change would save, and what the books send back.
CARD_SHAPES = [*SHAPES, NAME_RULE]
# What a person types in the chat: the chat's copy must hold exactly these.
TYPED_SHAPES = [*SHAPES, TYPED_NAME_RULE]
KINDS = {label: words for label, words, _pattern, _flags in CARD_SHAPES}


def _compiled(shapes) -> list[tuple[str, re.Pattern]]:
    return [(label, re.compile(pattern, flags)) for label, _words, pattern, flags in shapes]


# The write check, books results and feedback scan share these matches.
CREDENTIAL_SHAPES = _compiled(CARD_SHAPES)
_TYPED = _compiled(TYPED_SHAPES)
_NAME_IN_JSON = dict(CREDENTIAL_SHAPES)["password_assignment"]
CREDENTIAL_FIELD = re.compile(r"(?i)(?:" + CREDENTIAL_NAMES + r")")  # a decoded field named as a credential


CREDENTIAL_REFUSED = ("That change holds something shaped like a password or key, so nothing was saved. Give a key "
                      "only in the secure field, never in the chat.")


JSON_START = re.compile(r"[\[{]")
JSON_MISSES = 64  # starts that hold no JSON, per text; past it the text is refused, never read only in part
JSON_DEPTH = 256  # bound recursive decoding independently of the interpreter's native stack limit
UNREADABLE = "unreadable_json"  # the label of a text the check cannot read whole in bounded time


class _Unreadable(Exception):
    """A text past the check's failed-start or nesting budget."""


def _check_json_depth(text: str, at: int) -> None:
    """Bound a candidate's nesting before the C decoder can allocate a deep tree or exhaust its native stack."""
    depth, quoted, escaped = 0, False, False
    for i in range(at, len(text)):
        char = text[i]
        if quoted:
            if escaped:
                escaped = False
            elif char == "\\":
                escaped = True
            elif char == '"':
                quoted = False
        elif char == '"':
            quoted = True
        elif char in "[{":
            depth += 1
            if depth > JSON_DEPTH:
                raise _Unreadable
        elif char in "]}":
            depth -= 1
            if depth == 0:
                return


class _EveryPair(dict):
    """A decoded object whose `items` are every pair as written: a plain dict keeps only the last value of a
    repeated name, and the check reads them all."""

    def __init__(self, pairs):
        super().__init__(pairs)
        self._pairs = pairs

    def items(self):
        return self._pairs


def _json_parts(text: str):
    """Every JSON object or array a text holds ("use this: {...}"), with bounded nesting and failed starts."""
    decoder, at, misses = json.JSONDecoder(object_pairs_hook=_EveryPair), 0, 0
    while (start := JSON_START.search(text, at)) is not None:
        # Otherwise 3.14 may retry a full-depth parse 65 times on a large-stack runner,
        # while the same input stops at the first RecursionError on a smaller stack.
        _check_json_depth(text, start.start())
        try:
            held, end = decoder.raw_decode(text, start.start())
        except ValueError:
            misses += 1
            if misses > JSON_MISSES:
                raise _Unreadable from None
            at = start.start() + 1
            continue
        yield start.start(), end, held
        at = end


def _held_json(text: str):
    for _start, _end, held in _json_parts(text):
        yield held


def _texts(value):
    """Every string in a value as it reads, never JSON-escaped, and every string inside the JSON a string holds."""
    if isinstance(value, str):
        yield value
        for held in _held_json(value):
            yield from _texts(held)
    elif isinstance(value, dict):
        for k, v in value.items():
            yield from _texts(k)
            yield from _texts(v)
    elif isinstance(value, (list, tuple)):
        for v in value:
            yield from _texts(v)


def _fields(value):
    """Every (name, value) pair of every object in a value, the JSON a string holds included."""
    if isinstance(value, str):
        for held in _held_json(value):
            yield from _fields(held)
    elif isinstance(value, dict):
        for k, v in value.items():
            yield k, v
            yield from _fields(v)
    elif isinstance(value, (list, tuple)):
        for v in value:
            yield from _fields(v)


def scan_text(text: str) -> str | None:
    """The label of the first credential shape in one text as written, or None. Only `check` decides a refusal."""
    return next((label for label, shape in CREDENTIAL_SHAPES if shape.search(text)), None)


def check_typed(text: str) -> str | None:
    """The label of the first credential shape in typed text, or None. The chat uses these shapes before saving
    drafts or submitting messages. A named value needs a token of 8 or more characters. Ordinary words and brackets
    pass because this check scans the text as written."""
    return next((label for label, shape in _TYPED if shape.search(text)), None)


def kind(label: str) -> str:
    """The kind of a label in plain words for the person ("a Stripe key"), never anything of the value."""
    return KINDS.get(label, "a password or key")


def named_credential(name, value) -> bool:
    """Whether a decoded field holds a credential under the strict field-name rule."""
    return (isinstance(name, str) and CREDENTIAL_FIELD.fullmatch(name) is not None
            and isinstance(value, (str, int, float)) and bool(str(value).strip()))


def _named_field(name, value, depth: int = 0) -> bool:
    """A field named as a credential that holds a value, alone or in a list. A list nested past the depth bound
    cannot be read whole, so it counts as a match under any name."""
    if isinstance(value, (list, tuple)):
        return depth >= JSON_DEPTH or any(_named_field(name, item, depth + 1) for item in value)
    return named_credential(name, value)


def _named_in_text(name, value, depth: int = 0) -> bool:
    """For JSON held in a string: a field whose name the name rule reads as a credential, with any value under it, an
    object too. A real object is never read this way: a tool schema may name a parameter "token"."""
    if isinstance(value, (list, tuple)):
        return depth >= JSON_DEPTH or any(_named_in_text(name, item, depth + 1) for item in value)
    held = bool(value) if isinstance(value, dict) else value is not None and bool(str(value).strip())
    return held and _NAME_IN_JSON.search(f'"{name}": x') is not None


def check(value) -> str | None:
    """Check card and books data for credential shapes and named fields, including embedded JSON.

    Return a shape label on a match, unreadable_json on a traversal limit, or None.
    """
    try:
        found = next((label for text in _texts(value) if (label := scan_text(text))), None)
        # a field's value, never a schema: a tool may name a parameter "token"
        named = any(_named_field(k, v) for k, v in _fields(value))
    except (_Unreadable, RecursionError):  # never read in part, never raised: a text it cannot read whole is refused
        return UNREADABLE
    return found or ("password_assignment" if named else None)


def fresh_token(make: Callable[[], str]) -> str:
    """A random token from `make`, made again while it is shaped like a key: the screen would withhold it."""
    while check(token := make()) is not None:
        pass
    return token


def screen(value, position: str = "field 1", *, reject: bool = False, encode=None, card_tokens=()):
    """Screen a reply or a record value by value: each string and each field name of the decoded data is read on
    its own, as `check` does, never the encoded form. A match is replaced by a fixed text naming its position, or,
    with `reject`, refused. Keep native types for in-process readers; `encode` returns the wire form."""
    def withheld(at):
        text = f"Withheld ({at})."
        if reject:
            from .common import Refusal
            raise Refusal(f"{CREDENTIAL_REFUSED} {text}", "credential_refused")
        return text

    safe = value
    if check(value) is not None:
        public = {("results", i, "token"): token for i, token in enumerate(card_tokens)}
        safe = _screen_values(value, public, position, withheld)
    return encode(safe) if encode else safe


def _audit_slot_name(row, detail) -> bool:
    """A credential-store audit identifies a fixed slot and destination, both public."""
    if row.get("document_type") != "secret" or row.get("action") not in ("set_secret", "remove_secret"):
        return False
    encoded = detail if isinstance(detail, str) else None
    if encoded is not None:  # the bound audit column, before the audit read decodes it
        try:
            detail = json.loads(encoded)
        except (ValueError, RecursionError):
            return False
    if not isinstance(detail, dict) or detail.keys() != {"secret", "for"} or check(detail["for"]):
        return False
    from .common import Refusal
    from .secrets import _item
    try:
        _item(detail["secret"], detail["for"])
    except Refusal:
        return False
    return encoded is None or encoded == json.dumps(detail, sort_keys=True)


class _PageText(HTMLParser):
    """Read each text node and attribute value of a page, and keep its stylesheet and script apart."""
    def __init__(self):
        super().__init__()
        self.fields = []
        self.code = []
        self._in_code = False

    def handle_data(self, data):
        (self.code if self._in_code else self.fields).append(data)

    def handle_comment(self, data):
        self.fields.append(data)

    def handle_starttag(self, tag, attrs):
        self.fields.extend(part for pair in attrs for part in pair if part)
        if tag in ("script", "style"):
            self._in_code = True

    def handle_endtag(self, tag):
        if tag in ("script", "style"):
            self._in_code = False


def screen_html(page: str) -> str:
    """The last net over a rendered page, whose data was screened field by field: each text node and attribute
    value is read on its own, never the markup."""
    reader = _PageText()
    reader.feed(page)
    reader.close()
    # A stylesheet's and a script's braces are code, not held JSON.
    if any(_holds_key(field) for field in reader.fields) or any(scan_text(code) for code in reader.code):
        return "Withheld (field 1)."
    return page


_PRIVATE_KEY_SPAN = re.compile(
    r"-----BEGIN [A-Z0-9 ]*PRIVATE KEY-----.*?(?:-----END [A-Z0-9 ]*PRIVATE KEY-----|\Z)", re.S)
_BLANKLESS = re.compile(r"\S+")
_LINE = re.compile(r"[^\r\n]*")
_QUOTES = ('\\"', "\\'", '"', "'")  # a quote, escaped or not
_SCHEME = re.compile(r"(?i)(?:basic|bearer|token|apikey|api-key|key)[ \t]+(?=\S)")


# The rest of a line that only opens a value, which then goes on below it: an authorization's scheme, quoted or not,
# a block mark with or without a comment, or an opening bracket, each with or without a tag or an anchor before it,
# or a tag or an anchor alone.
_SCHEMES = r"(?:basic|bearer|token|apikey|api-key|key|digest|negotiate|ntlm|oauth|hmac|aws4-hmac-sha256)"
_OPENER = re.compile(
    _SCHEMES + r"""|\\?['"]""" + _SCHEMES + r"""[ \t]*\\?['"][ \t]*,?"""
    r"""|(?:(?:!\S*|&\S+)[ \t]+)*(?:[|>](?:[ \t]*[0-9+-])*(?:[ \t]+#.*)?|[\[{(][\[{( \t]*)"""
    r"""|(?:!![A-Za-z]+|&[A-Za-z_]\w*)(?:[ \t]+#.*)?""", re.IGNORECASE)
# The mark of a here-document, wherever it stands in that rest: the value is the lines below.
_HERE_DOCUMENT = re.compile(r"""<<[-~]?[ \t]*\\?['"]?\w""")
# Tags and anchors of any shape, and nothing else: with text below them, the value is there.
_TAGS = re.compile(r"[!&]\S*(?:[ \t]+[!&]\S*)*(?:[ \t]+#.*)?")
# The mark of a string that may run over lines, as a PowerShell here-string does.
_AT_STRING = re.compile(r"""@\$?\\?(['"])""")
# What follows a quoted value that goes on: a plus, here or on a later line; another joining mark; a word or a dot that
# touches the value; or, after a blank space, a dot or a further string with something in it.
_JOINED = re.compile(
    r"""\s*\+|[ \t]*(?:&|%|\|\||<<|\.\.(?!\.))|\.?(?:\\?['"`]|\$\{?)?\w"""
    r"""|[ \t]+(?:\.|(?:[rRbBfFuUN]|[rR][bBfF]|[bBfF][rR]|[@$]{1,2})?\\?['"`])(?=[^\r\n]*[^\s,;.\]})'"\\])""")
_BRACKETS = ("[]", "{}", "()")
_INK = re.compile(r"\S")
# What may follow a value on its line without being a part of it.
_CLOSING = re.compile(r"""[ \t,;.\]})'"\\]*""")


def value_end(text: str, at: int) -> int:
    """Where the value after a credential's name ends: its closing quote, or the first blank space."""
    for quote in _QUOTES:
        if text.startswith(quote, at):
            # An ordinary closing quote follows an even run of backslashes. In a
            # JSON-escaped string those slashes are doubled and the quote adds one.
            pos = at + len(quote)
            while (close := text.find(quote[-1], pos)) != -1:
                run = close
                while run > pos and text[run - 1] == "\\":
                    run -= 1
                if (close - run) % (2 * len(quote)) == len(quote) - 1:
                    return close + 1
                pos = close + 1
            return len(text)
    found = _BLANKLESS.match(text, at)
    return found.end() if found else at


def _secret_end(text: str, name: str, at: int) -> int:
    """Where the whole secret after a name ends, for removal: a quoted value at its closing quote; an
    authorization's scheme and value together; any other value at the end of its line."""
    if text.startswith(_QUOTES, at):
        return value_end(text, at)
    if "authorization" in name.lower():
        scheme = _SCHEME.match(text, at)
        if scheme:
            return value_end(text, scheme.end())
    return _LINE.match(text, at).end()


def _quoted_end_unsure(text: str, name: str, at: int) -> bool:
    """Whether a quoted value may go on past its closing quote: the same quote follows at once, more is joined to it,
    a backtick escapes the quote, or it is one word after an authorization's name, as a scheme is, and more follows on
    the line."""
    authorization = "authorization" in name.lower()
    scheme = _SCHEME.match(text, at) if authorization else None
    if scheme:
        at = scheme.end()
    quote = next((q for q in _QUOTES if text.startswith(q, at)), None)
    if quote is None:
        return False
    end = value_end(text, at)
    if text.startswith(quote, end) or _JOINED.match(text, end) or text.endswith("`", 0, end - len(quote)):
        return True
    return (authorization and not scheme and len(text[at + len(quote):end - len(quote)].split()) < 2
            and not _CLOSING.fullmatch(_LINE.match(text, end).group()))


def _goes_on(text: str) -> bool:
    """Whether the end of a named secret is not certain, as when it goes on below the line that names it: no span
    can then be trusted to hold it."""
    for label, shape in CREDENTIAL_SHAPES:
        if label != "password_assignment":
            continue
        for found in shape.finditer(text):
            line = _LINE.match(text, found.end())
            rest = line.group().strip()
            bare = rest.replace("\\", "")  # three quotes in a row, escaped or not, may hold lines
            if '"""' in bare or "'''" in bare or _quoted_end_unsure(text, found.group(), found.end()):
                return True
            # An odd backtick opens a string over lines, or carries the line on.
            mark = _AT_STRING.search(rest)
            if rest.count("`") % 2 or mark and rest.count(mark[1]) % 2:
                return True
            # With text below: tags alone, or one word under an authorization's name, as a scheme is.
            if _INK.search(text, line.end()) and (_TAGS.fullmatch(rest) or "authorization" in found.group().lower()
                                              and len(rest.rstrip(" \t,;.:+])}").split()) == 1):
                return True
            # A backslash at the end of a line carries the value on, after text too.
            opened = rest.removeprefix("@")
            if _OPENER.fullmatch(rest) or _HERE_DOCUMENT.search(rest) or rest.endswith("\\") or any(
                    opened.startswith(left) and opened.count(left) > opened.count(right) for left, right in _BRACKETS):
                return True
    return False


def _secret_spans(text: str) -> list[tuple[int, int]]:
    """The spans of a text that the shared shapes mark as secret, overlapping ones merged."""
    spans = [found.span() for found in _PRIVATE_KEY_SPAN.finditer(text)]
    for label, shape in CREDENTIAL_SHAPES:
        if label == "password_assignment":
            spans.extend((found.start(), _secret_end(text, found.group(), found.end()))
                         for found in shape.finditer(text))
        elif label != "private_key":
            spans.extend(found.span() for found in shape.finditer(text))
    merged = []
    for start, end in sorted(spans):
        if merged and start <= merged[-1][1]:
            merged[-1] = (merged[-1][0], max(merged[-1][1], end))
        else:
            merged.append((start, end))
    return merged


def strip_key(text, position: str = "field 1"):
    """Remove the key-shaped text from one plain string, keeping the rest as it reads. Where the end of a secret is
    not certain, or what is left still matches, the fixed text for the position is returned instead."""
    if not isinstance(text, str) or check(text) is None:
        return text
    if _goes_on(text):
        return f"Withheld ({position})."
    kept, at = [], 0
    for start, end in _secret_spans(text):
        kept.append(text[at:start])
        at = end
    out = "".join(kept) + text[at:]
    return f"Withheld ({position})." if check(out) else out


def shown_text(text, position: str):
    """A plain string as shown: any key-shaped text removed, or its position when nothing is left."""
    cleaned = strip_key(text, position)
    if cleaned != text and not cleaned.strip():
        return f"Withheld ({position})."
    return cleaned


def strip_keys(value, position: str = "field 1", depth: int = 0):
    """A record whose strings have lost their key-shaped text. Field names and named fields are for `screen`."""
    if depth >= JSON_DEPTH:
        return f"Withheld ({position})."
    if isinstance(value, dict):
        return {key: strip_keys(item, f"field {index}", depth + 1)
                for index, (key, item) in enumerate(value.items(), 1)}
    if isinstance(value, list):
        return [strip_keys(item, f"row {index}", depth + 1) for index, item in enumerate(value, 1)]
    return shown_text(value, position)


def _holds_key(text: str) -> bool:
    """Whether one string value holds a key. A string that is itself a JSON document is read by its decoded values,
    never by its encoding, and a field in it named as a credential may hold no object either."""
    if text.lstrip().startswith(("{", "[")):
        try:
            held = json.loads(text, object_pairs_hook=_EveryPair)
        except (ValueError, RecursionError):
            pass
        else:
            return _withholds(held, in_text=True)
    return check(text) is not None


def _withholds(value, in_text: bool = False) -> bool:
    """Whether reading value by value finds anything to withhold."""
    found = []
    _screen_values(value, {}, "field 1", lambda at: found.append(at) or at, in_text)
    return bool(found)


def holds_key(value) -> bool:
    """The one rule for a card, when it is proposed and when it is approved: whether `screen` would withhold
    anything of it."""
    return check(value) is not None and _withholds(value)


def _screen_values(value, public, position, withheld, in_text=False):
    """Withhold each matching string, field name and named field, retaining the surrounding record and its types.
    `in_text` marks JSON decoded from a string: it is never an audit row, and its named fields may hold no object.
    A value too deep to walk, as JSON held in strings in turn can be, is withheld whole."""
    named = _named_in_text if in_text else _named_field

    def visit(item, position, path):
        if len(path) >= JSON_DEPTH:
            return withheld(position)
        if isinstance(item, dict):
            safe = {}
            for index, (key, child) in enumerate(item.items(), 1):
                field = f"{position}, field {index}" if position.startswith("row ") else f"field {index}"
                child_path = (*path, key)
                if key == "detail" and not in_text and _audit_slot_name(item, child):
                    safe[key] = child
                elif child_path in public and public[child_path] == child and not check(child):
                    # A waiting-page selection identifies a card in this batch.
                    safe[key] = child
                elif isinstance(key, str) and check(key) or named(key, child):
                    safe[field] = withheld(field)
                else:
                    safe[key] = visit(child, field, child_path)
            return safe
        if isinstance(item, (list, tuple)):
            return [visit(child, f"row {index}", (*path, index - 1)) for index, child in enumerate(item, 1)]
        return withheld(position) if isinstance(item, str) and _holds_key(item) else item

    try:
        return visit(value, position, ())
    except RecursionError:
        pass  # withheld outside the handler, so a refusal carries nothing of the walk
    return withheld(position)


_door_logging = ContextVar("erpclaw_door_logging", default=False)


UNFORMATTED_LOG = "A log message could not be formatted."


def _screen_record(record):
    try:
        held = [record.getMessage(), record.args]
    except Exception:  # a bad log line must not stop the call that wrote it
        record.msg, record.args = UNFORMATTED_LOG, ()
    else:
        if check(held):
            record.msg, record.args = "Withheld (field 1).", ()
    if record.exc_info:
        trace = logging.Formatter().formatException(record.exc_info)
        if check(trace):
            record.exc_info = None
            record.exc_text = "Withheld (field 1)."
    for index, (name, value) in enumerate(vars(record).copy().items(), 1):
        position = f"field {index}"
        if check(name):
            del vars(record)[name]
            vars(record)[position] = screen(name, position)
            continue
        try:
            held = value if isinstance(value, (str, dict, list, tuple)) else str(value)
        except Exception:  # an extra value with no text is never shown
            vars(record)[name] = f"Withheld ({position})."
            continue
        if _named_field(name, value) or check(held):
            vars(record)[name] = f"Withheld ({position})."
    # Queue handlers carry the marker to the thread that formats the final line.
    record._erpclaw_checked_log = True


def install_log_screen():
    """Mark core and books-server records at creation and screen their final formatted lines."""
    original = logging.Logger.makeRecord
    if getattr(original, "_erpclaw_screens_door", False):
        return
    original_format = logging.Handler.format

    def make_record(logger, *args, **kwargs):
        record = original(logger, *args, **kwargs)
        if logger.name.startswith(("erpclaw_core.", "erpclaw_books_server.")) or _door_logging.get():
            _screen_record(record)
        return record

    def format_record(handler, record):
        rendered = original_format(handler, record)
        return screen(rendered) if getattr(record, "_erpclaw_checked_log", False) else rendered

    make_record._erpclaw_screens_door = True
    logging.Logger.makeRecord = make_record
    logging.Handler.format = format_record


@contextmanager
def checked_logs():
    """Include plugin and library records emitted during a door call."""
    token = _door_logging.set(True)
    try:
        yield
    finally:
        _door_logging.reset(token)


def scan(messages: list[dict], tools: list[dict]) -> str | None:
    """The label of the first credential anywhere in a list of messages and tools, or None."""
    return check([messages, tools])


WITHHELD = "(message withheld: it held a credential)"


def scrub(text: str) -> str:
    """Keep only unique shape labels and a fixed sentence when any match is found.

    The whole message is withheld: pattern matches need not span a private-key body,
    an assignment's value, or the surrounding owner words to protect all of them.
    """
    label = check(text)
    if label is None:
        return text
    labels = {label}
    if label != UNREADABLE:
        try:
            for held in _texts(text):
                labels.update(name for name, shape in CREDENTIAL_SHAPES if shape.search(held))
            if any(_named_field(k, v) for k, v in _fields(text)):
                labels.add("password_assignment")
        except (_Unreadable, RecursionError):
            labels = {UNREADABLE}
    return " ".join(sorted(labels)) + " " + WITHHELD


def refuse(value) -> None:
    """Refuse before a write, using only fixed text and never retaining the matched value."""
    if check(value):
        from .common import Refusal
        raise Refusal(CREDENTIAL_REFUSED, "credential_refused")


def refuse_cells(file: str, header: list[str], rows: Iterable[tuple[int, list[str]]]) -> None:
    """Refuse the first cell of a file that holds a password or key, with its place and never its words.

    `header` holds the cells of row 1 and `rows` each data row as (line number, cells). A value under a column named
    as a password or key counts as that named value; each column's name is judged once, however many rows the file
    holds. The refusal may be kept, so a file name that itself holds a key is not repeated.
    """
    from .common import CellRefusal

    if check(file):
        file = "The file"
    named: list[bool] = []
    for index, cell in enumerate(header):
        if check(cell):
            raise CellRefusal(file, 1, index + 1)
        named.append(CREDENTIAL_FIELD.fullmatch(cell.strip()) is not None)
    for number, cells in rows:
        for index, cell in enumerate(cells):
            if check(cell) or (index < len(named) and named[index] and cell.strip()):
                raise CellRefusal(file, number, index + 1)
