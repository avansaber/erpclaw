"""The books sign-in card, applied after the card change's stub."""
import os
import shutil
import subprocess
from pathlib import Path

import pytest

from test_chatside_route_header import PIN, _resolve_source_dir

REPO = Path(__file__).resolve().parents[2]
PATCHES = REPO / "chatside" / "patches"
PATCH = PATCHES / "14-erpclaw-books-sign-in.patch"
STUB = '''// The books sign-in card. The card change writes this file exactly as it is here; the sign-in change replaces its body.
export type BooksFetch = (path: string, init?: RequestInit) => Promise<Response>
export type BooksSignIn = { show(fetchBooks: BooksFetch): Promise<boolean>; signOut(fetchBooks: BooksFetch): Promise<void> }
export const booksSignIn: BooksSignIn = { show: async () => false, signOut: async () => {} }
'''


def test_patch_scope_and_readme():
    text = PATCH.read_text()
    names = [line.split()[2][2:] for line in text.splitlines() if line.startswith('diff --git ')]
    assert names == ["packages/app/src/session/requests/books-sign-in.test.ts",
                     "packages/app/src/session/requests/books-sign-in.ts"]
    assert PATCH.name in (PATCHES / "README.md").read_text()


def test_bun_sign_in(tmp_path):
    src = _resolve_source_dir()
    bun = shutil.which("bun") or str(Path.home() / ".bun/bin/bun")
    if not Path(bun).is_file():
        pytest.skip("bun is not installed")
    dst = tmp_path / "src"
    subprocess.run(["git", "clone", "--quiet", "--no-checkout", str(src), str(dst)], check=True)
    subprocess.run(["git", "-C", str(dst), "checkout", "--quiet", "--detach", PIN], check=True)
    for patch in sorted(PATCHES.glob("*.patch")):
        if patch == PATCH:
            stub = dst / "packages/app/src/session/requests/books-sign-in.ts"
            if not stub.exists():
                stub.parent.mkdir(parents=True, exist_ok=True)
                stub.write_text(STUB)
        subprocess.run(["git", "-C", str(dst), "apply", str(patch)], check=True)
    env = os.environ.copy()
    env["PATH"] = str(Path(bun).parent) + os.pathsep + env.get("PATH", "")
    subprocess.run([bun, "install", "--frozen-lockfile"], cwd=dst, env=env, check=True,
                   stdout=subprocess.DEVNULL)
    subprocess.run([bun, "test", "src/session/requests/books-sign-in.test.ts"],
                   cwd=dst / "packages/app", env=env, check=True)
