import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

REPO = Path(__file__).resolve().parents[2]

GENERAL_QUESTION_LINE = (
    "When a question is so general that no single read answers it, "
    "ask in one sentence what the person wants to know. "
    "Do not call a read tool for figures that the person did not ask for."
)

NEXT_ACTION_LINE = "When it names a next action, call that action next with what the person said."

QUESTION_BULLET = "- For a question about the books,"
REFUSAL_BULLET = "- When a tool refuses,"


def _system_text():
    return (REPO / "chatside" / "system.md").read_text(encoding="utf-8")


def _bullet(text, start):
    for line in text.splitlines():
        if line.startswith(start):
            return line
    raise AssertionError(f"missing bullet: {start}")


def test_general_question_line_in_question_bullet_once():
    text = _system_text()
    assert text.count(GENERAL_QUESTION_LINE) == 1
    bullet = _bullet(text, QUESTION_BULLET)
    assert GENERAL_QUESTION_LINE in bullet
    assert bullet.endswith(GENERAL_QUESTION_LINE)


def test_next_action_line_in_refusal_bullet_once():
    text = _system_text()
    assert text.count(NEXT_ACTION_LINE) == 1
    bullet = _bullet(text, REFUSAL_BULLET)
    assert NEXT_ACTION_LINE in bullet
    anchor = "When it offers choices, ask the person to choose."
    assert bullet.index(NEXT_ACTION_LINE) > bullet.index(anchor)
