"""The full-screen chat sends no photo: it refuses an image, or a PDF, before anything is sent.

The full-screen chat reaches the model, and it has no photo question: that question, the HEIC refusal and the Exif
removal live on the chat page only. So an image joins no message there. Each way in is refused with the words
"Photos are sent only from the chat page, where ERPClaw asks you first.", and the text of the message goes on alone:

- an image from the clipboard (the paste key, also the empty paste some terminals send for an image);
- a pasted or dragged image file path: one path or several, quoted, escaped or as a ``file://`` address (a terminal
  pastes the path of a dragged file), of any image ending (JPEG, PNG, HEIC, SVG among them); the path attaches nothing
  and stays out of the text, and an SVG's source never goes as text;
- an image that comes back into the composer (a restored message, a draft, the prompt history): it is left out of the
  message when it is sent.

A PDF is a photo here (a scanned receipt is one to the owner, and the chat page asks its photo question for a PDF
too), so each of those ways refuses a PDF the same way, with the same words: PDF data from the clipboard, a pasted or
dragged PDF file path (quoted, escaped or as a ``file://`` address, alone or among other paths), and a PDF that comes
back into the composer. A paste that holds a PDF and an image together is refused whole.

Nothing about the image or the PDF reaches the provider: not the file, not its bytes as base64 or as text, not a
``data:`` address, not its path or its name. The chat page and its photo question are unchanged.

Its patch (``40-erpclaw-fullscreen-no-photo.patch``) is checked by its bun suite in a copy of the pinned source with
every patch applied, and live through the built program (``ERPCLAW_CHAT_PATH``) in a pseudo-terminal beside the
full-screen chat's own live test, with loopback stand-ins only.
"""
from __future__ import annotations

import base64
import json
import os
import re
import subprocess
import sys
import time
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO))
sys.path.insert(0, str(REPO / "tests" / "chatside"))

from _opencode_tree import (  # noqa: E402
    PIN, bun_environment, bun_running_test, make_tree, remove_tree, source_dir,
)
from tests.support.work_wait import run_with_outer_limit  # noqa: E402
from chatside import mock_model as mock_model_mod  # noqa: E402
from chatside import settings as S  # noqa: E402

PATCHES = REPO / "chatside" / "patches"
README = PATCHES / "README.md"
PATCH_NAME = "erpclaw-fullscreen-no-photo.patch"
PHOTO_PATCHES = ("37-erpclaw-receipt-photo.patch", "39-erpclaw-receipt-photo-once.patch",
                 "35-erpclaw-run-card-link.patch")
MODULE = "packages/tui/src/component/prompt/erpclaw-no-photo.ts"
COMPOSER = "packages/tui/src/component/prompt/index.tsx"
SUITE = "test/erpclaw-no-photo.test.tsx"
WORDS = "Photos are sent only from the chat page, where ERPClaw asks you first."
# How long the live cases watch every redraw for the words after a paste: a loaded machine has taken more than 30 s
# to draw them, while the chat behaved right.
WORDS_WAIT_S = 60

# A phone's HEIC, as a file on this computer (the chat reads no HEIC as an image: before, its path went as text).
HEIC = bytes.fromhex("000000186674797068656963") + b"heic receipt pixels from a phone"
# A scanned receipt as a PDF, as a file on this computer: a photo to the owner.
PDF = b"%PDF-1.4\n1 0 obj << /Type /Catalog >> endobj\n% scanned receipt Acme Hardware total 87.40\n%%EOF\n"


def _patch() -> Path:
    found = sorted(PATCHES.glob(f"*-{PATCH_NAME}"))
    assert len(found) == 1, f"one patch named *-{PATCH_NAME} expected: {found}"
    return found[0]


def _added(patch: Path, name: str) -> str:
    out: list[str] = []
    inside = False
    for line in patch.read_text(encoding="utf-8").splitlines():
        if line.startswith("diff --git "):
            inside = line.endswith(f" b/{name}")
        elif inside and line.startswith("+") and not line.startswith("+++"):
            out.append(line[1:])
    return "\n".join(out)


def _bun() -> str:
    for cand in (os.environ.get("BUN"), str(Path.home() / ".bun" / "bin" / "bun"), "bun"):
        if cand and (Path(cand).is_file() or cand == "bun"):
            return cand
    pytest.skip("bun is missing")


