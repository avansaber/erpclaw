"""The card page: card JSON in, HTML string out.

Yes, No and Change send the ``version`` of the card on the page, so a page
that still shows an older card can neither approve nor decline the fresh card
that replaced it.
"""
from __future__ import annotations

import html
from datetime import datetime, timezone
from urllib.parse import quote

from ..cards import seconds_left
from .result import result_block
from .style import STYLE

_QUESTION = "Do you want to go ahead?"
_FOOT_TAIL = "Rechecked before saving."


def _esc(value) -> str:
    return html.escape(str(value if value is not None else ""), quote=True)


_PHOTO_TYPES = ("image/jpeg", "image/png")


def photo_html(photo, token) -> str:
    """The card's photo beside its rows, from the card's photo route: an image for PNG and JPEG, a PDF in a
    frame. Nothing when the card has no photo or no page token."""
    if not isinstance(photo, dict) or not isinstance(token, str) or not token:
        return ""
    src = _esc(f"/api/cards/{quote(token, safe='')}/photo")
    name = _esc(photo.get("name") or "")
    kind = photo.get("media_type")
    if kind in _PHOTO_TYPES:
        shown = (f"<img class=\"photo\" src=\"{src}\" alt=\"{name}\" "
                 "style=\"max-width:100%;max-height:480px;display:block\">")
    elif kind == "application/pdf":
        shown = (f"<iframe class=\"photo\" src=\"{src}\" title=\"{name}\" "
                 "style=\"width:100%;height:480px;border:0\"></iframe>")
    else:
        return ""
    return f"<figure class=\"photo-box\">{shown}<figcaption>{name}</figcaption></figure>"


def _pill(state: str) -> tuple[str, str]:
    if state == "waits":
        return "Needs your OK", "pill-waits"
    if state == "posted":
        return "Done", "pill-done"
    if state == "too_old":
        return "Too old", "pill-grey"
    if state == "replaced":
        return "Replaced", "pill-grey"
    return "Not done", "pill-grey"


def _rows_first_company(rows) -> list:
    items = [r for r in (rows or []) if isinstance(r, dict)]
    for index, row in enumerate(items):
        if row.get("label") == "Company" and index != 0:
            items.insert(0, items.pop(index))
            break
    return items


def _details(card: dict) -> str:
    books = card.get("books") if isinstance(card.get("books"), list) else []
    filled = card.get("filled_in") if isinstance(card.get("filled_in"), list) else []
    book_items = []
    for entry in books:
        if isinstance(entry, dict):
            text = entry.get("text", "")
        else:
            text = entry
        if text is None:
            continue
        book_items.append(f"<li>{_esc(text)}</li>")
    if book_items:
        book_html = "<ul>" + "".join(book_items) + "</ul>"
    else:
        book_html = "<p>Nothing is posted.</p>"
    fill_items = []
    for entry in filled:
        if not isinstance(entry, dict):
            fill_items.append(f"<li>{_esc(entry)}</li>")
            continue
        field = entry.get("field", "")
        value = entry.get("value", "")
        why = entry.get("why", "")
        text = entry.get("text", "")
        line = ""
        if field or value:
            line = f"{field}: {value}" if field and value else f"{field}{value}"
        if why:
            line = f"{line} ({why})" if line else f"({why})"
        if text:
            line = f"{line} \u2014 {text}" if line else str(text)
        fill_items.append(f"<li>{_esc(line)}</li>")
    if fill_items:
        fill_html = "<ul>" + "".join(fill_items) + "</ul>"
    else:
        fill_html = "<p>Nothing was filled in.</p>"
    by = _esc(card.get("prepared_by") or "")
    at = _esc(card.get("prepared_at") or "")
    return ("<details><summary>Show details</summary>"
            "<div class=\"details-block\">"
            "<h3>What the books get</h3>" + book_html +
            "<h3>Filled in for you</h3>" + fill_html +
            f"<h3>Prepared by {by}</h3><p>{at}</p>"
            "</div></details>")


