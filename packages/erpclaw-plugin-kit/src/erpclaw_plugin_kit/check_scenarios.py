"""Check 4: each write action has one scenario."""
from __future__ import annotations

NUMBER = 4
TITLE = "Each write action has one scenario"


def run(target, engine) -> list[str]:
    """Each write contract of the target has one scenario; no scenario names an action
    that is not one of its contracts."""
    if target.load_error:
        return [target.load_error]
    if target.scenarios_error:
        return [target.scenarios_error]
    contracts = {c.name for c in target.plugin.contracts}
    writes = sorted(c.name for c in target.plugin.contracts if c.effect != "read")
    names = set(target.scenarios)
    problems = [f"write action {w} has no scenario" for w in writes if w not in names]
    problems += [f"scenario {s} names no contract of {target.plugin.name}"
                 for s in sorted(names - contracts)]
    return problems