# ---------------------------------------------------------------------------
# The patch, its place and its README line
# ---------------------------------------------------------------------------

def test_the_patch_follows_the_photo_patches_and_touches_the_full_screen_chat_only():
    """The patch comes after the chat page's photo patches and after the patch that lets the full-screen chat reach
    the model; it changes the full-screen chat's composer only (never the chat page, the server or the books proxy);
    it holds the words once, as one value; the README names it after patch 39 with the words. A PDF counts as a photo
    in it (its ending and its type, the clipboard's included), and its README line says PDFs are refused too."""
    patch = _patch()
    names = sorted(p.name for p in PATCHES.glob("*.patch"))
    for earlier in PHOTO_PATCHES:
        assert names.index(earlier) < names.index(patch.name), names
    files = [line.split(" b/", 1)[1] for line in patch.read_text(encoding="utf-8").splitlines()
             if line.startswith("diff --git ")]
    assert sorted(files) == sorted([MODULE, COMPOSER, "packages/tui/" + SUITE]), files

    module = _added(patch, MODULE)
    assert f'export const ERPCLAW_NO_PHOTO = "{WORDS}"' in module
    composer = _added(patch, COMPOSER)
    assert WORDS not in composer
    assert "refusePhoto()" in composer and "erpclawPastedPhoto(" in composer and "erpclawWithoutPhotos(" in composer

    readme = README.read_text(encoding="utf-8")
    assert readme.index(PHOTO_PATCHES[1]) < readme.index(patch.name)
    line = next(one for one in readme.splitlines() if one.startswith(f"- {patch.name}:"))
    assert f'"{WORDS}"' in line, line
    assert "full-screen chat" in line and "chat page is unchanged" in line, line

    assert '".pdf",' in module and "application\\/(x-)?pdf" in module, module
    assert "erpclawPhotoType(content?.mime)" in composer, composer
    assert "PDF goes as before" not in line, line
    assert "PDFs are refused too" in line and "PDF and an image together is refused whole" in line, line


# ---------------------------------------------------------------------------
# The full-screen chat's own suite: every way an image or a PDF joins a message
# ---------------------------------------------------------------------------

@pytest.fixture(scope="module")
def tree(tmp_path_factory):
    src = source_dir()
    if not (src / "node_modules").is_dir():
        pytest.skip("opencode source folder has no installed packages")
    dst = tmp_path_factory.mktemp("opencode-no-photo") / "src"
    make_tree(dst, PIN, sorted(PATCHES.glob("*.patch"), key=lambda p: p.name))
    for rel in ["node_modules", *[f"packages/{p}/node_modules" for p in os.listdir(src / "packages")]]:
        link, target = dst / rel, src / rel
        if target.is_dir() and not link.exists():
            link.parent.mkdir(parents=True, exist_ok=True)
            link.symlink_to(target)
    yield dst
    remove_tree(dst)


# The one limit of a bun run of the suite, in seconds.
OUTER_LIMIT_S = 1800


def _run_suite(tree, env):
    """The suite in one bun run. Bun's limit for one test is off (it is wall-clock time for processor work, and the
    app's cold start falls in the first test); the run has one outer limit, and the failure at the limit names the test
    that was running. The run gets an environment built from an allow list (the suite's own variables are `env`), so that
    the console shows each test as it ends."""
    shown = bun_environment(env)
    cwd = tree / "packages" / "tui"
    command = [_bun(), "test", "--timeout", "0", f"./{SUITE}"]
    return run_with_outer_limit(command, cwd, shown, OUTER_LIMIT_S, lambda output: bun_running_test(output, command, cwd))


