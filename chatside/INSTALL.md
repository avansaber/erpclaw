# Install the ERPClaw chat (test)

You get two files: the program and the settings.

1. Take the program for your system:
   - Linux: `erpclaw-linux-x64-...`
   - macOS: `erpclaw-darwin-arm64-...`
   - Windows: `erpclaw-windows-x64-....exe`
   The `...` is the pin and patch count, for example `-0ac0d7ee7260-p2`.
2. Rename it to `erpclaw` (`erpclaw.exe` on Windows) and put it on your PATH.
3. Copy `customer-opencode.json` to `opencode.json` in your work folder.
4. In that file, replace `https://books.example.com` with our books address.
5. Set your books token (we send it separately, never in a file):
   `export ERPCLAW_BOOKS_TOKEN=<your token>`
6. Run `erpclaw`. Type `/owed` to try it.

The chat shows a link for each card. Open it to approve.
Never put the token in a file, a log or the chat.
ERPClaw never updates itself; updates come only from our own build.
Keep the browser plugin off in your settings: with it off, the chat program cannot click Yes on a card for you.
More settings can switch it back on, so keep them clean too: an opencode.json in a subfolder you run the chat from, an opencode.json inside a .opencode folder, the OPENCODE_CONFIG_CONTENT variable, and a managed setting on the machine. In any of them, a plugins entry such as "opencode.browser", "opencode.*" or "*" switches the browser plugin back on.
The chat program keeps its own settings in its own configuration folder `erpclaw-chat` (for example `~/.config/erpclaw-chat`), never in upstream's `opencode` folder.
