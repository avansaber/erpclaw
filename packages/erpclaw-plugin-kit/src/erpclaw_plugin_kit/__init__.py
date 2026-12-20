"""One command that runs the contract checks against one plugin.

Each check is one module `check_<word>` of this package with `NUMBER`, `TITLE` and
`run(target, engine)`, named in `CHECKS`. The checks run in number order.
"""
from __future__ import annotations

from types import ModuleType
from typing import Callable

from . import (check_alone, check_books_rules, check_imports, check_manifest, check_migrations, check_no_money,
                 check_refused_twice, check_scenarios, check_switch)

Check = tuple[int, str, Callable]

CHECKS: tuple[ModuleType, ...] = (check_manifest, check_alone, check_scenarios, check_migrations,
                                  check_books_rules, check_no_money, check_refused_twice, check_switch, check_imports)


def checks(modules=CHECKS) -> list[Check]:
    """The check modules as (number, title, run), sorted by number.

    Two modules with one number refuse.
    """
    seen: dict[int, str] = {}
    for module in modules:
        if module.NUMBER in seen:
            raise RuntimeError(f"checks {seen[module.NUMBER]} and {module.__name__} share number {module.NUMBER}")
        seen[module.NUMBER] = module.__name__
    return sorted(((m.NUMBER, m.TITLE, m.run) for m in modules), key=lambda c: c[0])