def test_the_full_screen_chat_refuses_every_image_and_pdf_and_sends_the_text(tree, tmp_path):
    """The clipboard's image, a pasted path (plain, quoted, escaped, a ``file://`` address, a HEIC, an SVG, two
    paths) and a copied path from the clipboard: each shows the words, attaches nothing and leaves the composer's
    text as it was; the message then goes with its text and no file, and no request holds the photo's bytes (as
    base64 or as text) or its path. An image restored into the composer is left out at send, with the words, and a
    PDF there is left out with it.

    Then the PDF, each way the image comes in: PDF data from the clipboard (the paste key and the empty paste), a
    pasted PDF path (plain, quoted and escaped with a space and a capital ending, a ``file://`` address, two PDF
    paths) and a copied PDF path from the clipboard: each shows the words, and the message goes with its text alone,
    with nothing of the PDF (no bytes as base64 or as text, no ``data:`` address, no path, no name). A paste of a PDF
    and an image together (two paths, also an image's address with a PDF's quoted path) is refused whole."""
    temp = tmp_path / "bun-temp"
    temp.mkdir()
    env = {"TMPDIR": str(temp)}
    r = _run_suite(tree, env)
    out = r.stdout + r.stderr
    assert r.returncode == 0, out[-6000:]
    assert re.search(r"\b20 pass\b", out) and re.search(r"\b0 fail\b", out), out[-4000:]


# ---------------------------------------------------------------------------
# Live: the built full-screen chat in a pseudo-terminal
# ---------------------------------------------------------------------------

def _camera_jpeg() -> bytes:
    """A real photo as a camera writes it: a JPEG with an Exif block (the chat server decodes an image it is sent)."""
    import io

    from PIL import Image

    exif = Image.Exif()
    exif[0x010F] = "Acme camera"  # Make
    exif[0x010E] = "Acme receipt from a camera"  # ImageDescription
    out = io.BytesIO()
    Image.new("RGB", (64, 48), (200, 180, 160)).save(out, "JPEG", exif=exif)
    return out.getvalue()


def _paste(path: str) -> str:
    """What a terminal sends for a pasted text or a dragged file: its path inside the bracketed paste marks."""
    return f"\x1b[200~{path}\x1b[201~"


# One escape sequence: a CSI (its parameters and final byte), a string (OSC, DCS, APC, PM, SOS) up to its end, or a
# two-byte escape.
# The end of a synchronized update: the program closes each whole frame with it.
_FRAME_END = "\x1b[?2026l"
_SEQUENCE = re.compile(r"\x1b\[([0-9;?<>=]*)[ -/]*([@-~])|\x1b[\]P_^X][\s\S]*?(?:\x07|\x1b\\)|\x1b[@-Z\\-_]")


class _Terminal:
    """The screen as a terminal shows it: the program redraws only the cells that change, at absolute places, so its
    words are read from this grid and not from the raw output."""

    def __init__(self, rows: int = 40, cols: int = 140):
        self.rows, self.cols = rows, cols
        self.cells = [[" "] * cols for _ in range(rows)]
        self.row = self.col = 0
        self.done = 0
        # A check run on every whole frame the program drew (it closes each frame with the end of a synchronized
        # update), and whether it held on one since it was set: a toast that came and went between two reads of a
        # busy machine still counts.
        self.watch = None
        self.seen = False

    def update(self, raw: str) -> list[str]:
        data = raw[self.done:]
        end = len(data)
        last = data.rfind("\x1b")
        if last != -1 and not _SEQUENCE.match(data, last):
            end = last  # an escape sequence still on its way: read it with the next output
        chunk, pos = data[:end], 0
        while True:
            close = chunk.find(_FRAME_END, pos)
            if close == -1:
                break
            self._feed(chunk[pos:close + len(_FRAME_END)])
            pos = close + len(_FRAME_END)
            if self.watch is not None and not self.seen and self.watch(["".join(line) for line in self.cells]):
                self.seen = True
        self._feed(chunk[pos:])
        self.done += end
        return ["".join(line) for line in self.cells]

    def _feed(self, data: str) -> None:
        pos = 0
        while pos < len(data):
            m = _SEQUENCE.match(data, pos)
            if m:
                if m.group(2):
                    self._csi(m.group(1), m.group(2))
                pos = m.end()
                continue
            ch = data[pos]
            pos += 1
            if ch == "\r":
                self.col = 0
            elif ch == "\n":
                self.row += 1
            elif ch == "\b":
                self.col = max(0, self.col - 1)
            elif ch >= " " and ch != "\x7f":
                if 0 <= self.row < self.rows and 0 <= self.col < self.cols:
                    self.cells[self.row][self.col] = ch
                self.col += 1

    def _csi(self, params: str, final: str) -> None:
        if params.startswith(("?", ">", "<", "=")):
            return
        nums = [int(one) if one else 0 for one in params.split(";")] if params else []
        first = nums[0] if nums else 0
        if final in "Hf":
            self.row = max(1, first) - 1
            self.col = max(1, nums[1] if len(nums) > 1 else 1) - 1
        elif final == "J" and first in (2, 3):
            self.cells = [[" "] * self.cols for _ in range(self.rows)]
        elif final == "K" and 0 <= self.row < self.rows:
            start = 0 if first in (1, 2) else self.col
            stop = self.col + 1 if first == 1 else self.cols
            for col in range(start, min(stop, self.cols)):
                self.cells[self.row][col] = " "
        elif final == "C":
            self.col += max(1, first)
        elif final == "D":
            self.col = max(0, self.col - max(1, first))
        elif final == "A":
            self.row = max(0, self.row - max(1, first))
        elif final == "B":
            self.row += max(1, first)
        elif final == "G":
            self.col = max(1, first) - 1
        elif final == "d":
            self.row = max(1, first) - 1


