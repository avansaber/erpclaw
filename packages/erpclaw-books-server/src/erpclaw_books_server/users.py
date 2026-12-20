"""The owner's command: make secrets for one person.

Run as ``uv run python -m erpclaw_books_server.users --name Ana``. It makes
the API token for the tool connection and a one-time sign-in code for the
page. It needs the owner login (``ERPCLAW_OWNER_DATABASE_URL``): the runtime
login can change neither secret. The books server never runs this.
"""
from __future__ import annotations

import argparse
import os
import re
import sys

MISSING_OWNER_URL = "ERPCLAW_OWNER_DATABASE_URL is not set. This command needs the owner login."
CANNOT_OPEN = "The books cannot be opened."


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="python -m erpclaw_books_server.users",
        description="Make an API token and a one-time sign-in code for one person.",
    )
    parser.add_argument("--name", required=True, help="The exact person name, 1 to 100 characters.")
    only = parser.add_mutually_exclusive_group()
    only.add_argument("--code-only", action="store_true", help="Print only the sign-in code.")
    only.add_argument("--token-only", action="store_true", help="Print only the API token.")
    return parser


def _sanitize(text: str) -> str:
    """A message fit to show: never an address with a password."""
    text = re.sub(r"([a-zA-Z][a-zA-Z0-9+.\-]*://[^\s:/?#@'\"]*:)[^\s@'\"]+@", r"\1***@", text)
    return re.sub(r"(password=)[^\s&'\"]+", r"\1***", text, flags=re.IGNORECASE)


def _run(*, name: str, code_only: bool, token_only: bool, owner_url: str) -> int:
    from erpclaw_core import administration, db, dialect, door, plugins
    from erpclaw_core.common import Refusal

    plugins.load_plugins()
    engine = db.make_engine(owner_url)
    try:
        if dialect.second_person(engine, name):
            # The one-person rule on SQLite. No secret is printed.
            print(dialect.SINGLE_PERSON_MESSAGE, file=sys.stderr)
            return 1
        try:
            door.person(engine, name)
        except Refusal as exc:
            if exc.code == "no_principal":
                print(f"There is no person called {name}.", file=sys.stderr)
                return 1
            if exc.code == "forbidden":
                print(f"The person {name} is disabled.", file=sys.stderr)
                return 1
            raise
        with engine.begin() as conn:
            token = None if code_only else administration.issue_token(conn, name)
            code = None if token_only else administration.mint_sign_in_code(conn, name, actor="owner")
        if token is not None:
            print(f"token: {token}")
        if code is not None:
            print(f"code: {code}")
        return 0
    finally:
        engine.dispose()


def main(argv: list[str] | None = None) -> int:
    """Make the secrets and print them; return the exit code."""
    args = build_parser().parse_args(argv)
    owner_url = os.environ.get("ERPCLAW_OWNER_DATABASE_URL")
    if not owner_url:
        # On SQLite the one file URL stands for every variable.
        from erpclaw_core import dialect

        runtime_url = os.environ.get("ERPCLAW_DATABASE_URL") or ""
        if dialect.is_sqlite_url(runtime_url):
            owner_url = runtime_url
    if not owner_url:
        print(MISSING_OWNER_URL, file=sys.stderr)
        return 2
    try:
        return _run(name=args.name, code_only=args.code_only,
                    token_only=args.token_only, owner_url=owner_url)
    except Exception as exc:  # noqa: BLE001 - the owner sees one line, never an address
        print(_sanitize(str(exc)) or CANNOT_OPEN, file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