def _script(secs: int) -> str:
    return """<script>
(function () {
  var segs = window.location.pathname.split("/");
  var tok = segs[segs.length - 1];
  var forgedEl = document.getElementById("csrf");
  var forged = forgedEl ? forgedEl.value : "";
  var oops = document.getElementById("oops");
  var versionEl = document.getElementById("version");
  var cardVersion = versionEl ? parseInt(versionEl.value, 10) : NaN;
  function fail(msg) {
    if (oops) { oops.hidden = false; oops.textContent = msg; }
  }
  function withVersion(answer) {
    if (!isNaN(cardVersion)) { answer.version = cardVersion; }
    return JSON.stringify(answer);
  }
  function send(path, body) {
    fetch("/api/cards/" + tok + path, {method: "POST",
      headers: {"Content-Type": "application/json"}, body: body})
      .then(function (r) { if (!r.ok) throw new Error("bad"); location.reload(); })
      .catch(function () { fail("Not saved. Try again."); });
  }
  function setButtonsEnabled(enabled) {
    var btns = document.querySelectorAll(".buttons button");
    for (var i = 0; i < btns.length; i++) { btns[i].disabled = !enabled; }
    var sendBtn = document.getElementById("change-send");
    if (sendBtn) { sendBtn.disabled = !enabled; }
  }
  // A Yes whose answer never arrives usable may still have posted, so
  // it is never sent again: show the checking line, keep the buttons
  // disabled, and read the card again until the server gives a state.
  // Only a card that still waits proves the Yes never arrived.
  function checkYes() {
    fail("Checking the result. Do not answer again.");
    setButtonsEnabled(false);
    function readAgain() {
      fetch("/api/cards/" + tok, {headers: {"Accept": "application/json"}})
        .then(function (r) {
          if (!r.ok) throw new Error("bad");
          return r.json();
        })
        .then(function (card) {
          if (card && card.state && card.state !== "waits") {
            location.reload();
          } else if (card && card.state === "waits") {
            setButtonsEnabled(true);
            fail("Not saved. Try again.");
          } else {
            setTimeout(readAgain, 1000);
          }
        })
        .catch(function () { setTimeout(readAgain, 1000); });
    }
    readAgain();
  }
  function sendYes(body) {
    setButtonsEnabled(false);
    fetch("/api/cards/" + tok + "/yes", {method: "POST",
      headers: {"Content-Type": "application/json"}, body: body})
      .then(function (r) { if (!r.ok) throw new Error("bad"); location.reload(); })
      .catch(function () { checkYes(); });
  }
  var yes = document.getElementById("yes");
  if (yes) {
    yes.onclick = function () { sendYes(withVersion({csrf: forged})); };
  }
  var no = document.getElementById("no");
  if (no) { no.onclick = function () { send("/no", withVersion({csrf: forged})); }; }
  var opener = document.getElementById("change-open");
  var box = document.getElementById("change-box");
  if (opener && box) { opener.onclick = function () { box.hidden = false; opener.disabled = true; }; }
  var sendChange = document.getElementById("change-send");
  if (sendChange) {
    sendChange.onclick = function () {
      var field = document.getElementById("note");
      var note = field ? field.value : "";
      if (!note || note.length > 500) { fail("Write 1 to 500 characters."); return; }
      send("/change", withVersion({note: note, csrf: forged}));
    };
  }
  var foot = document.getElementById("foot");
  var secs = %d;
  if (foot) {
    var shown = foot.getAttribute("data-secs");
    if (shown) { secs = parseInt(shown, 10); }
  }
  function fmt(s) { return Math.floor(s / 60) + ":" + String(s %% 60).padStart(2, "0"); }
  if (foot) {
    setInterval(function () {
      if (secs > 0) { secs -= 1; }
      foot.textContent = "Valid " + fmt(secs) + ". %s";
      if (secs <= 0) {
        var expired = document.getElementById("expired");
        if (expired) { expired.hidden = false; }
        var btns = document.querySelectorAll(".buttons button");
        for (var i = 0; i < btns.length; i++) { btns[i].disabled = true; }
      }
    }, 1000);
  }
})();
</script>""" % (secs, _FOOT_TAIL)


