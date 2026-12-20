"""The waiting page: the cards that wait for one person, and the last decided ones.

``waiting_json`` builds the payload: ``mine`` (this person's own waiting
cards, from the ``own`` list the caller passes in joined with the person's
own cards from ``door.own_waiting``, which survive a restart of the
server), ``others`` (cards other people prepared that this person may
approve, from ``door.waiting`` with the page link looked up in the
``links`` map), and ``done`` (this person's last 10 decided cards).
``waiting_page`` renders that payload as one HTML page.

Both functions are plain ``def``; the caller runs them in a worker thread.
This module never touches the card store directly: the ``links`` map (and
the ``versions`` map beside it) is the whole handoff, and for this
person's own cards the map mints missing links itself (after a restart).
It never emits a card id or a digest: other people's entries the map does
not cover are left out, and a waiting card without a link is never
rendered. The Yes, No and Change forms of a card send the card's
``version``, so a page that shows an older card can neither approve nor
decline a fresh one.

Each waiting card that carries a link and a version also gets a box to
select it. The boxes sit outside the card's own forms and join the one
batch form by its id, so no form holds another; the batch form posts each
selected card as ``token:version`` to ``/api/waiting/yes``. After such a
Yes the page shows one line for each card, in the order sent.
"""
from __future__ import annotations

import html
from datetime import datetime, timedelta, timezone

from erpclaw_core import door

from .cards import Links, seconds_left
from .views.card import photo_html

_VALID_FOR = timedelta(minutes=10)  # the default for a card that names no expiry

_PILL = {"waits": "Needs your OK", "posted": "Done", "declined": "Not done",
         "change_asked": "Not done", "too_old": "Too old", "stopped": "Stopped",
         "replaced": "Replaced", "refused": "Not done"}

_STRIPPED = ("card_id", "digest")

BATCH_FORM = "approve-selected"  # the id the select boxes name in their form attribute


def _stamp(card: dict) -> str:
    stamp = card.get("prepared_at")
    return stamp if isinstance(stamp, str) else ""


def _without_keys(card: dict) -> dict:
    return {key: value for key, value in card.items() if key not in _STRIPPED}


def _shown(entry: dict, link: str, version) -> dict:
    """A door card entry as waiting card JSON with its page link: never a
    card id, never a digest."""
    shown = _without_keys(entry)
    shown.pop("version", None)
    shown["state"] = "waits"
    shown["link"] = link
    if _is_version(version):
        shown["version"] = version
    return shown


def waiting_json(engine, person, own, links, versions=None) -> dict:
    """The waiting payload: ``mine``, ``others`` and ``done``, newest first.

    ``own`` holds this person's cards as page card JSON objects, each already
    carrying its ``link`` and ``version``. ``links`` maps a door card id to its
    page link, ``versions`` a door card id to the version of its stored card.
    ``mine`` joins the stored cards with this person's own cards from
    ``door.own_waiting`` (which survive a restart of the server); a stored
    card and a door entry with the same link are one card, shown once.
    """
    mine = [_without_keys(card) for card in own if card.get("state") == "waits"]
    seen_links = {card.get("link") for card in mine if card.get("link")}
    done = [_without_keys(card) for card in own if card.get("state") != "waits"]
    done.sort(key=_stamp, reverse=True)
    others = []
    for entry in door.waiting(engine, person):
        link = links.get(entry.get("card_id"))
        if not link:
            continue
        others.append(_shown(entry, link, (versions or {}).get(entry.get("card_id"))))
    others.sort(key=_stamp, reverse=True)
    for entry in door.own_waiting(engine, person):
        link = links.get(entry.get("card_id"))
        version = (versions or {}).get(entry.get("card_id"))
        if not link:
            if not isinstance(links, Links):
                continue
            link, version = links.mint(entry)
        if link in seen_links:
            continue
        seen_links.add(link)
        mine.append(_shown(entry, link, version))
    mine.sort(key=_stamp, reverse=True)
    return {"mine": mine, "others": others, "done": done[:10]}


def _is_version(value) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def _token_of(link) -> str | None:
    if not isinstance(link, str) or not link.startswith("/a/"):
        return None
    token = link[len("/a/"):]
    return token if token else None


def _seconds_left(card: dict, now: datetime) -> int:
    """The card's own time left (its expiry first); 10 minutes from ``prepared_at`` only when it names none."""
    left = seconds_left(card, now, _VALID_FOR)
    return 0 if left is None else left


def _left_text(seconds: int) -> str:
    return f"{seconds // 60}:{seconds % 60:02d}"


def _rows_first_company(rows) -> list:
    rows = [row for row in (rows or []) if isinstance(row, dict)]
    for index, row in enumerate(rows):
        if row.get("label") == "Company" and index != 0:
            rows.insert(0, rows.pop(index))
            break
    return rows


def _pickable(card: dict) -> bool:
    """Whether a waiting card can join the batch form: it carries a page link and a version."""
    return _token_of(card.get("link")) is not None and _is_version(card.get("version"))


