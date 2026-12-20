# Desktop launcher — run the web UI from one Mac Desktop icon

One double-clickable **Wood Expenses** icon on the Desktop — a credit card on the
navy Wood-family tile — runs the web UI (`rag web`, Django) inside the repo's
Python virtual environment. No Terminal, no `source .venv/bin/activate`.

The repo, the package and the `rag` CLI keep their own name; **Wood Expenses**
is what the Desktop app and its menu are called.

Clicking it shows a small menu with the current status at the top and every
action in one list:

| Status at the top | Choices |
| --- | --- |
| `Running on http://127.0.0.1:8000/  (pid 1234)` | Open in browser · Restart · Stop · Show log |
| `Not running.` | Start · Show log |

- **Start** launches the server and opens the browser.
- **Stop** shuts it down.
- **Restart** stops it, waits a second, starts it again on the same port.
- **Open in browser** just reopens the page.
- **Show log** opens `.run/web.log` in your text editor — the first place to
  look when something fails.
- **Close** (or Esc) does nothing.

Actions that succeed report back with a macOS notification; actions that fail
pop an alert with the error. The app has no Dock icon (`LSUIElement`).

## What was added

| File | Purpose |
| --- | --- |
| `scripts/ragplay-app.sh` | The control script: `start` / `stop` / `restart` / `status` / `menu`. Everything else is a thin wrapper around it. |
| `scripts/install-desktop-icon.sh` | Builds the `Wood Expenses.app` bundle on the Desktop. Re-runnable; `--uninstall` removes it. |
| `scripts/make_card_icons.py` | Draws the credit-card `.icns` icon with Pillow + `iconutil`. |
| `.gitignore` | Added `.run/` (pid, log and generated icons). |

Nothing in `src/` changed — the app itself is untouched.

## Using it from the Terminal

The same control script works without the icon:

```bash
./scripts/ragplay-app.sh start            # background, opens the browser
./scripts/ragplay-app.sh start --port 8001 --no-open
./scripts/ragplay-app.sh status           # exit 0 running, 1 stopped
./scripts/ragplay-app.sh restart
./scripts/ragplay-app.sh stop
./scripts/ragplay-app.sh menu             # the same menu the icon shows
```

## How it works

- The server runs detached (`.venv/bin/rag web`, output to a log), so it keeps
  running after the menu, Finder window or Terminal goes away.
- Runtime state lives in `.run/` (gitignored):
  - `.run/web.pid` — the server's process id
  - `.run/web.port` — the port it was started on, so `restart` reuses it
  - `.run/web.log` — Django's output, shown by **Show log**
  - `.run/icons/` — the generated `.icns` files
- `status`, `stop` and the menu check that the recorded pid is still a `rag web`
  process, so a recycled pid is never killed by mistake.
- `start` refuses to run if another process already holds the port, and waits
  until the port is actually listening (up to ~15s) before reporting success —
  it does not claim success for a server that died on startup.
- `stop` is graceful (`TERM`, then `KILL` after 10s) and safe to run twice. If
  the pid file is missing it also looks for a stray `rag web` on the saved port.
- The menu is AppleScript (`choose from list`) driven from the shell script, so
  there is no compiled app to rebuild — editing `ragplay-app.sh` is enough.
  Setting `RAGPLAY_MENU_CHOICE=Start` skips the dialog; that hook exists so the
  menu can be tested without clicking.

## The icon

`scripts/make_card_icons.py` draws a credit card (the app reads credit-card
statements) at 1024px and converts it to `.icns` with `iconutil`.

The Desktop launcher uses `woodexpenses`: the card sitting on the same navy
rounded tile as **Wood Capital**, with a bold white **WE** monogram under it, so
the two read as one family. Tile colour `#0B1F3A`, inset and corner radius were
measured from `Wood Capital.app/Contents/Resources/applet.icns`; change
`TILE_BG`, `TILE_INSET`, `TILE_RADIUS` or `MONOGRAM` at the top of the script to
follow that app if it ever changes.

Other variants it can draw: `ragplay` (the bare card, no tile) and badged cards
`start` (green play), `stop` (red square), `restart` (amber refresh), kept in
case per-action icons are ever wanted again.

```bash
.venv/bin/python scripts/make_card_icons.py              # every variant to .run/icons/
.venv/bin/python scripts/make_card_icons.py .run/icons woodexpenses
```

macOS Tahoe masks every icon into its rounded-square shape and puts a light
background behind anything transparent — which is why the bare card looked like
a small card floating on a white tile. Drawing our own tile avoids that.

## Installing / reinstalling

```bash
./scripts/install-desktop-icon.sh               # to ~/Desktop
DEST=~/Applications ./scripts/install-desktop-icon.sh
./scripts/install-desktop-icon.sh --uninstall
```

The bundle hardcodes the repo path, so **re-run the installer if the repo
moves**; the launcher shows an alert instead of failing silently in that case.
The installer also clears the quarantine attribute, so Gatekeeper does not block
the first double-click, and deletes what earlier versions of this script
installed (the three Start/Stop/Restart icons, and `RAG Play.app`).

## Notes and limits

- Port 8000 is the default. To use a different one, start from the Terminal with
  `--port`; `restart` and the menu then keep using that port.
- The icon does not start PostgreSQL or Ollama — those are the app's existing
  dependencies and have to be up as usual.
- The first successful action may ask to allow notifications; that is the
  launcher reporting the result back. Denying it only costs the notification,
  not the action.
- The web UI is bound to `127.0.0.1` and has no login, exactly as before.

## Verified

Checked on 2026-12-20 on this Mac:

- menu → Start → pid recorded, `curl http://127.0.0.1:8000/` returns HTTP 200
- menu → Restart → new pid, HTTP 200 again
- menu → Stop → process gone, port released; second stop says "not running"
- menu → Close → nothing changes, exit 0
- the installed `Wood Expenses.app` launcher drives Start and Stop correctly
- `start` from a shell that exits immediately → server still serving 3s later
- port already taken by another process → refuses, suggests `--port 8001`
- every AppleScript snippet compiles (`osacompile`), in both status states
- installing removed the older icons and left exactly one on the Desktop
- after the rename, the installed `Wood Expenses.app` still starts (HTTP 200)
  and stops cleanly, and `RAG Play.app` is gone