def _shows_words(lines: list[str]) -> bool:
    """Whether the screen shows the words alone in their toast: it wraps them in its box, so they are read from its
    own column, and its close mark stands on their first line (no title above them, such as one left by an earlier
    toast)."""
    start = WORDS[:10]
    row = next((i for i, line in enumerate(lines) if start in line), None)
    if row is None:
        return False
    column = lines[row].index(start)
    box = [line[column:].split("\u2503")[0] for line in lines[row:row + 4]]
    if not re.search(r"\sx\s*$", box[0]):
        return False
    return WORDS in " ".join(" ".join(re.sub(r"\s+x\s*$", "", line) for line in box).split())


def _leaks(requests: list, folder: Path, jpeg: bytes) -> list[str]:
    body = json.dumps(requests, default=str)
    found = []
    for name, data in (("jpeg", jpeg), ("heic", HEIC)):
        if base64.b64encode(data).decode() in body:
            found.append(f"{name} bytes as base64")
    for text in ("Acme receipt from a camera", "heic receipt pixels", "image_url", str(folder), "IMG_0042",
                 "receipt.jpg"):
        if text in body:
            found.append(text)
    if re.search(r"data:image/", body, re.I):
        found.append("data:image")
    return found


def _pdf_leaks(requests: list, folder: Path) -> list[str]:
    """Everything about the PDF that must never reach the model: its bytes (as base64 or as text), a ``data:``
    address, its path and its name."""
    body = json.dumps(requests, default=str)
    found = []
    if base64.b64encode(PDF).decode() in body:
        found.append("pdf bytes as base64")
    for text in ("scanned receipt Acme Hardware", "%PDF", str(folder), "hardware scan"):
        if text.lower() in body.lower():
            found.append(text)
    if re.search(r"data:application/(x-)?pdf", body, re.I):
        found.append("data:application/pdf")
    return found