def _render_card(card: dict, csrf: str, others: bool, now: datetime) -> str | None:
    """One waiting card as a full card, or None when it has no page link."""
    esc = html.escape
    token = _token_of(card.get("link"))
    if token is None:
        return None
    safe_token = esc(token, quote=True)
    safe_csrf = esc(str(csrf), quote=True)
    title = esc(str(card.get("title") or card.get("action") or ""), quote=True)
    rows = [(esc(str(row.get("label", ""))), esc(str(row.get("value", ""))))
            for row in _rows_first_company(card.get("rows"))]
    warnings = [esc(str(item)) for item in (card.get("warnings") or [])]
    books = [esc(str(entry.get("text", "")))
             for entry in (card.get("books") or []) if isinstance(entry, dict)]
    filled = [esc(str(entry.get("text", "")))
              for entry in (card.get("filled_in") or []) if isinstance(entry, dict)]
    made_by = esc(str(card.get("prepared_by") or ""), quote=True)
    made_at = esc(str(card.get("prepared_at") or ""))
    link = esc(f"/a/{token}", quote=True)
    left = _seconds_left(card, now)

    parts = [f"<tr><td>{label}</td><td>{value}</td></tr>" for label, value in rows]
    body = []
    if _pickable(card):
        # Outside the card's own forms; the form attribute joins it to the batch form.
        body.append(f'<p class="pick"><label><input type="checkbox" form="{BATCH_FORM}" name="card" '
                    f'value="{safe_token}:{card["version"]}"> Select</label></p>')
    body += [f'<p class="confirm">Confirm</p><h1>{title}</h1>'
             f'<p class="pill">Needs your OK</p>',
             f"<table>{''.join(parts)}</table>{photo_html(card.get('photo'), token)}"]
    if warnings:
        body.append("<ul class=\"warnings\">"
                    + "".join(f"<li>! {item}</li>" for item in warnings) + "</ul>")
    details = ["<details><summary>Show details</summary>",
               "<h2>What the books get</h2>"]
    details.append("<ul>" + "".join(f"<li>{entry}</li>" for entry in books) + "</ul>"
                   if books else "<p>Nothing is posted.</p>")
    details.append("<h2>Filled in for you</h2>")
    details.append("<ul>" + "".join(f"<li>{entry}</li>" for entry in filled) + "</ul>"
                   if filled else "<p>Nothing was filled in.</p>")
    details.append(f"<h2>Prepared by</h2><p>{made_by} at {made_at}</p></details>")
    body.append("".join(details))
    body.append(f'<p class="open"><a href="{link}">Open this card</a></p>')
    if others:
        body.append(f"<p class=\"maker\">Prepared by {made_by}.</p>")
    body.append("<p>Do you want to go ahead?</p>")
    base = f"/api/cards/{safe_token}"
    version = card.get("version")
    version_html = (f"<input type=\"hidden\" name=\"version\" value=\"{version}\">"
                    if _is_version(version) else "")
    body.append(
        f"<div class=\"answers\">"
        f"<form method=\"post\" action=\"{base}/no\">"
        f"<input type=\"hidden\" name=\"csrf\" value=\"{safe_csrf}\">"
        f"{version_html}"
        f"<button type=\"submit\" class=\"no\">No</button></form>"
        f"<form method=\"post\" action=\"{base}/change\">"
        f"<input type=\"hidden\" name=\"csrf\" value=\"{safe_csrf}\">"
        f"{version_html}"
        f"<input type=\"text\" name=\"note\" maxlength=\"500\" "
        f"placeholder=\"What should change?\">"
        f"<button type=\"submit\" class=\"change\">Change something</button></form>"
        f"<form method=\"post\" action=\"{base}/yes\">"
        f"<input type=\"hidden\" name=\"csrf\" value=\"{safe_csrf}\">"
        f"{version_html}"
        f"<button type=\"submit\" class=\"yes\">Yes, go ahead</button></form>"
        f"</div>")
    body.append(f"<p class=\"foot\">Valid "
                f"<span data-left=\"{left}\">{esc(_left_text(left))}</span>. "
                f"Rechecked before saving.</p>")
    return f"<article class=\"card\">{''.join(body)}</article>"


def _result_lines(results) -> str:
    """The lines of a batch Yes, one for each card in the order sent: its title and its words, and for a card
    that changed since it was shown the link to its fresh card."""
    esc = html.escape
    items = []
    for line in results:
        if not isinstance(line, dict):
            continue
        title = esc(str(line.get("title") or ""))
        words = esc(str(line.get("text") or ""))
        token = _token_of(line.get("link"))
        fresh = (f' <a href="{esc(f"/a/{token}", quote=True)}">Open this card</a>'
                 if token is not None else "")
        items.append(f"<li>{title}: {words}{fresh}</li>" if title else f"<li>{words}{fresh}</li>")
    return f"<ul class=\"results\">{''.join(items)}</ul>" if items else ""