def card_page(card: dict, csrf, who, token: str | None = None) -> str:
    """The full card page as one HTML string; with the page token, the card's photo beside its rows."""
    card = card if isinstance(card, dict) else {}
    state = card.get("state", "waits")
    title = _esc(card.get("title") or card.get("action") or "")
    left = seconds_left(card, datetime.now(timezone.utc))  # the card's own expiry first
    if left is None:
        try:
            left = int(card.get("expires_in_sec", 600))
        except (TypeError, ValueError):
            left = 600
    secs = max(0, left)
    display = f"{secs // 60}:{secs % 60:02d}"
    pill_text, pill_class = _pill(state)

    rows = _rows_first_company(card.get("rows"))
    row_html = "".join(
        f"<tr><td class=\"label\">{_esc(r.get('label', ''))}</td>"
        f"<td class=\"value\">{_esc(r.get('value', ''))}</td></tr>"
        for r in rows)

    warnings = card.get("warnings") if isinstance(card.get("warnings"), list) else []
    warn_items = []
    for warning in warnings:
        text = warning.get("text", "") if isinstance(warning, dict) else warning
        warn_items.append(f"<li><span class=\"mark\">!</span>{_esc(text)}</li>")
    warn_html = f"<ul class=\"warnings\">{''.join(warn_items)}</ul>" if warn_items else ""

    details_html = _details(card)

    fresh_html = ""
    if state == "waits" and card.get("replaces"):
        fresh_html = "<p class=\"fresh\">The books changed. This is the new card.</p>"

    question_html = f"<p class=\"question\">{_QUESTION}</p>"
    mid = ""
    if state == "waits" and card.get("approvable", True):
        mid = ("""<div class="buttons"><button id="no" class="btn-no" type="button">No</button>"""
               """<button id="change-open" class="btn-change" type="button">Change something</button>"""
               """<button id="yes" class="btn-yes" type="button">Yes, go ahead</button></div>"""
               """<div class="change-box" id="change-box" hidden>"""
               """<input id="note" type="text" maxlength="500" placeholder="What should change?">"""
               """<button id="change-send" class="btn-change" type="button">Send</button></div>"""
               """<p id="oops" class="oops" hidden></p>"""
               """<p id="expired" hidden>This card is too old. Ask again in the chat.</p>""")
    elif state == "waits":
        mid = "<p class=\"answer-line\">You can prepare this, but another person must approve it.</p>"
        mid += "<p id=\"expired\" hidden>This card is too old. Ask again in the chat.</p>"
    elif state == "posted":
        mid = "<p class=\"answer-line answer-line-yes\">You said yes.</p>"
    elif state == "declined":
        mid = "<p class=\"answer-line\">You said no. Nothing was saved.</p>"
    elif state == "change_asked":
        mid = ("<p class=\"answer-line\">You asked for a change. Nothing was saved.</p>"
               f"<p class=\"note-text\">{_esc(card.get('note') or '')}</p>")
    elif state == "too_old":
        mid = "<p class=\"answer-line\">This card is too old. Ask again in the chat.</p>"
    elif state == "replaced":
        mid = "<p class=\"answer-line\">A newer card replaced this one.</p>"
    elif state == "stopped":
        mid = "<p class=\"answer-line\">The chat stopped this card. Nothing was saved.</p>"
    else:
        mid = f"<p class=\"answer-line\">{_esc(card.get('text') or '')}</p>"

    foot_html = (f"<p class=\"foot\" id=\"foot\" data-secs=\"{secs}\">"
                 f"Valid {display}. {_FOOT_TAIL}</p>")
    csrf_html = f"<input type=\"hidden\" id=\"csrf\" value=\"{_esc(csrf or '')}\">"
    version = card.get("version")
    if isinstance(version, int) and not isinstance(version, bool):
        csrf_html += f"<input type=\"hidden\" id=\"version\" value=\"{version}\">"

    who_html = ""
    if who:
        who_html = f"<p class=\"who\">Signed in as {_esc(who)}</p>"

    under = ""
    if state in ("posted", "declined", "change_asked", "too_old",
                 "replaced", "stopped", "refused"):
        under = result_block(card)

    script_html = _script(secs) if state == "waits" else ""

    return ("<!DOCTYPE html><html lang=\"en\"><head><meta charset=\"utf-8\">"
            f"<title>{title}</title><style>{STYLE}</style></head><body>"
            f"<div class=\"page\">{who_html}<div class=\"card\">"
            "<div class=\"card-head\"><div class=\"head-left\">"
            "<span class=\"triangle\">\u26a0</span>"
            f"<div><p class=\"confirm\">CONFIRM</p><h1 class=\"title\">{title}</h1></div>"
            "</div>"
            f"<span class=\"pill {pill_class}\">{_esc(pill_text)}</span></div>"
            f"<div class=\"rows\"><table>{row_html}</table>{photo_html(card.get('photo'), token)}</div>"
            f"{warn_html}{details_html}{fresh_html}{question_html}{mid}{foot_html}{csrf_html}"
            "</div>"
            f"{under}</div>{script_html}</body></html>")