def test_live_the_full_screen_chat_sends_no_pasted_photo(tmp_path, capsys):
    """The built full-screen chat: a pasted photo path shows the words and the message goes with its text alone;
    then a dragged HEIC (its ``file://`` address) shows the words again and the next message goes alone too. The
    model's requests hold both texts and nothing of either photo: no image, no bytes, no path. Then a dragged PDF (a
    scanned receipt; its quoted path with a space) shows the words once more and its message goes alone: the requests
    hold its text and nothing of the PDF (no bytes, no ``data:`` address, no path, no name).

    Each case watches every redraw since its paste for the words, up to ``WORDS_WAIT_S`` (60 s), and writes in the
    test's output how many seconds they took to appear (shown in the run's log, passed or failed); each case ends with
    the check that nothing of a photo or of the PDF reached the model."""
    import test_run_and_fullscreen_with_books as fullscreen

    chat_path = fullscreen._resolve_chat_binary()
    photos = tmp_path / "photos"
    photos.mkdir()
    jpeg = photos / "receipt.jpg"
    jpeg.write_bytes(_camera_jpeg())
    heic = photos / "IMG_0042.HEIC"
    heic.write_bytes(HEIC)
    pdf = photos / "Acme hardware scan.pdf"
    pdf.write_bytes(PDF)
    mock_server, mock_url = mock_model_mod.start([{"text": "Noted."}] * 8)
    screen = None
    try:
        books_url = __import__("tests.books_standin", fromlist=["url"]).url()
        cfg = S.render(books_url=books_url, model="mock/mock-small", mock_url=mock_url)
        env, work = fullscreen._run_env(tmp_path / "trial", "made-up")
        env.pop("OPENCODE_PRINT_LOGS", None)
        (work / "opencode.json").write_text(json.dumps(cfg, indent=2), encoding="utf-8")
        screen = fullscreen._Screen([chat_path, "--standalone"], env, work)
        # The composer is ready once it names the chat's model (a first turn waits for the books itself).
        assert fullscreen._wait_for(lambda: "mock-small" in screen.plain(), 90), screen.plain()[-3000:]

        terminal = _Terminal()

        def lines() -> list[str]:
            return terminal.update(screen.text())

        def shows() -> bool:
            return _shows_words(lines())

        def shown_since() -> bool:
            """Whether a whole frame showed the words since the watch was set (the toast lasts five seconds, and a
            busy machine may read the screen less often than that)."""
            lines()
            return terminal.seen

        pasted_at = [0.0]

        def watch_words() -> None:
            terminal.update(screen.text())
            terminal.seen = False
            terminal.watch = _shows_words
            pasted_at[0] = time.monotonic()

        def words_shown(case: str) -> bool:
            """Wait on the redraw watch for the words, up to ``WORDS_WAIT_S``, and write in the test's output how long
            they took to appear since the paste (outside pytest's capture, so a passed run's log shows it too)."""
            seen = fullscreen._wait_for(shown_since, WORDS_WAIT_S)
            took = time.monotonic() - pasted_at[0]
            if seen:
                line = f"the words took {took:.1f} s to appear (window {WORDS_WAIT_S} s)"
            else:
                line = f"the words did not appear in {took:.1f} s (window {WORDS_WAIT_S} s)"
            with capsys.disabled():
                print(f"\nfull-screen chat, {case}: {line}", flush=True)
            return bool(seen)

        def nothing_sent() -> list[str]:
            """Everything of the photos and of the PDF that reached the model so far: none may."""
            return _leaks(mock_server.requests, photos, jpeg.read_bytes()) + _pdf_leaks(mock_server.requests, photos)

        def composer_holds(text: str) -> bool:
            return any(text in line for line in lines())

        # A pasted photo path: the words, and the composer keeps its text only.
        screen.send("Taxi to the airport ")
        assert fullscreen._wait_for(lambda: composer_holds("Taxi to the airport"), 15), "\n".join(lines())
        watch_words()
        screen.send(_paste(str(jpeg)))
        assert words_shown("a pasted photo path"), "\n".join(lines())
        assert not composer_holds("[Image") and not composer_holds("receipt.jpg"), "\n".join(lines())
        screen.send("\r")
        assert fullscreen._wait_for(lambda: fullscreen._model_saw(mock_server, "Taxi to the airport"), 120), \
            (len(mock_server.requests), "\n".join(lines()))
        assert fullscreen._wait_for(lambda: composer_holds("Noted."), 60), "\n".join(lines())
        assert nothing_sent() == [], mock_server.requests[-1:]

        # The words leave after their time; a dragged HEIC (its address) brings them back.
        assert fullscreen._wait_for(lambda: not shows(), 15), "\n".join(lines())
        screen.send("Hotel for two nights ")
        assert fullscreen._wait_for(lambda: composer_holds("Hotel for two nights"), 15), "\n".join(lines())
        watch_words()
        screen.send(_paste(heic.as_uri()))
        assert words_shown("a dragged HEIC"), "\n".join(lines())
        assert not composer_holds("[Image") and not composer_holds("IMG_0042"), "\n".join(lines())
        screen.send("\r")
        assert fullscreen._wait_for(lambda: fullscreen._model_saw(mock_server, "Hotel for two nights"), 120), \
            (len(mock_server.requests), "\n".join(lines()))

        assert _leaks(mock_server.requests, photos, jpeg.read_bytes()) == [], mock_server.requests[-1:]
        assert nothing_sent() == [], mock_server.requests[-1:]

        # A PDF is a photo here: a dragged PDF (its quoted path with a space) brings the words back, and its message
        # goes with its text alone.
        assert fullscreen._wait_for(lambda: not shows(), 15), "\n".join(lines())
        screen.send("Paint and brushes ")
        assert fullscreen._wait_for(lambda: composer_holds("Paint and brushes"), 15), "\n".join(lines())
        watch_words()
        screen.send(_paste(f"'{pdf}'"))
        assert words_shown("a dragged PDF"), "\n".join(lines())
        assert not composer_holds("[PDF") and not composer_holds("hardware scan"), "\n".join(lines())
        screen.send("\r")
        assert fullscreen._wait_for(lambda: fullscreen._model_saw(mock_server, "Paint and brushes"), 120), \
            (len(mock_server.requests), "\n".join(lines()))

        assert _leaks(mock_server.requests, photos, jpeg.read_bytes()) == [], mock_server.requests[-1:]
        assert _pdf_leaks(mock_server.requests, photos) == [], mock_server.requests[-1:]
        assert screen.proc.poll() is None, screen.plain()[-3000:]
    finally:
        if screen is not None:
            screen.stop()
        mock_server.shutdown()
        mock_server.server_close()


