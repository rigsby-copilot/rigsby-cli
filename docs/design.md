# Rigsby laptop client (`client/`, package `rigsby_client`)

`rigsby` is the laptop app. It dials out to the Rigsby server, starts runs, shows their progress (terminal, overlay, portal), answers the server's approval and question requests, watches the browser for sign-in pages, and sends one-off phone commands through the server. It never runs the agent itself.

- **Install:** `python3 install.py client` (puts `rigsby` on the PATH; on macOS with the `voice` extra)
- **Entry point:** `rigsby = rigsby_client.cli:main`
- **Dependencies:** `rigsby-core`, `websockets`; extras `voice` (numpy, sounddevice, pyobjc on macOS) and `whisper` (faster-whisper)
- **Portal:** React source in `client/web/`, built into `rigsby_client/portal/static/` (`npm run build`, or let the installer do it)
- **Tests:** `cd client && uv run pytest`

## Layout

```
client/
├── pyproject.toml
├── rigsby_client/
│   ├── cli.py              # `rigsby`: commands + ConsoleUI
│   ├── daemon.py           # `rigsby start | stop | status`: the background process and its state file
│   ├── server_link.py      # the connection to the server: remote runs, phone commands via the server
│   ├── memory_repo.py      # this laptop's memory: a git repo of memory.md (commits, bundles, merges)
│   ├── memory_sync.py      # answers the server's memory and sync requests
│   ├── portal/             # the portal's local web server (data from the server)
│   ├── voice/              # push-to-talk on macOS (run by `rigsby start`)
│   └── watch/              # watches the browser for helpful moments
├── web/                    # the portal's React source
└── tests/
```

---

## `rigsby_client/cli.py` (`rigsby`)
- `ConsoleUI` implements the orchestrator's `UserInterface` in the terminal: `info`, `decision`, `result`, `confirm` (the user must type `yes`) and `ask`. During `rigsby run` the server calls it through the channel.
- `_link()` opens the server connection (or explains how to connect); `_phone()` is a `Phone` over `RemotePhoneConnection`.

