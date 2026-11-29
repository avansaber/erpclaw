"""The kept working set of the loader: for each person, the loaded areas.

For each person in these books the server keeps the set of loaded areas
(``areas.py``). The tool list of that person is the core, the tools of the
loaded areas, the status tool, and the loader when something is left.

- An area comes in by a load of the model, by a posted switch-on of its
  plugin, by a ``next_action`` of the books, by a direct call of one of its
  tools, or, at the first list of a person, by ``ERPCLAW_BOOKS_START_AREAS``.
- An area leaves after ``KEEP_DAYS`` days of use with no call of one of its
  tools. A day of use is a date on which the person made one or more tool
  calls, so days with no use do not count. A leave takes effect only inside
  a list request (``sweep``): the chat program reads a new list then anyway,
  so the list never changes behind its back.
- The kept set never refuses a call. It filters the list only.

The set lives in memory, and in one file when ``ERPCLAW_BOOKS_KEPT_FILE``
names a path. The file holds the books id and, for each person id, the last
dates of use and the date of the last call of each loaded area: no owner
words, no figures, no names, no secret. It is written to a temporary file in
the same folder with mode 0600 and renamed over the old one. At the start
the server reads it; a file of other books, or a file that cannot be read,
is ignored, and the server starts.
"""
from __future__ import annotations

import json
import logging
import os
import tempfile
from collections.abc import Iterable
from datetime import date, datetime, timezone
from pathlib import Path

from erpclaw_core import db

log = logging.getLogger(__name__)

#: An area leaves after this many days of use with no call of its tools.
KEEP_DAYS = 7
#: The dates of use kept for each person: enough to count KEEP_DAYS after
#: the date of any area.
DAYS_KEPT = 8


def today() -> date:
    """The date of a use: the UTC date of now."""
    return datetime.now(timezone.utc).date()


def loader_on(settings) -> bool:
    """Whether the loader is on: its setting says on, and no allow list is
    set (an allow list is already a small list by the operator's choice)."""
    return bool(getattr(settings, "loader", False)) and settings.tools is None


class _Person:
    """One person's dates of use and loaded areas (area -> date of its last call)."""

    __slots__ = ("days", "areas")

    def __init__(self, days: Iterable[date] = (), areas: dict[str, date] | None = None):
        self.days: list[date] = sorted(set(days))[-DAYS_KEPT:]
        self.areas: dict[str, date] = dict(areas or {})


class KeptSet:
    """The loaded areas of each person, by person id."""

    def __init__(self, *, start_areas: Iterable[str] = (), path: Path | str | None = None,
                 books_id: str | None = None):
        self.start_areas = tuple(start_areas)
        self.books_id = books_id
        self.path: Path | None = None
        self._people: dict[str, _Person] = {}
        if path is None:
            return
        if not books_id:
            log.warning("The kept file is not used: the books id cannot be read.")
            return
        self.path = Path(path)
        self._people = read_file(self.path, books_id)

    def _person(self, person_id: object) -> _Person:
        """The person's entry; a person seen for the first time starts with
        the start areas."""
        key = str(person_id)
        found = self._people.get(key)
        if found is None:
            day = today()
            found = _Person(areas={area: day for area in self.start_areas})
            self._people[key] = found
        return found

    def loaded(self, person_id: object) -> set[str]:
        """The areas loaded for the person now."""
        return set(self._person(person_id).areas)

    def load(self, person_id: object, areas: Iterable[str]) -> bool:
        """Put areas into the person's set, dated today. True when the set grew."""
        person = self._person(person_id)
        day = today()
        grew = changed = False
        for area in areas:
            if area not in person.areas:
                person.areas[area] = day
                grew = changed = True
            elif person.areas[area] < day:
                person.areas[area] = day
                changed = True
        if changed:
            self._save()
        return grew

    def used(self, person_id: object, area: str | None = None) -> None:
        """One tool call of the person: today is a day of use, and a loaded
        area of the call is dated today. The file changes at most once for
        each area and day."""
        person = self._person(person_id)
        day = today()
        changed = False
        if day not in person.days:
            person.days = sorted([*person.days, day])[-DAYS_KEPT:]
            changed = True
        if area is not None and area in person.areas and person.areas[area] < day:
            person.areas[area] = day
            changed = True
        if changed:
            self._save()

    def sweep(self, person_id: object) -> list[str]:
        """The keep rule, applied inside a list request and nowhere else: an
        area leaves after KEEP_DAYS days of use with no call of its tools.
        Returns the areas that left."""
        person = self._person(person_id)
        gone = [area for area, last in person.areas.items()
                if sum(1 for day in person.days if day > last) >= KEEP_DAYS]
        for area in gone:
            del person.areas[area]
        if gone:
            self._save()
        return gone

    def _save(self) -> None:
        """Write the file when a path is set. A failed write is logged; the
        call that caused it goes on."""
        if self.path is None:
            return
        data = {"books": self.books_id,
                "people": {key: {"days": [day.isoformat() for day in person.days],
                                 "areas": {area: last.isoformat()
                                           for area, last in sorted(person.areas.items())}}
                           for key, person in sorted(self._people.items())}}
        try:
            write_file(self.path, data)
        except OSError as exc:
            log.warning("The kept file could not be written: %s", exc.__class__.__name__)


def write_file(path: Path, data: dict) -> None:
    """Write the data as JSON to a temporary file (mode 0600) in the same
    folder, then rename it over ``path``."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    handle, temporary = tempfile.mkstemp(prefix=f".{path.name}.", suffix=".tmp", dir=path.parent)
    try:
        with os.fdopen(handle, "w", encoding="utf-8") as out:
            json.dump(data, out, sort_keys=True)
            out.write("\n")
        os.chmod(temporary, 0o600)
        os.replace(temporary, path)
    except BaseException:
        try:
            os.unlink(temporary)
        except OSError:
            pass
        raise


def read_file(path: Path, books_id: str) -> dict[str, _Person]:
    """The people of the file, or none when it is missing, cannot be read,
    is broken, or belongs to other books."""
    try:
        text = Path(path).read_text(encoding="utf-8")
    except FileNotFoundError:
        return {}
    except (OSError, UnicodeError):
        log.warning("The kept file cannot be read; it is ignored.")
        return {}
    try:
        raw = json.loads(text)
        if not isinstance(raw, dict):
            raise ValueError("not an object")
        if raw.get("books") != books_id:
            log.warning("The kept file belongs to other books; it is ignored.")
            return {}
        people = raw.get("people")
        if not isinstance(people, dict):
            raise ValueError("no people")
        out: dict[str, _Person] = {}
        for key, entry in people.items():
            days, areas = entry["days"], entry["areas"]
            if not isinstance(days, list) or not isinstance(areas, dict):
                raise ValueError("a person is broken")
            out[str(key)] = _Person(
                days=[date.fromisoformat(day) for day in days],
                areas={str(area): date.fromisoformat(last) for area, last in areas.items()})
        return out
    except (ValueError, TypeError, KeyError):
        log.warning("The kept file is broken; it is ignored.")
        return {}


def start(engine, settings) -> KeptSet | None:
    """The kept set of a server start, or None when the loader is off. With
    a kept file, the books id of these books is read for it."""
    if not loader_on(settings):
        return None
    books_id = None
    if settings.kept_file is not None:
        try:
            with db.read_only(engine) as conn:
                books_id = db.books_id(conn)
        except Exception:
            books_id = None
    return KeptSet(start_areas=settings.start_areas, path=settings.kept_file, books_id=books_id)
