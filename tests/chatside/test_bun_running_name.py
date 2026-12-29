"""A bun run ended at its outer limit says where it was, from bun's own lines only."""
from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from _opencode_tree import bun_running_test  # noqa: E402


def test_after_finished_tests_the_one_after_the_last_is_running():
    output = "g.test.ts:\n(pass) grp > one [1.00ms]\n(fail) grp > two [2.00ms]\n(skip) three\n"
    assert bun_running_test(output, ["./g.test.ts"]) == "the test after three (g.test.ts)"
    output = "g.test.ts:\n(pass) grp > inner > one [1.00ms]\n(pass) a: shape [3ms]\n"
    assert bun_running_test(output, ["./g.test.ts", "-t", "shape"]) == "the test after a: shape (g.test.ts)"


def test_with_none_finished_the_first_test_of_the_file_is_running():
    assert bun_running_test("g.test.ts:\n", ["./test/g.test.ts"]) == "the first test of g.test.ts"
    assert bun_running_test("", ["--conditions=browser", "./a.test.ts", "./b.test.tsx"]) == \
        "the first test of a.test.ts, b.test.tsx"


def test_no_name_is_given_that_bun_did_not_print_as_finished(tmp_path):
    # A suite file where a reader of the source would name a test: plain titles, a hang after the finished one, and a
    # test inside a block comment before them. The source is not read, so only what bun printed is named.
    (tmp_path / "t.test.ts").write_text(
        'import { test } from "bun:test"\n/*\ntest("old", () => {})\n*/\n'
        'test("first", () => {})\ntest("hangs", () => {})\n', encoding="utf-8")
    answer = bun_running_test("(pass) first [1ms]\n", ["./t.test.ts"], tmp_path)
    assert answer == "the test after first (t.test.ts)"
    assert "hangs" not in answer and "old" not in answer
    none = bun_running_test("", ["./t.test.ts"], tmp_path)
    assert none == "the first test of t.test.ts"
    assert "hangs" not in none and "old" not in none and "first" not in none.replace("the first test", "")
