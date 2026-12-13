# chatside

The chat side of ERPClaw: opencode at one fixed commit,
turned into our chat program with settings only.

Files: `PIN` pins the opencode commit. `build.sh` builds
one program file from the pin. `system.md` is our system
text, the same for every model. `settings.py` writes the
settings for one run. `mock_model.py` is a stand-in for a
model service for tests without a key. `patches/` holds
the patches applied to the pinned chat source at build
time, each listed in `patches/README.md`, and a patch is
added only when a change needs it.

## Build

Needs Bun 1.4.4. It does not run inside a test.

```
chatside/build.sh linux-x64
chatside/build.sh --check
```

`--src` keeps the opencode copy (for example `~/erpclaw-opencode-src`).
`--out` keeps the program (for example `~/erpclaw-chat`).
The program is `erpclaw-chat-<target>-<pin12>-p<n>`,
with a `.sha256` file beside it.

## Settings

```python
from chatside import settings
cfg = settings.render(books_url="http://127.0.0.1:8001",
                      model="anthropic/claude-sonnet-5-5#high")
env = settings.trial_env("/tmp/trial-1")
```

Write `cfg` as `opencode.json` in the work folder of one
run. Start the chat program with `env`, plus the books
token and the password. The model gets our text and the
tools of the server `books`, and no other tool.