# ---------------------------------------------------------------------------
# An editor's mention of a file, with its lines
# ---------------------------------------------------------------------------
#
# The full-screen chat beside an editor gets the file that the person names there with the lines they chose (the
# editor's `at_mentioned` message on its websocket), and writes it into the composer as `@` and the file's path with
# the lines (`#12`, `#3-7`) and its address with `?start=` and `&end=` after the name. An image or a PDF named that way
# is refused like the others: the words show, the typed text goes alone, and nothing of the file goes (not its bytes,
# not a ``data:`` address, not its path, its name or its lines).

MENTIONS_ENV = "ERPCLAW_NO_PHOTO_MENTIONS"


def test_the_ending_check_reads_a_photo_or_a_pdf_before_its_lines():
    """The patch knows a photo or a PDF by the 20 name endings the release notes name, reads a name's ending without
    the lines after it (``#12``, ``#3-7``, ``#L12``, ``?start=``, ``:12``), takes a photo or a PDF that a mention
    names out of the composer with its label before the message is read (the words show; a message of the mention
    alone sends nothing), and holds the editor's mentions in its suite as their own part; its README line says so,
    with the words."""
    patch = _patch()
    module = _added(patch, MODULE)
    # the endings the release notes name, exactly
    listed = re.search(r"const PHOTO_ENDINGS = new Set\(\[(.*?)\]\)", module, re.S).group(1)
    assert re.findall(r'"(\.[a-z0-9]+)"', listed) == [
        ".apng", ".avif", ".bmp", ".dng", ".gif", ".heic", ".heif", ".ico", ".jfif", ".jpe", ".jpeg", ".jpg", ".jxl",
        ".pdf", ".png", ".svg", ".svgz", ".tif", ".tiff", ".webp"]
    assert "const AFTER_NAME = /[?#:][^/\\\\]*$/" in module, module
    assert 'name.replace(AFTER_NAME, "")' in module, module
    assert "export function erpclawWithoutPhotoMentions<" in module, module
    assert 'file?.mention?.text.startsWith("@") === true && erpclawIsPhoto(file)' in module, module

    composer = _added(patch, COMPOSER)
    assert "erpclawWithoutPhotoMentions(store.prompt," in composer, composer
    assert "refusePhoto()\n        if (!left.prompt.text.trim()) return false" in composer, composer
    assert WORDS not in composer

    suite = _added(patch, "packages/tui/" + SUITE)
    assert f'process.env.{MENTIONS_ENV} === "1" ? test : test.skip' in suite, suite
    assert '"at_mentioned"' in suite and "an editor's mention of %s is refused with the words" in suite, suite

    line = next(one for one in README.read_text(encoding="utf-8").splitlines() if one.startswith(f"- {patch.name}:"))
    assert "an editor's mention of a file names it with its lines" in line, line
    assert "`#3-7`" in line and "`?start=3&end=7`" in line and "a message of that mention alone sends nothing" in line
    assert f'"{WORDS}"' in line, line


