"""The cost of a Claude model of the provider anthropic in the chat counts the cache at the 1-hour price.

Our settings ask the provider anthropic, and no other, for the 1-hour prompt cache (``chatside/settings.py`` and
``chatside/customer-opencode.json``; see ``test_cache_ttl.py``). The model table of the build lists two prices for a
cache write, the 5-minute one first, and the chat program took the first one listed, so the cost that the full-screen
chat and the statistics show for those models was too low. Patch 47 takes the 1-hour price for a model of the
provider anthropic when the table lists one. Every other provider (a Claude model through OpenRouter among them, which
uses the default cache) keeps the first price listed, as before.

The bun cases run in the patched source: the program's own test of the price table, unchanged, whose provider keeps
the first price, and our own cases, which read the build's model table as plain JSON and hold the cost of each model
to the price listed there. They need the pinned source (``OPENCODE_SRC_DIR`` or ``~/v3/opencode-src``) and Bun;
without them they skip.
"""
from __future__ import annotations

import json
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO))
sys.path.insert(0, str(REPO / "tests" / "chatside"))

from _opencode_tree import PIN, bun_environment, make_tree, passed_test_names, remove_tree  # noqa: E402
from chatside import settings as S  # noqa: E402

PATCHES = REPO / "chatside" / "patches"
PATCH = PATCHES / "47-erpclaw-cache-price.patch"
README = PATCHES / "README.md"
PRICES = "packages/core/src/models-dev.ts"
PRICE_TEST = "packages/core/test/models.test.ts"
TABLE_CASES = Path(__file__).resolve().parent / "cache_price.test.ts"
TABLE_TARGET = "packages/core/test/erpclaw-cache-price.test.ts"
TABLE_CASE = "each Claude model of our settings costs a cache write at the 1-hour price of the table"
PROVIDER_CASE = ("a Claude model through OpenRouter keeps the first price of the table, and a model of the provider "
                 "anthropic takes the 1-hour price")
CASE = "maps per-token text prices, context tiers, and mode multipliers onto cost"


def _added(name: str) -> str:
    out: list[str] = []
    inside = False
    for line in PATCH.read_text(encoding="utf-8").splitlines():
        if line.startswith("diff --git "):
            inside = line.endswith(f" b/{name}")
        elif inside and line.startswith("+") and not line.startswith("+++"):
            out.append(line[1:])
    return "\n".join(out)


def test_the_patch_takes_the_one_hour_price_for_the_provider_anthropic_and_the_readme_names_it():
    files = [line.split(" b/", 1)[1] for line in PATCH.read_text(encoding="utf-8").splitlines()
             if line.startswith("diff --git ")]
    # The program's own test of the price table stays as it is: its provider keeps the first price.
    assert files == [PRICES], files
    added = _added(PRICES)
    assert 'const oneHourCache = (providerID: string) => providerID === "anthropic"' in added
    assert 'typeof write === "object" ? ((oneHour ? write["1h"] : undefined) ?? Object.values(write)[0]) : write' in added
    line = next(one for one in README.read_text(encoding="utf-8").splitlines()
                if one.startswith(f"- {PATCH.name}:"))
    for words in ("a model of the provider anthropic", "the 1-hour price", "the first price listed", "OpenRouter",
                  "full-screen chat"):
        assert words in line, words


def test_our_settings_ask_for_the_one_hour_cache():
    """The patch is right only while the settings ask for the 1-hour cache on every Claude route."""
    rendered = S.render(model="anthropic/claude-haiku-4-5", books_url="http://127.0.0.1:1/mcp")
    assert rendered["providers"]["anthropic"]["settings"]["cache"] == {"ttl": "1h"}
    customer = json.loads((REPO / "chatside" / "customer-opencode.json").read_text(encoding="utf-8"))
    assert customer["providers"]["anthropic"]["settings"]["cache"] == {"ttl": "1h"}


def _bun() -> str:
    found = Path.home() / ".bun" / "bin" / "bun"
    if found.is_file():
        return str(found)
    which = shutil.which("bun")
    if which:
        return which
    pytest.skip("bun is missing")


def _claude_models() -> list[str]:
    """The Claude models that our settings and routes name."""
    customer = json.loads((REPO / "chatside" / "customer-opencode.json").read_text(encoding="utf-8"))
    routes = json.loads((REPO / "chatside" / "routes.json").read_text(encoding="utf-8"))
    named = set(customer["providers"]["anthropic"]["models"])
    named |= {entry["model"].split("/", 1)[1] for entry in routes["routes"]
              if entry.get("model", "").startswith("anthropic/")}
    return sorted(named)


@pytest.fixture(scope="module")
def patched(tmp_path_factory):
    """One source tree with all chat patches and its packages, shared by the bun cases of this file."""
    bun = _bun()
    tree = make_tree(tmp_path_factory.mktemp("prices") / "src", PIN,
                     sorted(PATCHES.glob("*.patch"), key=lambda p: p.name))
    try:
        shutil.copyfile(TABLE_CASES, tree / TABLE_TARGET)
        env = bun_environment({"PATH": str(Path(bun).parent) + ":/usr/bin:/bin",
                               "ERPCLAW_CLAUDE_MODELS": ",".join(_claude_models())})
        done = subprocess.run([bun, "install", "--frozen-lockfile"], cwd=tree, env=env,
                              capture_output=True, text=True, timeout=600)
        if done.returncode != 0:
            pytest.skip(f"the source's packages could not be installed: {done.stderr[-500:]}")
        yield bun, tree, env
    finally:
        remove_tree(tree)


def _run_case(patched, tmp_path, test_file: str, case: str) -> None:
    bun, tree, env = patched
    report = tmp_path / "cases.xml"
    done = subprocess.run([bun, "test", test_file, "-t", case, "--reporter=junit", f"--reporter-outfile={report}"],
                          cwd=tree / "packages" / "core", env=env, capture_output=True, text=True, timeout=600)
    out = (done.stdout or "") + "\n" + (done.stderr or "")
    assert done.returncode == 0, out[-3000:]
    assert passed_test_names(report) == [case], out[-3000:]


def test_bun_a_provider_other_than_anthropic_keeps_the_first_price(patched, tmp_path):
    """The program's own test of the price table, unchanged, in the source with all patches: a model of its own
    provider that lists a 5-minute and a 1-hour cache write price gets the first one listed, also in a context tier and
    in a faster mode."""
    _run_case(patched, tmp_path, str(Path(PRICE_TEST).relative_to("packages/core")), CASE)


def test_bun_the_cost_of_our_claude_models_is_the_one_hour_price_of_the_table(patched, tmp_path):
    """Each Claude model of our settings, read from the build's own model table by the chat program: its cache write
    costs the 1-hour price that the table lists for it (the table lists a 5-minute price beside it, and they differ)."""
    assert _claude_models(), "our settings name no Claude model"
    _run_case(patched, tmp_path, str(Path(TABLE_TARGET).relative_to("packages/core")), TABLE_CASE)


def test_bun_only_the_provider_anthropic_takes_the_one_hour_price(patched, tmp_path):
    """Every model of the build's table that lists two different cache write prices: a model of the provider anthropic
    costs the 1-hour one, and a model of any other provider, a Claude model through OpenRouter among them, the first one
    listed, as before."""
    _run_case(patched, tmp_path, str(Path(TABLE_TARGET).relative_to("packages/core")), PROVIDER_CASE)
