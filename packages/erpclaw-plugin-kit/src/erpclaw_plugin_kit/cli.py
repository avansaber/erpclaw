"""The plugin kit command: load one plugin alone, make fresh books, run the checks."""
from __future__ import annotations

import argparse
import os
import sys
import tempfile

PROG = "erpclaw-plugin-kit"


class _Parser(argparse.ArgumentParser):
    def error(self, message):
        self.exit(2, f"{self.prog}: {message}\n")


def _parse(argv: list[str]) -> argparse.Namespace:
    parser = _Parser(prog=PROG, description="Run the contract checks against one app.")
    target = parser.add_mutually_exclusive_group(required=True)
    target.add_argument("--plugin", metavar="NAME", help="an installed app by name")
    target.add_argument("--path", metavar="FOLDER", help="an app folder (with --object)")
    parser.add_argument("--object", metavar="MODULE:ATTR", help="the app object in the folder")
    parser.add_argument("--scenarios", metavar="FILE", help="a scenarios file (KIT_SCENARIOS, KIT_UPGRADES)")
    parser.add_argument("--only", metavar="N,N", help="run only these checks by number")
    parser.add_argument("--database-url", metavar="URL", help="the _test database (else ERPCLAW_PG_TEST_URL)")
    args = parser.parse_args(argv)
    if (args.path is None) != (args.object is None):
        parser.error("--path and --object go together")
    return args


def _refuse(text: str) -> int:
    print(f"{PROG}: {text}", file=sys.stderr)
    return 2


def main(argv: list[str] | None = None) -> int:
    args = _parse(sys.argv[1:] if argv is None else argv)
    from . import checks as ordered

    try:
        checks = ordered()
    except Exception as e:  # noqa: BLE001 (a broken kit refuses with one line, like any setup failure)
        return _refuse(str(e) or type(e).__name__)
    os.environ["ERPCLAW_TODAY"] = "2026-10-26"
    os.environ["ERPCLAW_ALLOW_OWNER_RUNTIME"] = "1"
    with tempfile.TemporaryDirectory(prefix="erpclaw-kit-") as home:
        os.environ["ERPCLAW_HOME"] = home
        return _run(args, checks)


def _run(args: argparse.Namespace, checks: list) -> int:
    from dataclasses import replace

    from .books import database_url, fresh_books
    from .check_imports import NUMBER as IMPORT_CHECK
    from .target import load_alone, load_scenarios_file

    if args.only is not None:
        try:
            only = {int(p) for p in args.only.split(",") if p.strip()}
        except ValueError:
            return _refuse(f"--only takes check numbers: {args.only!r}")
        if not only:
            return _refuse(f"--only names no check: {args.only!r}")
        unknown = sorted(only - {n for n, _, _ in checks})
        if unknown:
            return _refuse(f"--only names an unknown check: {unknown[0]}")
    else:
        only = None
    try:
        url = database_url(args.database_url)
    except ValueError as e:
        return _refuse(str(e))
    try:
        target = load_alone(name=args.plugin, path=args.path, obj=args.object)
    except ValueError as e:
        return _refuse(str(e))
    if target.load_error:
        return _refuse(target.load_error)
    try:
        if args.scenarios:
            scenarios, upgrades = load_scenarios_file(args.scenarios)
            target = replace(target, scenarios=scenarios, upgrades=upgrades, scenarios_error=None)
        engine = fresh_books(url)
    except Exception as e:  # noqa: BLE001 (setup failures refuse with one line, never a traceback)
        return _refuse(str(e) or type(e).__name__)
    try:
        failed = False
        for number, title, run in checks:
            if only is not None and number not in only:
                print(f"check {number}, {title}: not run: not selected by --only")
                continue
            try:
                problems = run(target, engine)
            except Exception as e:  # noqa: BLE001 (a failed check never stops the next)
                problems = [f"check raised {type(e).__name__}: {e}"]
            if problems:
                failed = True
                for problem in problems if number == IMPORT_CHECK else problems[:1]:
                    print(f"check {number}, {title}: failed: {problem}")
            else:
                print(f"check {number}, {title}: passed")
    finally:
        engine.dispose()
    return 1 if failed else 0