def test_an_editor_mention_with_its_lines_gets_the_words_and_the_typed_text_goes(tree, tmp_path):
    """The suite with its mention part (``ERPCLAW_NO_PHOTO_MENTIONS=1``): a file name with its lines names a photo by
    the ending before the lines (``scan.pdf#3-7``, ``receipt.jpg#12``, ``#12-``, ``#L3``, ``#L3-L9``,
    ``file://...receipt.jpg?start=12``, ``...scan.PDF?start=3&end=7``, ``#page=2``, ``:12``, ``:12:4``), and a text
    file with its lines does not. Then the full-screen chat beside an editor stand-in (its websocket): the editor
    mentions a PDF with a line range (``#3-7``), an image with one line (``#12``), a PDF with a space and a capital
    ending in its name (``#1-40``) and a HEIC photo (``#2-9``) between the typed words; each time the words show, the
    message goes with the typed text alone ("Fuel for the van 40.00") and no file, and no request holds the file's name,
    folder, address or lines, its bytes (as base64 or as text) or a ``data:`` address. A message of the mention alone
    sends nothing (the words show and the composer empties), and the next message goes with its text. The suite's
    other cases run with it and pass again."""
    temp = tmp_path / "bun-temp"
    temp.mkdir()
    env = {"TMPDIR": str(temp), MENTIONS_ENV: "1"}
    r = _run_suite(tree, env)
    out = r.stdout + r.stderr
    assert r.returncode == 0, out[-6000:]
    assert re.search(r"\b43 pass\b", out) and re.search(r"\b0 fail\b", out), out[-4000:]
    assert not re.search(r"\b[1-9][0-9]* skip\b", out), out[-4000:]


class _EditorBeside:
    """An editor beside the chat: the websocket its extension serves on loopback (the full-screen chat connects to
    the port in ``OPENCODE_EDITOR_SSE_PORT``), which sends the chat the editor's mention of a file with its lines."""

    def __init__(self):
        import socket
        import threading

        self.listener = socket.create_server(("127.0.0.1", 0))
        self.port = self.listener.getsockname()[1]
        self.conn = None
        self.connected = threading.Event()
        threading.Thread(target=self._serve, daemon=True).start()

    def _serve(self) -> None:
        import hashlib

        try:
            conn, _ = self.listener.accept()
        except OSError:
            return
        request = b""
        while b"\r\n\r\n" not in request:
            data = conn.recv(4096)
            if not data:
                return
            request += data
        key = re.search(rb"(?im)^sec-websocket-key:\s*(\S+)", request).group(1)
        accept = base64.b64encode(hashlib.sha1(key + b"258EAFA5-E914-47DA-95CA-C5AB0DC85B11").digest())
        conn.sendall(b"HTTP/1.1 101 Switching Protocols\r\nUpgrade: websocket\r\nConnection: Upgrade\r\n"
                     b"Sec-WebSocket-Accept: " + accept + b"\r\n\r\n")
        self.conn = conn
        self.connected.set()
        while True:  # the chat's own messages (its hello) are read and left unanswered
            try:
                if not conn.recv(4096):
                    return
            except OSError:
                return

    def mention(self, file_path: Path, line_start: int, line_end: int) -> None:
        payload = json.dumps({"jsonrpc": "2.0", "method": "at_mentioned",
                              "params": {"filePath": str(file_path), "lineStart": line_start,
                                         "lineEnd": line_end}}).encode()
        assert len(payload) < 65536
        size = bytes([len(payload)]) if len(payload) < 126 else bytes([126]) + len(payload).to_bytes(2, "big")
        self.conn.sendall(bytes([0x81]) + size + payload)

    def close(self) -> None:
        for one in (self.conn, self.listener):
            if one is not None:
                try:
                    one.close()
                except OSError:
                    pass


def _names(requests: list, file: Path) -> list[str]:
    """Anything that names a mentioned file: its name, its folder, its address and the lines the mention carried."""
    body = json.dumps(requests, default=str).lower()
    return [text for text in (file.name, file.stem, f"{file.parent.name}/", str(file.parent), "file://",
                              "?start=", "&end=") if text.lower() in body]


