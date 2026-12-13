---
name: control-glass
version: 0.1.0
description: >-
  Live-debug control surface ("control glass") for browser-automation flows that
  spawn Chrome with a manual --remote-debugging-port per profile (DrissionPage,
  custom CDP launchers, bvmigrate-style daemons). Use this skill whenever the user
  wants to inspect, debug, or gather context from a browser that an automation
  process is ALREADY driving — e.g. "the daemon is paused, look at what the browser
  is doing", "map my profiles to their CDP ports", "pause the flow and check the
  page", "why is label X stuck", "screenshot/eval/read the DOM of the running
  chrome", or any time you need to freeze the Python flow and poke its live Chrome
  to figure out a bug or build a fix. Also trigger on mentions of CDP ports,
  profile/label → port mapping, suspend/resume an automation process, or attaching
  to a chrome launched with --remote-debugging-port.
allowed-tools:
  - Bash
---

# Control Glass — live CDP debug surface for browser-automation flows

## The idea

Borrowed from the "control-glass" concept: give the agent a window into the
application while it runs, so debugging and fixing happen against reality instead
of guesses. Here the "application" is a browser-automation flow — a Python process
(DrissionPage, a custom CDP launcher, a claim/scrape daemon) that spawns one Chrome
per **profile/label**, each with its own manually-assigned `--remote-debugging-port`,
proxy and account.

The glass does three things:
1. **`map`** — discover the running Chromes and recover the binding `label → port`
   (+ proxy, UA, owning PID), the same binding the flow itself uses.
2. **`pause` / `resume`** — freeze the Python flow so it stops acting while you
   inspect, then let it continue. Replaces the fragile "press Pause key on the
   console" trick with something the agent can drive.
3. **`cdp`** — talk to a live Chrome over the DevTools Protocol: list targets,
   eval JS, dump DOM, screenshot, tail console/network, and (gated) navigate/click.

**Core invariant — never suspend Chrome, only the Python flow.** Chrome is a
separate process; freezing the Python flow leaves Chrome alive and its CDP endpoint
reachable, which is exactly what makes the glass possible. `pause` refuses to act on
a browser process by design.

## Conventions it relies on

- **label = `basename(--user-data-dir)`** — the profile directory name, i.e. the
  parent of Chrome's `Default/` dir. That label is the key the flow uses to allocate
  proxy / account / port to a given automated "thing".
- **CDP port = `--remote-debugging-port=<n>`** on the main (non-`--type=`) Chrome
  process. Renderer/gpu/utility children are ignored.

## Setup (isolated env)

This skill ships its own fully-isolated `pixi.toml` (python + psutil +
websocket-client + requests). It never borrows the flow's env or a global one.

```bash
cd <this-skill-dir>
pixi install            # first time only
pixi run glass <args>   # run the CLI
```

All commands below are `pixi run glass ...`. Output is JSON on stdout (UTF-8), so
pipe it or read it directly.

## Workspace — where files go (don't litter)

Everything this skill writes, and every throwaway script/profile/dump you create
while debugging, lives under **`~/.glass-controls/`** — never in the project repo
or cwd.

- **Per-session artifacts** (screenshots, DOM dumps, reproduction scripts, scratch
  Chrome `--user-data-dir`s, forwarder logs) go in
  **`~/.glass-controls/<session_uuid>/`**. Set it once as `GLASS_WORK` and reuse it:

  ```bash
  SID=<current-claude-session-uuid>            # the uuid of THIS session
  export GLASS_WORK=~/.glass-controls/$SID && mkdir -p "$GLASS_WORK"
  ```

  Shell env does NOT persist between Bash calls, so prefix the commands that write
  files with it (e.g. `GLASS_WORK=~/.glass-controls/$SID pixi run glass cdp X
  screenshot`), or pass `--out "$GLASS_WORK/..."` explicitly. `glass screenshot`
  with no `--out` lands in `$GLASS_WORK` (or `~/.glass-controls/adhoc` if unset) —
  it never writes to cwd.

- **Glass state** (`paused.json`) is fixed at `~/.glass-controls/state/` regardless
  of `GLASS_WORK`, so pause/resume/status always agree.

- **Teardown**: when done, `rm -rf ~/.glass-controls/<session_uuid>` and `glass
  resume` anything still paused. Kill any `fwd.py` you backgrounded.

## Workflow

The normal debugging loop:

```
glass map --check            # 1. see labels, ports, which flow (ppid) owns them
glass pause --label <label>  # 2. freeze the owning Python flow (chrome stays live)
glass cdp <label> info       # 3. inspect the live browser as much as you need
glass cdp <label> screenshot --out shot.png
glass cdp <label> eval "document.querySelector('.err')?.innerText"
glass resume --label <label> # 4. let the flow continue
```

Use what you learn (DOM state, console errors, failing selectors, network calls) as
context to patch or extend the flow.

## Commands

### `glass map [--check] [--label L] [--ppid P]`
Lists main CDP Chromes as JSON: `label, port, pid, ppid, proxy, ua, user_data_dir`,
plus a `flows` grouping of `ppid → [labels]` so you can see which Python process owns
which browsers. `--check` probes `http://127.0.0.1:<port>/json/version` for liveness.
Proxy credentials (if any `user:pass@`) are masked.

