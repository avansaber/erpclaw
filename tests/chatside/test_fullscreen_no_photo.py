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
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO))
sys.path.insert(0, str(REPO / "tests" / "chatside"))

from _opencode_tree import PIN, make_tree, remove_tree, source_dir  # noqa: E402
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
    env = dict(os.environ, TMPDIR=str(temp))
    r = subprocess.run([_bun(), "test", "--timeout", "30000", f"./{SUITE}"], cwd=tree / "packages" / "tui",
                       env=env, capture_output=True, text=True, timeout=600)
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


def test_live_the_full_screen_chat_sends_no_pasted_photo(tmp_path):
    """The built full-screen chat: a pasted photo path shows the words and the message goes with its text alone;
    then a dragged HEIC (its ``file://`` address) shows the words again and the next message goes alone too. The
    model's requests hold both texts and nothing of either photo: no image, no bytes, no path. Then a dragged PDF (a
    scanned receipt; its quoted path with a space) shows the words once more and its message goes alone: the requests
    hold its text and nothing of the PDF (no bytes, no ``data:`` address, no path, no name)."""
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

        def watch_words() -> None:
            terminal.update(screen.text())
            terminal.seen = False
            terminal.watch = _shows_words

        def composer_holds(text: str) -> bool:
            return any(text in line for line in lines())

        # A pasted photo path: the words, and the composer keeps its text only.
        screen.send("Taxi to the airport ")
        assert fullscreen._wait_for(lambda: composer_holds("Taxi to the airport"), 15), "\n".join(lines())
        watch_words()
        screen.send(_paste(str(jpeg)))
        assert fullscreen._wait_for(shown_since, 30), "\n".join(lines())
        assert not composer_holds("[Image") and not composer_holds("receipt.jpg"), "\n".join(lines())
        screen.send("\r")
        assert fullscreen._wait_for(lambda: fullscreen._model_saw(mock_server, "Taxi to the airport"), 120), \
            (len(mock_server.requests), "\n".join(lines()))
        assert fullscreen._wait_for(lambda: composer_holds("Noted."), 60), "\n".join(lines())

        # The words leave after their time; a dragged HEIC (its address) brings them back.
        assert fullscreen._wait_for(lambda: not shows(), 15), "\n".join(lines())
        screen.send("Hotel for two nights ")
        assert fullscreen._wait_for(lambda: composer_holds("Hotel for two nights"), 15), "\n".join(lines())
        watch_words()
        screen.send(_paste(heic.as_uri()))
        assert fullscreen._wait_for(shown_since, 30), "\n".join(lines())
        assert not composer_holds("[Image") and not composer_holds("IMG_0042"), "\n".join(lines())
        screen.send("\r")
        assert fullscreen._wait_for(lambda: fullscreen._model_saw(mock_server, "Hotel for two nights"), 120), \
            (len(mock_server.requests), "\n".join(lines()))

        assert _leaks(mock_server.requests, photos, jpeg.read_bytes()) == [], mock_server.requests[-1:]

        # A PDF is a photo here: a dragged PDF (its quoted path with a space) brings the words back, and its message
        # goes with its text alone.
        assert fullscreen._wait_for(lambda: not shows(), 15), "\n".join(lines())
        screen.send("Paint and brushes ")
        assert fullscreen._wait_for(lambda: composer_holds("Paint and brushes"), 15), "\n".join(lines())
        watch_words()
        screen.send(_paste(f"'{pdf}'"))
        assert fullscreen._wait_for(shown_since, 30), "\n".join(lines())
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