| Command | Function | What it does |
|---|---|---|
| `setup [--email] [--name]` | `cmd_setup` | Once: signs in to the built-in server (`server_url()`) with an emailed code (`server_link.enroll`, `rigsby_core/enroll.py`), connects (mutual proof), saves `server.json`; restarts the background process if it runs. |
| `signout` | `cmd_signout` | Stops the background process and deletes `server.json`. |
| `start [--foreground --no-voice ...]` | `cmd_start` | Spawns `python -m rigsby_client start --foreground` detached (`daemon.spawn`); in the foreground it runs the voice `Listener` (macOS with the voice extras) or `daemon.run_headless` (connection, memory sync, portal), each updating a `daemon.Heartbeat`. |
| `update` | `updater.cmd_update` | For a `uv tool` install: `uv tool upgrade`, then restarts the background process if it was running. On Windows it runs in a new window after this process and the background one end (running programs can't be replaced). Other installs are told how to update. |
| `portal` | `cmd_portal` | Opens the running background process's portal in the default browser. |
| `stop` | `cmd_stop` | SIGTERM to the background process (SIGKILL after 10 s). |
| `status` | `cmd_status` | Background process (running since, connected, portal), account, memory (notes, last change, last sync, conflict); then the server: phone, connectors, current run, device, screen, accessibility and lock state. |
| `install-app [--serial --check --force --replace]` | `phone_app.cmd_install_app` | Installs or updates Rigsby Android over adb from the latest GitHub release of rigsby-android, checked against its SHA-256. Uninstalls only with `--replace` and a typed yes (Android refuses an update signed with another key). |
| `unlock` | `cmd_unlock` | Unlocks with the saved pattern after the user confirms. |
| `screenshot [-o]`, `tree [--json]`, `apps [filter]`, `launch <app>` | | Phone commands through the server. |
| `tap`, `swipe`, `back`, `home`, `type [--submit]` | `cmd_input` | One raw input through the server. |
| `run <objective> [--max-steps --model --dry-run --always-screenshot]` | `cmd_run` | Runs the objective on the server; Ctrl-C sends `run.cancel`. |
| `memory [list add forget edit path log sync resolve]` | `cmd_memory` | This laptop's memory repo, synced after each change. |

- `main()` maps `ServerUnavailable`, `CommandError`, `OperatorError` and `KeyboardInterrupt` (exit code 130) to friendly messages.


## `rigsby_client/server_link.py`
- `server_url()`: the server, fixed at build time (`hatch_build.py` writes `RIGSBY_SERVER_URL`, from the environment or the repository's `.env`, into `_build.py`; default `https://server.rigsby.rahulbaradol.in`); `RIGSBY_SERVER_URL` at run time overrides it.
- `ServerSettings` in `config_dir()/server.json` (mode `0600`): URL and the laptop's key. `normalize_url` turns `https://host` into `wss://host`, a bare `host:port` into `ws://`.
- `ServerLink.open(sync=…)` connects and authenticates (short commands pass `sync=False`: the background process syncs memory). A laptop may hold several connections at once; `keep_connected()` reconnects with backoff (1–30 s) for the voice listener and portal. `fallback_ui` answers approvals and questions for runs this laptop didn't start (e.g. a phone voice command when the phone is offline). The voice listener sets it to an `OverlayUI` on its panel, answered with the buttons, by holding or tapping Control, or in the portal. Without it, such questions are refused.
- `remote_run(link, objective, ui, cancel=…, spoken=…, selected_text=…, source=…, previous=…)` starts the run, routes its events and questions to `ui`, sends `run.cancel` when `cancel` is set, polls `run.status` to catch an end missed while disconnected, and returns the `Task`.
- `RemotePhoneConnection` sends `phone.call` and turns the server's errors back into `CommandError` / `OperatorUnreachable` / `OperatorAuthError`.

---


## Claude Code jobs (`jobs.py`, `jobs_cli.py`)

`check_access()`: `claude` on the PATH (or `RIGSBY_CLAUDE_BIN`), and `claude auth status` reports
`loggedIn`. Only the yes/no and a reason leave the laptop, never the account. `LaptopJobs` keeps
this laptop's jobs in `config_dir()/jobs/jobs.json` (0600), with each run's stream-json output in
`<id>.log`, and keeps the last 100 finished. It answers the server's `jobs.access`, `job.add` (access
is checked again, and the folder must exist), `jobs.list` and `job.cancel`. Its runner thread starts the
earliest due job, one at a time, as `claude -p PROMPT --output-format stream-json --verbose
--permission-mode acceptEdits` (`RIGSBY_JOBS_PERMISSION_MODE`) in the job's folder, in its own process
group. It reports progress (the last tool call or line of text, at most once a second) and the result,
cost and turns as `job.changed` events. Cancel or stop sends SIGTERM to the group. A job still
`running` at load is marked `interrupted`. Jobs time out after 4 hours. `attach(link)` sets this up
for `rigsby start` (both the voice listener and the headless process). Short commands take no jobs.
The portal shows every laptop's jobs. `GET /api/jobs` and `POST /api/jobs/<id>/cancel` go through the server, which gathers them live. The live state's `jobs_version` is bumped when a job changes here or on another laptop (`attach(link, on_any_change=hub.jobs_changed)`), so the Jobs tab (`web/src/JobsView.tsx`) reloads; it also polls every 15 s. `jobs_cli.py` holds `rigsby job` / `rigsby jobs`: `parse_when` reads `18:30`, `9:15 pm`, `in 2h`,
`45m` and `2026-11-29 09:00`, and a relative `--dir` is made absolute on this laptop.

### Sessions started directly (`claude_sessions.py`)

`ClaudeSessions` polls `<claude dir>/projects/*/*.jsonl` every 3 s (newest 100, new bytes only) and folds each
transcript into one entry with `origin: "direct"`. A transcript that stops mid-answer is checked against
`<claude dir>/sessions/*.json` (live process, idle or busy). Jobs run with `--session-id` from `new_session_id()`
(prefix `52494753-`) so they aren't listed twice; older jobs are matched by the session id in their logs.
`jobs.list` carries `shared()` (title, folder, status, times); `RemoteBackend.jobs` puts this laptop's full
entries back in. They send no `job.changed` (no phone toast or activity line per answer): other devices see
them when they list. `job.cancel` on one is refused (`direct_session`).

## Memory (`memory_repo.py`, `memory_sync.py`)

`MemoryRepo` keeps `memory.md` in `config_dir()/memory` as a git repository (needs `git`). Every change is a commit (`add_note`, `forget`, `save` with a base check, hand edits committed before syncing). `bundle(exclude)` is a git bundle of our history minus the peer's commits; `apply(bundle)` fetches it to `refs/rigsby/peer` and fast-forwards, merges (both parents), combines conflict hunks where both sides only added lines, or leaves a real conflict pending (`conflict()` gives ours, theirs, base and a diff3 text; `resolve(text)` commits the merge). `MemoryHandlers` answers `memory.read`, `memory.append`, `sync.state`, `sync.bundle`, `sync.apply`, `sync.seed`; every connection announces itself for a sync. `rigsby memory` (list, add, forget, edit, log, sync, resolve) works on the local repo and then syncs. The portal's `/api/memory` reads and writes this repo, `/api/memory/conflict` and `/api/memory/resolve` drive the conflict editor, which the background process (`rigsby start`) opens in the browser when a sync needs the user. `last_changed()` and `last_synced()` (marked on every `sync.state`/`sync.apply`) feed `rigsby status`.

## `rigsby_client/voice/` (macOS push-to-talk, run by `rigsby start`)

### `__init__.py`
A docstring only: hold Control, speak, release. Install with `uv sync --extra voice`.

### `listener.py`
`Listener` is the background app.
- `run()` loads `server.json` (or explains `rigsby setup`), opens a self-healing `ServerLink`, sets up NSApplication as an accessory (no Dock icon), creates the `Overlay`, checks Accessibility trust, loads the speech model in a background thread, installs the key tap and monitors, starts the browser watcher and runs the Cocoa event loop. A 0.25 s tick keeps Ctrl-C responsive.
- `_on_signal()`: the first Ctrl-C cancels the run, stops recording, hides the overlay and exits with 130. A second Ctrl-C forces an exit.
- `_load_model()` falls back from Apple speech to Whisper unless `--stt apple` was given.
- Push-to-talk: `_on_hold_start` (mic on, "Tink" sound, level meter in `_tick_level`), `_on_hold_end` (transcribe in a thread, then `clean_command`), `_on_hold_cancel`, and `_handle_text` (sends an answer to a pending `ask`, or starts a run).
- Messages on the phone: the server's `phone.message` event shows `offer_message`; **Unlock** starts a `phone_message` run with `UnlockOfferUI`, where that click approves the one lock-screen unlock (the fingerprint is still checked). Same in `desktop.py`.
- Browser rules: `_start_browser_watch` starts `BrowserWatcher` with the rules in memory.md (`MemoryRules`). `_on_browser_url` passes URLs to `RuleMatcher`. `_offer` shows "Not now / Yes" on the overlay without interrupting a busy run, and `_accept` starts the rule's objective.
- `_run()` runs the objective on the server with `remote_run(..., OverlayUI)` on a worker thread; approvals and questions arrive from the server. At the end it shows "Done / Stopped / Couldn't finish" with a **Copy code** button (digits taken with `extract_code`) or a **Copy** button.

### `hotkey.py`
- `HoldDetector` (all systems) is pure logic and unit-tested. Held for 0.4 s: listening; let go: transcribe (under 0.4 s of speech cancels). Let go within 0.3 s: `on_tap`. `other_input()` (any key, modifier, click or scroll) makes the press a shortcut: no tap, and listening is cancelled silently. `activity()` is compared between press and tap/hold, for input no event reported. `escape()` cancels only while listening and then returns True, so the key can be dropped. Stale timers are ignored by a press id.
- `ControlKeys` turns macOS key events into the detector's calls (either control key; ⌘/⇧/⌥/fn first, or the second control key, is a shortcut).
- `install_key_tap()` is a `CGEventTap` on the main run loop that feeds it every key in order, system shortcuts (⌃←) included, and drops an Esc that cancelled. It re-enables itself if macOS turns it off.
- `install_monitors()` watches clicks and scrolls with `NSEvent` monitors (not scroll momentum), and the keyboard too if macOS refused the tap.
- `input_count()` is the system's own count of key and button presses (`CGEventSourceCounterForEventType`): `activity` on macOS.
- `prompting.py` (`Prompting`): what hold and tap do in each state, shared by both listeners. A press that turns out to be a shortcut leaves no trace: it never covers an approval, puts a question back, and doesn't close the text box.
- `keys.py` (Windows, Linux): `KeyRouter` feeds the same detector from pynput. `MouseWatch` listens for a click or scroll only while Ctrl is down.
- `accessibility_trusted()` wraps `AXIsProcessTrustedWithOptions`.

### `recorder.py`
`Recorder` captures 16 kHz mono float32 audio with `sounddevice`, capped at 60 s. It exposes `level` (RMS) for the meter.

### `transcriber.py`
- `SAMPLE_RATE=16000` and `VOCABULARY_HINT` (Blinkit, WhatsApp, Authenticator…).
- `clean_command()` strips a leading "Hey Rigsby," and close mishearings.
- `WhisperTranscriber` uses faster-whisper on CPU with int8, VAD and beam 1, and skips audio shorter than 0.3 s.
- `make_transcriber(engine)`: `auto` picks Apple speech if available, otherwise Whisper.

### `apple.py`
The Python side of Apple's on-device SpeechAnalyzer (macOS 26+).
- `unavailable_reason()` checks for macOS, version ≥ 26 and `swiftc`.
- `build_helper()` compiles `apple_stt.swift` once into the cache dir as `rigsby-stt-<sha12>`.
- `write_wav()` writes 16-bit PCM.
- `AppleTranscriber` keeps the helper running with `--serve` and talks to it in JSON lines over stdin/stdout, one temporary WAV per request.

### `apple_stt.swift`
A Swift CLI (`rigsby-stt`) that uses `SpeechTranscriber`, `SpeechAnalyzer` and `AssetInventory`. It downloads the model if needed and warms up with half a second of silence (the first transcription takes ~3 s). In `--serve` mode it prints `{"ready":true}` and then answers `{"path"}` requests with `{"text"}` or `{"error"}`. It can also transcribe a single file.

### `overlay.py`
A floating AppKit `NSPanel` (HUD material, non-activating, on all Spaces). Its public methods are thread-safe through `AppHelper.callAfter`.
- `show(title, body, tone, buttons, hide_after)`, `set_title`, `hide`, `reset_position`.
- Tone colours: listen, busy, warn, ok, error, info.
- `prompt(...)` shows a text box. The panel can become key only while typing, and leaves the screen to give the keyboard back; any `show` ends typing first (keeping a draft), so Return can't press an approval.
- The panel can be dragged. Its position is saved to `config_dir()/overlay.json` and kept on screen with `clamp()`. By default it sits at the right edge, vertically centred.
- Helpers: `play(sound)` and `copy_to_clipboard(text)`.

### `ui.py`
`OverlayUI` implements `UserInterface` on any `Surface`, so it can be tested without AppKit.
- `confirm()` requires a click on Approve or Deny (a spoken "yes" is not accepted) and times out after 180 s.
- `ask()` waits for a spoken answer (`deliver_answer`) or Skip, for up to 180 s.
- `stop()` sets `cancel_event`, which also denies any pending wait.
- `Button(label, action, primary)` dataclass.

---

## `rigsby_client/watch/`

### `__init__.py`
A docstring: watches the laptop for moments where Rigsby can help.

### `browser.py`
- `BROWSERS` maps bundle ids (Chrome variants, Chromium, Brave, Edge, Vivaldi, Arc, Safari and Safari TP) to the AppleScript expression that returns the front tab's URL.
- `frontmost_bundle_id()` uses `NSWorkspace`.
- `BrowserWatcher` polls every 2 s on a daemon thread, only while there are rules (`wanted`) and a supported browser is in front, using `osascript`. On error `-1743` (Automation permission denied) it remembers the browser and prints how to allow access.

### `rules.py`
Pure logic; no model and no macOS calls.
- `parse_rule(note)`: a note "if/when/whenever … sites … prompt/ask/offer (me) to ACTION" becomes `Rule(sites, action)`; any other note is None. `Site` matches a host and its subdomains (`*.host`: only subdomains), an optional port, and a path at segment boundaries.
- `MemoryRules.current()` rereads memory.md when the file or the profile changes. There are no built-in rules.
- `RuleMatcher.observe(url)` makes one offer per visit; `Match.objective` carries the host but never the path or query.
- `extract_code()` returns the last 6-digit (optionally `123 456` / `123-456`) or 8-digit code in a summary.

---


## `tests/`

| File | Covers |
|---|---|
| `conftest.py` | `isolated_home` fixture (points `RIGSBY_HOME` at a temporary directory). |
| `test_rules.py` | Rule wordings, site matching and lookalikes, one offer per visit, rereading memory.md, what the objective carries, `extract_code`. |
| `test_voice.py` | Control key states (hold, tap, shortcuts), overlay approval, spoken answers, wake-word stripping, panel clamping and position, engine selection, WAV writing. |
| `test_portal.py` | The hub's live state, the portal's HTTP API against a fake server backend (runs, screenshots, memory and its conflict check), commands reaching the listener, other websites and rebound hosts refused. |
| `test_memory_repo.py` | New device gets the whole history, fast-forwards both ways, notes added on both devices merge with both parents, distant edits merge, a real conflict waits and resolves into a merge, editor saves checked against the base, hand edits committed, `combine_additions`. |