### `glass pause` / `glass resume` — one of `--pid P | --label L | --flow SUBSTR`
Suspend/resume the **Python flow** via OS thread-suspend (psutil). `--label` resolves
to the owning Chrome's parent PID; `--flow` matches a substring of a python process's
command line (e.g. `--flow daemon_i9`). State is tracked in `~/.glass-controls/state/paused.json`
(`glass status` shows it). Suspending a browser process is refused.

### `glass status`
Shows what the glass has paused, with liveness.

### `glass cdp <label|port> <action> [...]`
`<label|port>` is a label from `map` or a raw port number. Read actions:

| action | what it does |
|---|---|
| `targets` | list CDP targets (pages, workers, ui) |
| `info` | live `url` / `title` / `readyState` of the first page |
| `eval <js>` | `Runtime.evaluate` with `returnByValue`, returns JSON |
| `dom [--selector CSS]` | `outerHTML` of the document or one element |
| `screenshot [--out PATH] [--full]` | PNG via `Page.captureScreenshot` |
| `console [--n N] [--duration S]` | tail console / log / exceptions |
| `network [--n N] [--duration S]` | tail requests/responses |

Interactive actions mutate the page and are gated behind `--allow-write`:

| action | what it does |
|---|---|
| `navigate <url> --allow-write` | `Page.navigate` |
| `click <css> --allow-write` | query + `.click()` the element |

`--target-id <id>` targets a specific CDP target instead of the first page.

Notes:
- `console` / `network` only capture events emitted **after** the command enables the
  domain — they show what happens going forward, not past history.
- The CDP client omits the `Origin` header (`suppress_origin`), because Chrome rejects
  CDP websockets carrying an Origin unless launched with `--remote-allow-origins`. The
  flows this skill targets are launched without that flag, so this is required.
- It connects straight to the page target's websocket (raw CDP), deliberately NOT
  spinning up a second DrissionPage client on the flow's port, to avoid two clients
  fighting over one session.

## Spawning your own Chrome — the proxy forwarder (`fwd.py`)

Often you can't just *attach* — you need to **reproduce** the flow in a fresh Chrome
to diff requests/responses against the client. That Chrome must use the same
upstream proxy as the profile, but the flows this skill targets use **authed
SOCKS5** proxies, and Chrome accepts no proxy credentials on the command line.

`scripts/fwd.py` bridges it: a tiny pure-stdlib forwarder that terminates HTTP
`CONNECT` locally and tunnels upstream over SOCKS5-with-auth. Point Chrome at the
local port.

```bash
# 1. start the forwarder (backgrounded) — local 18100 -> authed socks5 upstream
GLASS_WORK=~/.glass-controls/$SID pixi run fwd 18100 \
  'socks5://user:pass@host:port' &            # or: nohup ... > "$GLASS_WORK/fwd.log" 2>&1 &

# 2. verify it reaches the exit (should differ from your direct IP)
curl -s -x http://127.0.0.1:18100 https://api.ipify.org

# 3. launch a throwaway Chrome through it, with CDP + an isolated profile
chrome --proxy-server=http://127.0.0.1:18100 \
       --remote-debugging-port=9333 \
       --user-data-dir="$GLASS_WORK/repro_profile"

# 4. now drive it with the glass (label = profile dir name = repro_profile)
pixi run glass map --check
pixi run glass cdp 9333 info
```

Notes:
- **CONNECT-only, single upstream per port.** That's the whole job — one profile's
  proxy. Need another proxy? Run a second `fwd` on another port. (The full
  multi-port control-API version lives in bvmigrate's `LocalProxyForwarder`; this is
  the ported-down debug tool.)
- Credentials are passed on the command line — fine for local debug, but it means
  the upstream (with `user:pass`) shows in process listings. Don't paste it into
  anything tracked.
- Kill it at teardown (it's a plain backgrounded process; `kill %1` or by PID).

## Safety — read before using on a live flow

- **Never suspend Chrome.** Only the Python flow. (Enforced, but know why.)
- **Timers keep moving while suspended.** Thread-suspend freezes the flow but
  wall-clock time keeps passing, so internal deadlines/timeouts can fire the moment
  you `resume`. This is a **debug/dev** tool. On a flow with a hard time budget (e.g.
  a claim window with per-task timeouts), pausing can cause a task to time out and
  requeue on resume. Don't pause a live production window unless you accept that.
- **Interactive actions touch a real, often logged-in session.** `navigate`/`click`
  require `--allow-write`. Screenshots/DOM of a logged-in session are sensitive —
  write them somewhere transient, not into a tracked repo.

## Extending to other flows

`map` is pure process-scan, so this works for any flow that launches Chrome/Chromium
with `--remote-debugging-port` and `--user-data-dir`, regardless of language or
framework. No per-flow configuration is needed. If a flow uses a different label
convention, adjust the `label` derivation in `scripts/procctl.py` (`scan_chrome_cdp`).