def waiting_page(payload, csrf, who, reason=None, results=None) -> str:
    """The full waiting page for one payload; ``results``, the lines of a batch Yes, under the reason."""
    esc = html.escape
    now = datetime.now(timezone.utc)
    mine = [shown for shown in
            (_render_card(card, csrf, False, now)
             for card in (payload.get("mine") or [])) if shown is not None]
    rest = [shown for shown in
            (_render_card(card, csrf, True, now)
             for card in (payload.get("others") or [])) if shown is not None]
    lines = []
    for card in payload.get("done") or []:
        title = esc(str(card.get("title") or card.get("action") or ""))
        pill = esc(_PILL.get(card.get("state"), str(card.get("state") or "")))
        made_at = esc(str(card.get("prepared_at") or ""))
        lines.append(f"<li>{title} \u2014 {pill} ({made_at})</li>")

    body = [f"<header><h1>Waiting for your OK</h1>"
            f"<p>Signed in as {esc(str(who))}.</p>"
            f"<form method=\"post\" action=\"/api/sign-out\">"
            f"<input type=\"hidden\" name=\"csrf\" value=\"{esc(csrf, quote=True)}\">"
            f"<button type=\"submit\">Sign out</button></form></header>",
            "<main id=\"lists\">"]
    if reason:
        body.append(f"<p class=\"notice\">{esc(str(reason))}</p>")
    if results:
        body.append(_result_lines(results))
    if mine or rest:
        body.extend(mine)
        body.extend(rest)
        if any(_pickable(card) for key in ("mine", "others") for card in (payload.get(key) or [])
               if isinstance(card, dict)):
            body.append(f"<form id=\"{BATCH_FORM}\" class=\"answers\" method=\"post\" "
                        f"action=\"/api/waiting/yes\">"
                        f"<input type=\"hidden\" name=\"csrf\" value=\"{esc(csrf, quote=True)}\">"
                        f"<button type=\"submit\" class=\"yes\">Yes, approve selected</button></form>")
    else:
        body.append("<p>Nothing waits for you.</p>")
    body.append(f"<section><h2>Done today</h2><ul>{''.join(lines)}</ul></section>")
    body.append("</main>")

    return f"""<!DOCTYPE html>
<html lang="en"><head><meta charset="utf-8"><title>Waiting for your OK</title>
<style>
body {{ font-family: system-ui, sans-serif; margin: 2em auto; max-width: 46em; padding: 0 1em; color: #1a1a1a; background: #f5f1ea; }}
header p {{ color: #444; }}
.card {{ background: #fff; border: 1px solid #d9a441; border-radius: 14px; box-shadow: 0 0 12px rgba(217, 164, 65, 0.35); padding: 1em 1.4em; margin: 1.2em 0; }}
.confirm {{ color: #8a5a17; text-transform: uppercase; letter-spacing: 0.1em; font-size: 0.8em; margin-bottom: 0; }}
.confirm::before {{ content: "\\26a0\\fe0f  "; }}
h1 {{ margin-top: 0.2em; }}
.card h1 {{ font-size: 1.3em; }}
.pill {{ display: inline-block; background: #fdf3dd; border: 1px solid #d9a441; color: #8a5a17; border-radius: 1em; padding: 0.1em 0.8em; }}
table {{ border-collapse: collapse; width: 100%; margin: 1em 0; background: #fafafa; }}
td, th {{ border: 1px solid #ddd; padding: 0.3em 0.6em; text-align: left; }}
td:first-child {{ color: #666; width: 30%; }}
.warnings li {{ list-style: none; margin-left: -1em; }}
.maker {{ font-style: italic; }}
.answers {{ display: flex; gap: 0.8em; align-items: end; flex-wrap: wrap; }}
.answers button {{ padding: 0.4em 1em; }}
.answers .no {{ background: #fff; border: 1px solid #999; }}
.answers .change {{ background: #fff; border: 1px solid #999; }}
.answers .yes {{ background: #3a5a4e; color: #fff; border: 1px solid #3a5a4e; }}
.answers input[name="note"] {{ width: 12em; padding: 0.4em; margin-right: 0.4em; }}
.foot {{ color: #555; font-size: 0.9em; }}
.open a {{ color: #3a5a4e; }}
</style></head>
<body>{''.join(body)}
<script>
(function () {{
  setInterval(function () {{
    var spans = document.querySelectorAll("span[data-left]");
    for (var i = 0; i < spans.length; i++) {{
      var left = (+spans[i].getAttribute("data-left")) || 0;
      if (left > 0) left -= 1;
      spans[i].setAttribute("data-left", left);
      spans[i].textContent = Math.floor(left / 60) + ":" + String(left % 60).padStart(2, "0");
    }}
  }}, 1000);
  var seen = null;
  setInterval(function () {{
    fetch("/api/waiting", {{headers: {{"Accept": "application/json"}}}})
      .then(function (r) {{ if (!r.ok) return null; return r.json(); }})
      .then(function (data) {{
        if (!data) return;
        var now = JSON.stringify(data);
        if (seen === null) {{ seen = now; return; }}
        // A page with a card selected for the batch Yes stays as it is; the Yes rechecks each card.
        if (now !== seen && !document.querySelector("input[form='{BATCH_FORM}']:checked")) location.reload();
      }})
      .catch(function () {{}});
  }}, 3000);
}})();
</script></body></html>"""
