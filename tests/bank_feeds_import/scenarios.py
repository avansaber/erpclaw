"""No-money scenarios for the two feed cards: binding a provider account and importing its lines. The lines are
staged by the fetch, answering with a reply written here."""
from __future__ import annotations

from datetime import datetime, timezone

from erpclaw_core import approvals, door
from erpclaw_core.plugins import REGISTRY
from tests.support.outside_replay import write_reply

LABEL = "main-feed"
_BIND = {"connection": LABEL, "provider_account": "Checking", "bank_account": "1100"}


def _staged(request, engine):
    folder = request.getfixturevalue("tmp_path") / "feed_replies"
    folder.mkdir()
    request.getfixturevalue("monkeypatch").setenv("ERPCLAW_OUTSIDE_REPLAY_DIR", str(folder))
    posted = int(datetime(2026, 10, 5, tzinfo=timezone.utc).timestamp())
    write_reply(folder, "bridge.simplefin.org", "GET", "accounts", {"errlist": [], "accounts": [{
        "id": "sf1", "name": "Checking", "currency": "USD", "balance": "10.00", "balance-date": posted,
        "transactions": [{"id": "TXN-1", "posted": posted, "amount": "10.00",
                          "description": "Scenario deposit"}]}]}, tag=LABEL, n=1)
    answer = door.act(engine, "fetch_bank_lines", {"connection": LABEL}, door.person(engine))
    assert answer["kind"] == "read" and answer["data"]["staged"] == 1, answer


def bind_feed_account(request, engine):
    _staged(request, engine)
    return dict(_BIND), "Bind Checking to 1100."


def import_feed_lines(request, engine):
    _staged(request, engine)
    card = approvals.propose(engine, REGISTRY.contracts["bind_feed_account"], dict(_BIND))
    assert approvals.approve(engine, card.approval_id, card.digest).status == "committed"
    return {"bank_account": "1100"}, "Import the feed lines into 1100."


NO_MONEY_SCENARIOS = {
    "bind_feed_account": bind_feed_account,
    "import_feed_lines": import_feed_lines,
}

NO_MONEY_UPDATES = {
    "import_feed_lines": {"feed_staged_line": ("state", "statement_name")},
}
