"""The answer check for the whole test set: each answer (a Result) and each card (a Preview) the engine makes is
checked where it is made, as the door and approval check what they show.

The engine calls `contracts._made_watch` with each Result and Preview as it is made; the test set sets it here and
nothing else does, so with it unset the engine checks nothing more than it always did. No engine function is put in
the place of another. The contract is not known where an answer is made, so the check is the one the door makes
after the names: each amount of a Result in its text, in order (`check_answer_order`), and each amount of a card in
its own string, in order (`check_card_figures`, the amounts part of `check_card_amounts`).

What the door's read and poll, and approval's card, make inside them, they check themselves: there the watch checks
nothing, so a call through them fails once, as it always did. A write's outcome (the answer of its commit, or the
one read back for a retry) approval checks for its names only, so the watch does check it, in the order of its text:
approval leaves a Preview to the check of its own, and nothing else. The engine itself never checks an outcome: at
that moment the entry is posted, and a refusal would be worse than the fault. A Result or Preview a test file builds
on its own (to test a check) is the test's, not the engine's. A miss changes nothing in the call; the test that made it
fails at its report, with the read or the action named and the reason."""
from __future__ import annotations

import inspect
import os
import sys

import pytest

MISSES: list[str] = []
_SKIPPED_CODE: set = set()  # the engine's own checked calls
_SKIPPED_PREVIEW: set = set()  # calls that check the card they make themselves, and leave an outcome to the watch
_BUILDER_SKIP = ("<string>",)  # a dataclass's made __init__


def _is_test_file(filename: str) -> bool:
    base = os.path.basename(filename)
    return base.startswith("test_") or base == "conftest.py"


_CALLBACKS = ("run", "preview", "commit", "find_by_operation_key")


def _contract_at(frame) -> tuple[str, str] | None:
    """The read or action whose run, preview, commit or read back is on the stack, nearest first, and which of them."""
    from erpclaw_core.plugins import REGISTRY

    codes: dict = {}
    for contract in list(REGISTRY.contracts.values()):
        kind = "read" if contract.effect == "read" else "action"
        for callback in _CALLBACKS:
            fn = getattr(contract, callback, None)
            code = getattr(inspect.unwrap(fn), "__code__", None) if fn is not None else None
            if code is not None:
                codes.setdefault(code, (f"{kind} {contract.name}", callback))
    while frame is not None:
        if frame.f_code in codes:
            return codes[frame.f_code]
        frame = frame.f_back
    return None


def _miss(made, builder) -> str | None:
    """Why the answer or card would not pass the door's or approval's check of its amounts, or None."""
    from erpclaw_core.contracts import Preview, check_answer_order, check_card_figures

    try:
        if isinstance(made, Preview):
            check_card_figures(made.card.as_dict())
        else:
            check_answer_order(made)
    except Exception as error:  # noqa: BLE001 - every way the check fails is a miss
        reason = f"{getattr(error, 'code', type(error).__name__)}: {error}"
    else:
        return None
    at = _contract_at(builder)
    where = f"{builder.f_globals.get('__name__', '?')}.{builder.f_code.co_qualname}"
    named = at[0] if at is not None else "no contract on the stack"
    if isinstance(made, Preview):
        shown = f"  card: {made.card!r}"
        what = "card"
    else:
        amounts = [(a.what, a.of, a.value, a.kind) for a in made.amounts]
        shown = f"  text: {made.text[:400]!r}\n  amounts: {amounts}"
        what = "answer"
    return f"{what} of {named}, made in {where}: {reason}\n{shown}"[:1500]


def watch(made) -> None:
    """Called by the engine with each Result and Preview as it is made."""
    from erpclaw_core.contracts import Preview

    frame = sys._getframe(2)  # 0 this, 1 __post_init__, 2 the made __init__
    builder = None
    import dataclasses

    while frame is not None:
        code = frame.f_code
        if code in _SKIPPED_CODE or (code in _SKIPPED_PREVIEW and isinstance(made, Preview)):
            return
        if builder is None and code.co_filename not in _BUILDER_SKIP and code.co_filename != dataclasses.__file__:
            builder = frame
        frame = frame.f_back
    if builder is None or _is_test_file(builder.f_code.co_filename):
        return
    miss = _miss(made, builder)
    if miss:
        MISSES.append(miss)


def install() -> None:
    from erpclaw_core import approvals, contracts, door

    _SKIPPED_CODE.update({door._do_read.__code__, door._do_poll.__code__, approvals._preview.__code__})
    _SKIPPED_PREVIEW.add(approvals.approve.__code__)
    contracts._made_watch = watch


@pytest.hookimpl(tryfirst=True)
def pytest_runtest_setup(item):
    MISSES.clear()  # a miss outside any test belongs to none


@pytest.hookimpl(trylast=True, wrapper=True)
def pytest_runtest_makereport(item, call):
    report = yield
    if MISSES and call.when in ("setup", "call", "teardown"):
        found = "\n".join(dict.fromkeys(MISSES))
        MISSES.clear()
        if not report.failed:
            report.outcome = "failed"
            report.longrepr = f"The answer check found a miss:\n{found}"
        else:
            report.sections.append(("answer check", found))
    return report
