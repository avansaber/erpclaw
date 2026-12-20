"""Make the owner's own books in this database.

Owner command only, no card. Run `erpclaw-books-create` as the owner to make
empty books in the database: the schema and the first-party plugins, one empty
company waiting for its set-up card, and the runtime role's rights, all in one
transaction. It makes no business choice: the company's name, currency and year
come later, on the set-up card. It runs once; on books that already hold a
company it refuses and changes nothing.
"""
from __future__ import annotations

import re
import sys
from pathlib import Path

OWNER_ONLY = True

USAGE = """usage: erpclaw-books-create [--apps-dir DIR] [--help]

Make your empty books in this database: the schema, the first-party apps,
one empty company waiting for its set-up card, and the runtime role's rights,
all in one transaction. It runs once; on books that already hold a company it
refuses and changes nothing. --apps-dir DIR names the approved apps folder;
new books hold no approvals, so the folder alone loads no outside app."""


def _sanitize(value: object) -> str:
    """A message fit to show: never an address with a password, on one line."""
    msg = value if isinstance(value, str) else str(value)
    msg = re.sub(r"([a-zA-Z][a-zA-Z0-9+.\-]*://[^\s:/?#@'\"]*:)[^\s@'\"]+@", r"\1***@", msg)
    msg = re.sub(r"(password=)[^\s&'\"]+", r"\1***", msg, flags=re.IGNORECASE)
    return " ".join(msg.split())


def _fail(message: str) -> str:
    """One sanitized line ending in the books-unchanged sentence."""
    line = _sanitize(message) or "The books cannot be made."
    if not line.endswith("Nothing was changed."):
        line = f"{line} Nothing was changed."
    return line


def main(argv: list[str] | None = None) -> int:
    """Make the books: no argument makes them, --help prints the usage."""
    args = list(sys.argv[1:] if argv is None else argv)
    if args == ["--help"]:
        print(USAGE)
        return 0
    apps_dir = None
    if len(args) == 2 and args[0] == "--apps-dir" and args[1] and not args[1].startswith("-"):
        apps_dir = args[1]
    elif args:
        print(USAGE, file=sys.stderr)
        return 1
    from . import admission, db as db_mod
    from . import plugins as plugins_mod
    from . import setup as setup_mod

    if apps_dir is not None:
        refusal = admission.outside_apps_refusal()
        if refusal is not None:
            print(_fail(refusal), file=sys.stderr)
            return 1
        admission.set_approved_root(Path(apps_dir))

    try:
        plugins_mod.load_plugins()
    except Exception as exc:  # noqa: BLE001
        print(_fail(str(exc) or "The books cannot be made."), file=sys.stderr)
        return 1
    try:
        owner_address = db_mod.migration_url()
        role = db_mod.runtime_role()
    except Exception as exc:  # noqa: BLE001
        print(_fail(str(exc) or "The books cannot be made."), file=sys.stderr)
        return 1
    try:
        engine = db_mod.make_engine(owner_address, create=True)
    except Exception as exc:  # noqa: BLE001
        print(_fail(str(exc) or "The books cannot be made."), file=sys.stderr)
        try:
            engine.dispose()  # type: ignore[possibly-unbound]
        except Exception:  # noqa: BLE001
            pass
        return 1
    try:
        try:
            company = setup_mod.create_own_books(engine, runtime_role=role)
        except Exception as exc:  # noqa: BLE001
            print(_fail(str(exc) or "The books cannot be made."), file=sys.stderr)
            return 1
    finally:
        try:
            engine.dispose()
        except Exception:  # noqa: BLE001
            pass
    print(f"books made, company {company}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
