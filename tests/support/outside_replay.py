"""Write recorded outside replies for tests, named by the keyed call's rule.

Each test writes its own small replies in the provider's shape: one folder for each
host under a replay directory, one file for each call in call order. The file name comes
from the keyed call's own rule, so a test never builds one by hand.
"""
from __future__ import annotations

import json
from pathlib import Path

from erpclaw_core.connector_call import reply_file_name


def write_reply(replay_dir, host, method, path, body, *, tag=None, n=1):
    """Write one recorded reply and return its path.

    `replay_dir` holds one folder for each host; `method` is `GET` or `POST`; `path` is
    the call's path (`/v1/payment_links`, or `accounts` for an address-keyed call); `tag`
    is the call's replay tag; `n` numbers the calls with this host, method and path from
    1. A dict or list body is stored as JSON; text or bytes are stored as they are.
    """
    folder = Path(replay_dir) / host
    folder.mkdir(parents=True, exist_ok=True)
    target = folder / reply_file_name(method, path, n, tag=tag)
    if isinstance(body, (dict, list)):
        body = json.dumps(body)
    if isinstance(body, bytes):
        target.write_bytes(body)
    else:
        target.write_text(body, encoding="utf-8")
    return target