def test_live_an_editor_mention_with_its_lines_gets_the_words(tmp_path):
    """The built full-screen chat beside an editor stand-in: the editor mentions a scanned receipt PDF with a line
    range (``#3-7``) between the typed words, and the words show; the message goes with the typed text alone and the
    model's requests hold nothing of the PDF (no bytes, no ``data:`` address, no path, no name, no lines). Then the
    editor mentions a photo with one line (``#12``): the words show again, the next message goes with its text alone,
    and nothing of the photo reaches the model."""
    import test_run_and_fullscreen_with_books as fullscreen

    chat_path = fullscreen._resolve_chat_binary()
    mock_server, mock_url = mock_model_mod.start([{"text": "Noted."}] * 8)
    editor = _EditorBeside()
    screen = None
    try:
        books_url = __import__("tests.books_standin", fromlist=["url"]).url()
        cfg = S.render(books_url=books_url, model="mock/mock-small", mock_url=mock_url)
        env, work = fullscreen._run_env(tmp_path / "trial", "made-up")
        env.pop("OPENCODE_PRINT_LOGS", None)
        env.pop("CLAUDE_CODE_SSE_PORT", None)
        env["OPENCODE_EDITOR_SSE_PORT"] = str(editor.port)
        (work / "opencode.json").write_text(json.dumps(cfg, indent=2), encoding="utf-8")
        # The files sit in the chat's folder, as the editor's own files do: the mention names them by that path.
        receipts = work / "receipts"
        receipts.mkdir()
        pdf = receipts / "Acme hardware scan.pdf"
        pdf.write_bytes(PDF)
        jpeg = receipts / "receipt.jpg"
        jpeg.write_bytes(_camera_jpeg())
        screen = fullscreen._Screen([chat_path, "--standalone"], env, work)
        assert fullscreen._wait_for(lambda: "mock-small" in screen.plain(), 90), screen.plain()[-3000:]
        assert editor.connected.wait(30), screen.plain()[-3000:]

        terminal = _Terminal()

        def lines() -> list[str]:
            return terminal.update(screen.text())

        def shown_since() -> bool:
            lines()
            return terminal.seen

        def watch_words() -> None:
            terminal.update(screen.text())
            terminal.seen = False
            terminal.watch = _shows_words

        def composer_holds(text: str) -> bool:
            return any(text in line for line in lines())

        # A PDF with a line range between the typed words.
        screen.send("Fuel for the van ")
        assert fullscreen._wait_for(lambda: composer_holds("Fuel for the van"), 15), "\n".join(lines())
        editor.mention(pdf, 3, 7)
        assert fullscreen._wait_for(lambda: composer_holds("scan.pdf#3-7"), 30), "\n".join(lines())
        screen.send("40.00")
        assert fullscreen._wait_for(lambda: composer_holds("40.00"), 15), "\n".join(lines())
        watch_words()
        screen.send("\r")
        assert fullscreen._wait_for(shown_since, 30), "\n".join(lines())
        assert fullscreen._wait_for(lambda: fullscreen._model_saw(mock_server, "Fuel for the van 40.00"), 120), \
            (len(mock_server.requests), "\n".join(lines()))
        assert fullscreen._wait_for(lambda: composer_holds("Noted."), 60), "\n".join(lines())
        assert _pdf_leaks(mock_server.requests, receipts) == [], mock_server.requests[-1:]
        assert _names(mock_server.requests, pdf) == [], mock_server.requests[-1:]

        # A photo with one line: the words come back, and the next message goes alone too.
        assert fullscreen._wait_for(lambda: not _shows_words(lines()), 15), "\n".join(lines())
        screen.send("Taxi to the airport ")
        assert fullscreen._wait_for(lambda: composer_holds("Taxi to the airport"), 15), "\n".join(lines())
        editor.mention(jpeg, 12, 12)
        assert fullscreen._wait_for(lambda: composer_holds("receipt.jpg#12"), 30), "\n".join(lines())
        screen.send("12.50")
        assert fullscreen._wait_for(lambda: composer_holds("12.50"), 15), "\n".join(lines())
        watch_words()
        screen.send("\r")
        assert fullscreen._wait_for(shown_since, 30), "\n".join(lines())
        assert fullscreen._wait_for(lambda: fullscreen._model_saw(mock_server, "Taxi to the airport 12.50"), 120), \
            (len(mock_server.requests), "\n".join(lines()))

        assert _leaks(mock_server.requests, receipts, jpeg.read_bytes()) == [], mock_server.requests[-1:]
        assert _names(mock_server.requests, jpeg) == [], mock_server.requests[-1:]
        assert _pdf_leaks(mock_server.requests, receipts) == [], mock_server.requests[-1:]
        assert screen.proc.poll() is None, screen.plain()[-3000:]
    finally:
        if screen is not None:
            screen.stop()
        editor.close()
        mock_server.shutdown()
        mock_server.server_close()
