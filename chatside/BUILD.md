# Chat program build

## Commands

```
chatside/build.sh linux-x64
chatside/build.sh darwin-arm64
chatside/build.sh windows-x64
chatside/build.sh all
```

Give both folders, for example `--src ~/erpclaw-opencode-src --out ~/erpclaw-chat`.

`all` builds `linux-x64`, then `darwin-arm64`, then `windows-x64`.
It checks out the pin and applies the patches once.

## Cross builds on Linux

A build on Linux for `darwin-arm64` and `windows-x64` needs Bun 1.4.4
(same as Linux), plus network for one `bun install` line that fetches
the per-target packages (`packages/cli/script/build.ts:73-74`).
Nothing else per system: no macOS or Windows machine, no Xcode,
no Visual Studio.

`unzip` is needed only when `BUN_COMPILE_RELEASE` is set (`build.ts:294`).
The build embeds the per-target terminal binary itself (`build.ts:130-147`)
and checks the arch of each output itself (`build.ts:226`).

## Windows output

The Windows output ends in `.exe`. The target word is `windows-x64`,
not `win32-x64` (`build.ts:335-345`).

## Verify

Run the program with `--help`; the first line shows the command name
`erpclaw` and the text `ERPClaw command line interface`.

## Channel

The build names our own channel `erpclaw`: the session database is `opencode-erpclaw.db` and the user agent is `opencode/erpclaw/...`.

## Smoke test

After each target, the build runs `chatside/smoke.py` on the built program: `upgrade` must fail at once and a start must make no network call, or the build fails.

## The web app

The build embeds opencode's own web app (`packages/app`, SolidJS and
Vite) in the program: the build runs without `--skip-web-ui`, so the
CLI build builds the app and embeds it
(`packages/cli/src/services/web-ui.ts:20-46`). The program's name and
its `-p<count>` stay as today.

## serve: one port, on loopback, with a password

`erpclaw serve` answers `/` with the web app and `/api` with the API
on one port (`packages/cli/src/commands/commands.ts:579-592`,
`packages/cli/src/services/web-ui.ts:20-46`).

With no `--hostname` it listens on 127.0.0.1 only
(`packages/cli/src/server-process.ts:72`); keep that. It never
passes another hostname: the chat server is reached through the SSH
tunnel only.

`serve` reads the same settings as the terminal program:
`chatside/customer-opencode.json` and those of `chatside/settings.py`
(the browser plugin off, only our system text, no self-update). A
session served by `serve` offers the model the books tools only, as
the terminal program does.

The chat server asks for no sign-in when no password is set
(`packages/server/src/auth.ts:28-30`; the password comes from
`OPENCODE_PASSWORD`, `packages/cli/src/env.ts:10-12`; the old
`OPENCODE_SERVER_PASSWORD` is also honoured there). A chat
server is never started without a password: the set-up writes it.
The tests run `serve` with a made-up password only.

The smoke test also checks, for the target it can run, that `serve`
answers `/` with the app and `/api` with the API on one port.
