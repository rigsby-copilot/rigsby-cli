# Rigsby on the laptop: the guide

Everything `rigsby` does, from setup to rooms. The server and the phone app have their own guides:
[rigsby-server](https://github.com/rigsby-copilot/rigsby-server/blob/main/docs/guide.md), [rigsby-android](https://github.com/rigsby-copilot/rigsby-android/blob/main/docs/guide.md).

### Laptop

From PyPI (no checkout needed; the voice extra is for macOS push-to-talk):

```
pip install "rigsby[voice]"        # or: pipx install rigsby / uv tool install "rigsby[voice]"
```

Then `rigsby setup --server https://your-server` signs in to your own server; without `--server` it
uses the one the package was built for (below). The laptop remembers the server after that.

Or from this checkout, as an editable install that follows `git pull`:

```
python3 install.py
rigsby setup       # once: your email, the code emailed to it, and your name; the key stays on this laptop
rigsby start       # Rigsby in the background: connection, memory sync, portal, push-to-talk (macOS)
rigsby status      # running or not, your account, memory age and last sync, server and phone
rigsby update      # update to the latest release with uv, and restart Rigsby (uv tool installs)
rigsby portal      # open the portal in your default browser
rigsby stop
```

To install or update the Android app on a phone connected by USB (USB debugging on; needs `adb`):

```
rigsby install-app           # the latest release of rigsby-android on GitHub; nothing to do if up to date
rigsby install-app --check   # only compare versions
```

If the app on the phone is signed with a different key than the release, Android refuses the update.
`rigsby install-app --replace` then uninstalls it first, after asking: that deletes its sign-in, saved
pattern, Atlas settings and any rides not uploaded yet.

The background process logs to `~/.config/rigsby/daemon/rigsby.log`; `rigsby start --foreground`
runs it in the terminal instead.

`rigsby signout` stops Rigsby, has the server forget this laptop, and deletes its key and your
Slack, GitHub and Atlas keys.

**Your data on a shared laptop.** Memory, rooms and Claude Code jobs are kept per profile, in
`~/.config/rigsby/profiles/<hash of your email>/`. Signing out keeps yours there as a backup, for your
email only. Someone else who signs in on the laptop starts with fresh, empty ones. When you sign in
again, Rigsby picks yours up and syncs them with your other devices. Data from before this change goes
to whoever is signed in when you update; if nobody is, it's set aside and given to no one.


### The server's URL

The clients don't ask for it: it is fixed when they're built, from `RIGSBY_SERVER_URL` (in the
environment, or in the repository's `.env`), defaulting to `https://server.rigsby.rahulbaradol.in`.
The Python package writes it into `rigsby_client/_build.py` (`hatch_build.py`); the Android
app gets it as `BuildConfig.SERVER_URL`. To test against a local server, build with
`RIGSBY_SERVER_URL=ws://192.168.1.5:8770` (the emulator reaches the Mac at `ws://10.0.2.2:8770`).
`RIGSBY_SERVER_URL` set when running `rigsby` overrides the built-in one too, and
`rigsby setup --server URL` signs in to any other server (https, or plain http/ws only on this machine
or a private network). The laptop then keeps using that server.


## Usage

```
rigsby run "get my GitHub code for Rahul-Baradol from Microsoft Authenticator"
rigsby run --dry-run "open Blinkit"            # one decision, nothing executed
rigsby run --max-steps 40 --model opus "…"   # default model: sonnet (fast); or set RIGSBY_MODEL

rigsby screenshot -o screen.png                # manual control, useful for debugging
rigsby tree                                    # accessibility elements on screen
rigsby apps [filter] / launch <name|package>
rigsby tap X Y / swipe X1 Y1 X2 Y2 / back / home / type "text" [--submit]
```

To keep costs down, the agent works from the accessibility element list by default and only sends a
screenshot when Claude asks for one (`see_screen_next`), after a failed action, or when the screen has
no accessible elements. Pass `--always-screenshot` to send one every step. Claude finds apps with
`find_app` (a search of the phone's installed-app list) instead of swiping through the launcher.

When a run ends, the server hands its steps and screenshots to your laptops that are running Rigsby
(`rigsby start`) and keeps nothing; each keeps them in its profile folder
(`~/.config/rigsby/profiles/<profile>/runs/<timestamp>/`), and a laptop that was off catches up from
another one when it connects. The portal shows them. Press Ctrl‑C to stop a run (the
server stops after the current action). If the phone isn't connected, phone commands fail at once.


## The Control key: hold it to speak, tap it to type

```
rigsby start                             # --locale en-IN, --stt whisper, --reset-position, --no-voice
```

While Rigsby runs, on every system:

- **Hold Control**, speak ("get my GitHub code for Rahul-Baradol"), release: it runs. Either Control key works.
- **Tap Control** (press and let go): a text box opens, to type it instead.

Control is also part of many shortcuts, so a press counts only if it is alone: any other key, click or scroll
while it is down (Ctrl+C, ⌃-click, Ctrl+scroll) means it wasn't for Rigsby. Listening starts after 0.4 seconds. If
you hold Control that long before pressing the other key, the panel shows briefly and goes away, and what the
microphone heard is dropped.

Changed your mind while speaking? Press **esc** while still holding Control: the recording is dropped and nothing runs
(on macOS the Esc doesn't reach the app in front).
A small panel on the right edge of the screen shows *Listening*, then each step with a **Stop**
button. Approvals appear as **Approve / Deny** buttons (a click, never a spoken "yes"); if Rigsby
asks a question, hold Control again and say the answer, or tap it and type. Results (e.g. a 2FA code) stay on the panel with
a **Copy** button. Drag the panel anywhere; it remembers the spot (`rigsby start --reset-position`
puts it back at the right edge).

Speech is transcribed on the Mac; audio never leaves it.

**Typing.** In the text box **enter** runs it, **shift-enter** adds a line, and **esc** closes it (tapping Control
again closes it too, keeping what you typed). If another panel needs the spot (an approval, say), it takes over
without the keyboard, so Enter can never approve anything, and your text is there the next time. Selected text
works as it does with voice (macOS).

**Other things that use Control alone.** macOS dictation ("Press Control twice", System Settings → Keyboard →
Dictation), Windows' "Show location of pointer when I press the CTRL key", and double-Ctrl in some editors also
react to it; turn those off or give them another key if they get in the way.

**Selected text.** Select text in any Mac app, then hold Control and say what to do with it: "send this to
Ravi on Slack", "WhatsApp this to Mom". Rigsby reads the selection when you release Control and types it on
the phone exactly as selected (the panel shows "With selected text: …"). The agent uses it only when
your command refers to it. Rigsby reads the selection with the Accessibility permission it already has; in apps
that don't expose it, it presses ⌘C and then restores your clipboard. Password fields are never read.
Note that the selection is sent to Claude along with your command.

**Sites you name.** With a site open in your browser, say or type "remember this site as grafana": Rigsby adds
`Site: grafana is https://…` to memory.md (saying it again with another site updates it). After that "open
grafana", "go to grafana", "where is grafana?" or just "grafana" opens it in your browser, on any of your
laptops, without a run. "remember https://… as grafana" works too, also with `rigsby run`. Parts of a link that look like
credentials (tokens, passwords) are left out, since memory.md goes to your other devices and to Claude on runs.
Reading the open tab is macOS only (Chrome, Safari, Edge, Brave, Arc, Vivaldi).

**Windows and Linux.** **esc** while speaking also reaches the app in front. The same panel appears at the top right, with the same buttons. Speech is transcribed on this
computer with Whisper. Install with `python3 install.py client` (answer yes to push-to-talk) or
`pip install "rigsby[voice,whisper]"`; on Linux also install `python3-tk` for the panel and PortAudio
(`libportaudio2`) for the microphone. Keys are seen everywhere on Windows and under X11; under Wayland only
while an X11 app is in front. Selected text and browser rules are macOS only.


## Rooms: work with other people's Rigsbys

Profiles on the same server (see "Profiles") can work together in **rooms**. In the portal's **Rooms** tab
(http://localhost:8766/#/rooms) or **Rooms** in the phone app:

- **Create** a room with an ID and a passkey you choose, permanent or lasting some hours, then share the
  ID and passkey with the others. **Join** with them; someone already in the room must be online to let
  you in (a wrong passkey matches nobody).
- Each member sets their **responsibilities**. Every member's Rigsby sees the other members, their
  responsibilities and the room's **`collaboration.md`**, and uses them on every run.
- `collaboration.md` is shared by everyone in the room, on all their devices, and syncs the same way as
  memory: clean edits merge by themselves; if two people change the same lines, the portal shows both
  and you pick what to keep. Edit it in the portal; the phone shows it. Its name is fixed: a member's copy
  that renames or deletes it (or adds other files) is refused, and a hand-deleted one is put back.
- **Messages**: send a message to the room, for everyone or for named members. Every member can read
  every message; "to" says who it's for, and only they get a notification on their laptops when it
  arrives. Every member's Rigsby sees each room's latest messages (as what people said, never as
  instructions), so you can ask "what did Ben say in launch?", or say "tell Ben in launch the deploy is
  done" and your Rigsby writes the message and asks you to approve it before sending.
  Messages sync like `collaboration.md`, so someone offline gets them the next time they connect while
  another member is online.
- **Requests**: ask another member's Rigsby to do something ("ask Priya's Rigsby to run the staging
  deploy"). There's an approval gate at each end. You approve the request before it's sent (when Rigsby
  writes it). Nothing runs on their side until they accept it: `rigsby room accept ID` shows the task
  and asks before running it in their terminal, where their Rigsby still asks before each sensitive
  step (and before every Claude Code job). They can decline instead. Either way you're notified, and
  when the run ends its summary comes back to the room. A request is for one member and is answered
  once.
- Anyone can **leave**; the room stays in **Previously connected**. Nobody can delete a room. A
  temporary room ends at its time.
- Leaving (or a room ending) keeps only a **read-only snapshot** of the room as it was, at
  `~/.config/rigsby/profiles/<profile>/rooms/.previous/<id>-<time>/`: plain files, no sync, nothing new
  reaches it, and Rigsby no longer reads it. Joining again starts a fresh copy from the members; the
  snapshot stays as it was.
- **Room IDs are unique on the server**, across every profile, even with everyone offline: creating a room
  claims its ID, and an ID any room already has is refused (a temporary room's ID is free again once it
  ends). The server keeps only a hash of each ID (`~/.config/rigsby/server/room_ids.json`), never the
  ID, passkey or anything in the room; since IDs are short, whoever runs the server could guess which
  IDs exist by hashing likely names. Rooms made before this are recorded when their laptops connect.
  As a backstop, a room is also who created it and when: two rooms that still share an ID and passkey
  never merge, and the newer one is marked as a duplicate ("leave it and create one with a new ID").

Or from the command line (with `rigsby start` running; passkeys are asked for, hidden):

```
rigsby room                                       # your current and previous rooms
rigsby room create ROOM -r "Backend"              # --hours 8 for a temporary room
rigsby room join ROOM -r "Design"                 # someone in the room must be online
rigsby room show ROOM                             # members, responsibilities, collaboration.md, latest messages
rigsby room edit ROOM                             # collaboration.md in $EDITOR (--from FILE, or - for stdin)
rigsby room me ROOM "Backend and the API"         # just `rigsby room me ROOM` shows yours
rigsby room send ROOM "API is on staging"         # to everyone
rigsby room send ROOM --to ben "Can you review?"  # for Ben (name or email; repeat --to for more)
rigsby room messages ROOM                         # the latest 20 (-n 0 for all)
rigsby room ask ROOM --to priya "Run the staging deploy"   # a request for Priya's Rigsby
rigsby room requests                              # for you (pending, …) and yours, with how they went
rigsby room accept 1a2b3c4d                       # shows it, asks, runs it here, reports back
rigsby room decline 1a2b3c4d "Not today"
rigsby room leave ROOM
```

ROOM is the room's ID, e.g. `rigsby room send alaiy "hi"`.

Shortcuts, through the room you share with them (`--room` if you share several):

```
rigsby msg priya "Lunch at 1?"
rigsby ask priya "Run the staging deploy"
```

Or just tell Rigsby: "tell Priya the API is on staging", "ask Priya's Rigsby to run the deploy".

`--passkey-stdin` reads the passkey from stdin, for scripts.

Apart from the hashed IDs, the server keeps nothing about rooms. Each room lives in a git repository on every member's laptops
(`~/.config/rigsby/profiles/<profile>/rooms/<id>/`), and your list of rooms travels with your memory. While a laptop is
connected it tells the server which rooms it is in, as a token derived from the ID and passkey; the
server lets two profiles exchange a room's data only when both presented the same token, and forgets it
when the laptop disconnects. Rooms need Rigsby running on a laptop (`rigsby start`); the phone uses
yours through the server. Room data passes through the server, like memory, so the server's operator
could see it.


## Shared clipboard

Send text to the clipboards of your other devices that are online (laptops and the phone). Nothing is
shared unless you ask, and the server only passes it on; it never stores it.

- Laptop: `rigsby clip` sends this clipboard (`rigsby clip "text"` or `… | rigsby clip` sends that
  instead), or press **⌃⌥C** (macOS) / **Ctrl+Alt+C** (Windows, Linux) while Rigsby runs (`rigsby start`).
- Phone: **Send clipboard** in the app, the **Send clipboard** action on Rigsby's notification, the
  **Send to Rigsby** Quick Settings tile, or Share → **Send to Rigsby**. Android only lets an app read the
  clipboard while it is in front, so sending from the phone is always a tap.

Receiving is automatic while Rigsby runs on the device: the text lands on its clipboard, with a short
notice. Text only, up to 100,000 characters.


## Claude Code jobs

Ask for coding work by voice or text, from a laptop or the phone: "fix the login bug in rigsby",
"write tests for the payments service at 9 pm". Rigsby hands the work to Claude Code on one of your
laptops.

**Tell Rigsby where your projects are, once, in its memory.** For example:
`rigsby memory add "Projects: rigsby is at ~/Documents/projects/rigsby on the office mac"`. The agent
takes each job's folder and laptop from these notes. If the notes don't say, it asks you and then
remembers the answer. It also writes a complete prompt for Claude Code that includes any relevant
conventions from your notes.

A laptop takes jobs only if Claude Code is installed and signed in there (`claude auth status`), and
only while Rigsby runs there (`rigsby start`). Without Claude Code, it takes none.

The server stores no jobs. It hands each job at once to the laptop that was named, or else to the
least busy laptop with Claude Code, and refuses the job if none is online. That laptop:

- keeps the job, including scheduled ones (in `~/.config/rigsby/jobs/`);
- reads a time like "18:30", "tomorrow 9:00" or "in 2h" in its own time zone;
- runs one job at a time, as `claude -p … --permission-mode acceptEdits` in the job's folder;
- reports each change to your other devices, and the phone says when a job ends.

**Repeating jobs.** Say how often: "every day at 7 pm, run the tests on rigsby", or `--every "day 19:00"`. These work:
`every day 19:00`, `every weekday 9:00, 18:00`, `every mon, thu 10:00`, `every 2h` (15 minutes at the least; the first run
is one interval from now). When a run ends, even by failing, the laptop queues the next. Runs missed while the laptop was
off don't pile up: one runs when Rigsby is back, then it's the usual times again. A run cut short by Rigsby stopping isn't
retried. Cancelling any run ends the repeating. The laptop keeps the last 30 runs of each repeating job.

**Past jobs.** Ask about them ("what did last night's job change?", "which jobs failed this week?"), or give them to a
new job: "every day at 7 pm, summarise what the jobs did today", or `--past 24h` (`7d`, `all`). The job gets, when it
starts, what was asked and what came out of the jobs that ended since (up to about 40 KB, newest first), from every
laptop, but nothing from Claude Code sessions you started yourself. Someone else's room request can't use either.

The job list is shared across your profile's devices. Every laptop keeps a copy of the jobs on your
other laptops and catches up on what it missed when it reconnects, so the whole list shows everywhere.
That includes jobs on a laptop that is offline, which show their last known status and are marked
*offline*. Each job says which device triggered it and which laptop runs it.

`acceptEdits` lets Claude edit files in that folder. Anything else that needs approval, such as most
shell commands, is denied, because nobody is watching. `RIGSBY_JOBS_PERMISSION_MODE` on the laptop
changes the permission mode.

You can also manage jobs directly on a laptop:

- `rigsby job "prompt" --dir ~/code/app [--laptop NAME] [--at 18:30 | --every "day 19:00"] [--past 24h] [--wait]` hands one over.
- `rigsby jobs` lists every job (with where it runs and who triggered it), and says which laptops take jobs.
- `rigsby jobs show ID` and `rigsby jobs cancel ID` follow or cancel one.
- Saying "how is my job going?" or "cancel that job" works too.
- To see every job across your laptops, open the portal's **Jobs** tab
  (http://localhost:8766/#/jobs), or **View jobs** in the phone app.

On the phone, **View jobs** lists every job with its status, the laptop it runs on and the device that
triggered it. It's for viewing: tap a job for its details, and a scheduled or running job has **Cancel
job**; the laptop running it stops it, and every device shows it as cancelled. To start a job from the
phone, give Rigsby a command (spoken or typed); name the laptop in it to choose where it runs, e.g.
"run the tests on rigsby on office mac at 2 am".

**Sessions you start yourself.** The list also has the Claude Code sessions you start directly on a laptop, in
VS Code, the terminal, the desktop app or with `claude -p`: one entry per session, *running* while Claude works
and *done* once it has answered. Rigsby reads the files Claude Code keeps in `~/.claude/projects` (the latest 100
sessions, so it also shows what ran while Rigsby was off), and needs no set-up in Claude Code. Your other devices
get a session's title (or, until it has one, the start of its first prompt), folder, status and times, through
the server; the prompts and Claude's answers show only in the portal of the laptop it ran on. Rigsby doesn't
stop these sessions, doesn't announce their end on the phone, and leaves them out of runs for other people's room
requests (this needs an up-to-date server). Filter the Jobs tab by *Rigsby* or *Direct*. To turn it off:
`RIGSBY_CLAUDE_SESSIONS=0 rigsby start`.

The public activity log says only that a job was handed out or ended, never its prompt.


## Portal: see what Rigsby is doing

While Rigsby runs (`rigsby start`) it also serves a local web page at **http://localhost:8766**:

- **Now**: what Rigsby is doing right now, as a conversation: your command, any selected text, each step
  on the phone, and the result. The panel's buttons (**Approve / Deny**, **Stop**, **Copy code**) work
  here too, you can type an answer when Rigsby asks something, and you can type a new command.
  The on-screen panel keeps showing while the portal tab is in front.
  The panel's **Hide** button keeps progress updates off screen; it comes back by itself when Rigsby
  needs you (an approval, a question, a result or an error), and the portal always shows everything.
- **History**: every run (voice, typed, browser prompts and `rigsby run`), searchable, with each step's
  reasoning and the phone screenshots from `~/.local/share/rigsby/runs/`.
- **Jobs**: the Claude Code jobs on every laptop of your profile that is online, and the sessions you started yourself.
  - It shows which laptops take jobs, and why the others don't.
  - It lists scheduled and running jobs, then finished ones.
  - Each job opens to its folder, who asked, its times, prompt, progress, error or result, and a **Cancel** button.
  - The tab reloads whenever a job changes on any laptop.
- **Memory**: view and edit Rigsby's notes.

The React source is in `web/`; the server side is `rigsby_client/portal/`. The installer
builds it when Node 20+ is installed; by hand:

```
cd web
npm install
npm run build        # into rigsby_client/portal/static, served by rigsby start
```

`rigsby start --portal-port 9000` changes the port and `--no-portal` turns it off. For portal
development, run `npm run dev` (with Rigsby started) and open http://localhost:5173.

The server listens on 127.0.0.1 only and refuses requests from other websites.


## Your keys: Slack, GitHub, Atlas

Keys belong to your profile, so sign in first: `rigsby slack`, `rigsby github` and `rigsby atlas`
refuse to set anything until `rigsby setup` has signed this laptop in to your Rigsby server and has
your name. Your name is how your bots are called: **“<name> (rigsby)”**, described as **“<name>'s
Rigsby, co-pilot”**. It's also how you appear in rooms. `rigsby setup --your-name NAME` changes it.

Each profile brings its own keys, and they stay on its laptops. The server holds no one's keys:
when a run starts, it asks the profile's laptops for them (the one that started the run first), uses
them for that run only, keeps them in memory and drops them when the run ends. A laptop keeps them in
`~/.config/rigsby/connectors.json` (readable only by you); `rigsby signout` deletes it. `rigsby status`
shows what's set, never the keys themselves. Set them on a laptop that's usually online: a run started
from the phone borrows them from any of the profile's laptops that is.


## Slack without the phone

Rigsby uses your own Slack **agent app** instead of tapping through the Slack app on the phone. It's
much faster, and if a command only involves Slack, the phone isn't touched at all. You can also talk
to Rigsby inside Slack.

1. Create the app: api.slack.com/apps → **Create New App** → **From a manifest**, then paste what
   `rigsby slack manifest` prints. It names the app “<your name> (rigsby)”, describes it as
   “<your name>'s Rigsby, co-pilot”, and turns on Socket Mode and the agent pane.
2. **Basic Information → App-Level Tokens → Generate**, with the `connections:write` scope: the
   **app token** (`xapp-`).
3. **Install App → Install to Workspace**: the **bot token** (`xoxb-`) and the **user token** (`xoxp-`).
4. On a laptop: `rigsby slack setup` (asks for the three tokens, hidden). Rigsby picks them up
   without a restart.

What each token does:

| Token | Used for | Where it goes |
|---|---|---|
| User (`xoxp-`) | finding people and channels; sending messages **as you**, DMs too | lent to the server for a run |
| Bot (`xoxb-`) | the Rigsby app's replies when you talk to it; sending when there's no user token | lent to the server for a run |
| App (`xapp-`) | Socket Mode: Slack's events reach your laptop over its own connection | never leaves the laptop |

Nothing else is needed: no client ID or secret, signing secret or verification token. Those are for
apps that other workspaces install, or that receive events at a public URL. Socket Mode needs neither.

**Sending.** Say or run e.g. "tell Ravi on Slack I'm running late", or select text and say "send this
to the design channel on Slack". Rigsby looks up the person or channel, shows you the exact message and
recipient, and sends it only after you **Approve**. A send counts as done only when Slack confirms it
posted there; it's never retried by itself.

**Talking to Rigsby in Slack.** Open the Rigsby app in Slack (its agent pane or its DMs) and type a
command, as you would on the laptop. Your laptop starts the run, and approvals and questions come back
in the same thread: reply **yes** to approve, or answer the question. Say **stop** to cancel. The
result is the reply. Only you can command it: messages from anyone else are refused. It needs
`rigsby start` running on one of your laptops; if several are, Slack picks one.

To mark messages as Rigsby's, set a sign-off: `rigsby slack signoff sent by rigsby, Rahul's copilot`.
Rigsby (not the model) adds it on its own line to every message it sends, and you see it in the
approval. `rigsby slack signoff --off` removes it.

- A run whose command mentions Slack starts without the phone. If it also needs the phone, Rigsby
  connects to it at that point and shows Claude the screen before anything is tapped.
- The model only fills in fields (a search, a recipient ID and the text); Rigsby makes the requests.
  Tokens are never shown to the model, saved with a run, or put in an error.
- `rigsby slack` shows which tokens are set; `rigsby slack remove` forgets them.


## GitHub Actions

Rigsby can list and trigger GitHub Actions workflows with your own GitHub token, also without the
phone: "run the deploy workflow on rigsby with env prod", "did the last CI run pass?".

1. Make a token: a fine-grained one (github.com/settings/personal-access-tokens) with **Actions: read
   and write** on your repositories, or a classic one with `repo` and `workflow`.
2. On a laptop: `rigsby github token` (asks for it, hidden), and optionally
   `rigsby github repo owner/name` as the default repository.

- The model never writes a request. It fills in fields (repo, workflow, branch, inputs), which are
  checked so nothing can be read as a path, and Rigsby calls GitHub's API itself. Only four requests
  exist: list your repositories, list a repository's workflows, list recent runs, and dispatch a workflow.
- Listing never asks. Triggering a workflow always needs your **Approve**, showing the repository,
  workflow, branch and inputs. A failed trigger is reported, not retried. After a trigger, Rigsby
  reports the new run's link.
- The workflow must have a `workflow_dispatch` trigger; GitHub refuses others.
- `rigsby github` shows the setup; `rigsby github remove` forgets the token.


## Atlas: road familiarity and navigation

[Atlas](../atlas) is a separate project: a personal engine that learns which Bengaluru
roads you ride, how familiar you are with them, and the routes you repeat, and guides you back when you
leave one. It owns everything about location: its own Android app records GPS and uploads it straight
to Atlas. Rigsby is only a client of Atlas's API, so you can ask about it in plain
language. Rigsby works the same without it.

1. Run Atlas behind https on a public name (see [rigsby-atlas](https://github.com/rigsby-copilot/rigsby-atlas)) and, on a laptop, connect
   Rigsby: `rigsby atlas setup https://atlas.example.com` (paste the token from `atlas token`). The
   server won't call localhost or a bare IP address for a profile, so use the public name even when
   Atlas runs on the same machine.
2. Record rides with the Atlas app on the phone (see Atlas's README).

Then ask Rigsby, without touching the phone screen: "how much of the city have I explored?",
"how well do I know the roads around Indiranagar?", "compare routes to Koramangala", "take me to the
office on my usual route", "start an exploration ride to Cubbon Park", "stop navigation".

- Atlas computes every number and route; the model only fills in fields (coordinates, mode,
  route id) and reports the results. It takes coordinates, not place names: for "home" or "office" the
  model uses your recognised routes' endpoints or your saved notes, or asks.
- "Compare routes to …" starts from Atlas's latest GPS fix (`GET /location/latest`) when a ride
  is recording or the fix is under 15 minutes old; otherwise Rigsby asks where you are.
- Rigsby cannot start or stop recording; that is done in the Atlas app.
- `rigsby atlas` shows the setup; `rigsby atlas remove` forgets it.


## Memory

Tell Rigsby things to keep in mind: "remember: in Slack, use the Acme workspace", or right after a
run, "that was wrong, next time pick the Acme account". It saves a short note and follows the notes on every run. Rigsby re-reads them before every step,
so edits apply right away, even mid-run. History shows which notes each run used. They never
override the approval and safety rules.

**Where the memory lives.** On your devices, not the server: each laptop keeps `memory.md` in its
own git repository (`~/.config/rigsby/memory`), and every change is a commit. When a device
connects or changes the memory, the server relays the missing git history between online devices
(in memory only; it stores no copy), so they all converge on the same history:

- one device ahead: the others fast-forward;
- the phone keeps a copy too (Rigsby Android, a bare git repository via JGit): it only fast-forwards,
  never merges, and lets a new or long-offline laptop get the whole history when no other laptop is on;
- both changed different notes, or both added notes: a merge commit with both histories as parents;
- both changed the *same* note differently: nothing is overwritten; the portal's conflict editor opens
  in your browser (served by your own `rigsby` client), shows both versions, and saves your
  resolution as a merge commit, which then reaches the other devices.

For a run, the server reads the memory from the laptop that started it (or another online one) and
sends `remember` notes back to it. A new laptop gets the whole history from one that is online; with
every device offline there is nothing to fetch, because the server keeps no copy. The server's old
`memory.md`, if any, is handed to the first device that syncs and then deleted from the server.

```
rigsby memory                            # list
rigsby memory add "Blinkit: pick the cheapest Coca-Cola can"
rigsby memory forget 2
rigsby memory edit                       # open memory.md in $EDITOR
rigsby memory log                        # its git history
rigsby memory sync                       # sync with your other devices now
rigsby memory resolve                    # open the conflict editor
```

Needs `git` on each laptop. The notes are sent to Claude with every run, so don't put secrets in them.
- **Apple speech (default on macOS 26+)**: Apple's on-device SpeechAnalyzer. Rigsby compiles a small
  Swift helper on first run (needs the Xcode Command Line Tools: `xcode-select --install`) and
  macOS downloads its speech model once. About 0.2s per command once warm.
- **Whisper** (`--stt whisper`, or automatically on older macOS): answer yes to Whisper in `python3 install.py`;
  the model (~140 MB for `base.en`) downloads on first use.

Spoken commands can mishear names ("unblink it" for "Blinkit"); Claude is told the command was
spoken and checks app names with `find_app`. Shortcuts that use Control are
ignored.

### WhatsApp messages

On the phone, tap **WhatsApp alerts on your laptop** in Rigsby and allow notification access. When a WhatsApp
message arrives while the phone is locked or its screen is off, the panel and the portal ask whether to unlock
it. **Unlock** asks for your fingerprint (where the laptop has a reader), draws your saved pattern and opens
the phone's notifications; Claude isn't involved. Your laptops are told only that there is a message, never
who sent it or what it says. Muted chats don't prompt, and prompts are at least 30 seconds apart. Needs the
saved pattern, Rigsby Android 0.3.5 and push-to-talk running (not `--no-voice`).

### Browser rules

While Rigsby runs (macOS, with push-to-talk) it can watch the browser and offer to do something when you
open a site. The rules are notes in your memory, one line each:

```
- If the site opened is signin.aws.amazon.com, *.awsapps.com, then prompt to open Microsoft Authenticator
- When I open github.com/sessions, prompt to get my GitHub code from Microsoft Authenticator
```

Add one with `rigsby memory add "If the site opened is …, then prompt to …"`, in `rigsby memory edit` or in
the portal. A rule starts with **if**, **when** or **whenever**, names the sites, then says **prompt**
(or **ask**, **offer**) **to** and what to do. Changes apply within seconds, and sync to your other laptops.

- `example.com` also matches its subdomains; `*.example.com` matches only subdomains.
- `example.com/login` matches that page and those under it; `localhost:3000` needs that port.
- `*` in a path stands for anything, slashes too: `github.com/*/settings/access` is that page of any repository.
- One prompt per visit: again after you leave the site and come back. It never interrupts a running task.

The panel shows what you wrote, with **Not now** and **Yes**. **Yes** runs it as a command that names the
site's host. If the result has a one-time code, **Copy code** puts just the digits on the clipboard. There
are no built-in sites, and `triggers.json` is no longer used.

Only when there are rules and a browser is in front does Rigsby read the current tab's URL, every 2 seconds
(AppleScript; Chrome, Safari, Arc, Brave, Edge, Vivaldi, Chromium; not Firefox). URLs are matched on the
laptop; nothing is sent until you click **Yes**, and then only the host. Turn it off with `--no-watch`.

The first URL read per browser makes macOS ask to let your terminal app control that browser
(Privacy & Security → Automation); allow it.

One-time setup for the terminal app you run it from:
- **Accessibility** (System Settings → Privacy & Security → Accessibility): needed to see the Control key.
  Restart Rigsby (`rigsby stop`, `rigsby start`) after granting it.
- **Microphone**: macOS asks the first time you hold Control.


## Safety

- **No unauthenticated control.** Only `/health`, the redacted `/activity.json` and sign-in are open.
  A device signs in with a 6-digit code emailed to an address on the server's profile: the device and
  server run an ECDH (P-256) exchange and derive the device's key from it *and* the code (HKDF), so
  neither the key nor the code crosses the network; 5 tries per code, 10 minutes, rate-limited sends.
  Every later message is AES‑256‑GCM encrypted under that key, bound to its endpoint and timestamp,
  and rejected if replayed. Responses are bound to their request. Signing the phone in again
  replaces its old key; `rigsby-server unpair KEY_ID` signs any device out.
- **Confirmation for irreversible actions.** Claude must flag purchases, payments, sends, posts and
  deletions; independently, the laptop forces confirmation when the tapped element's label looks
  like a commit button ("Place order", "Pay", "Send", …). You must type `yes`.
- **No app secrets.** The operator refuses to type into password fields. When an app asks for a
  fingerprint, PIN, password, pattern or OTP, Claude uses `wait_for_user`: Rigsby tells you what to
  do on the phone and carries on by itself once the screen changes.
- **Lock screen (optional).** Tap **Set unlock pattern** in the app and draw your pattern twice. It is
  encrypted with an Android Keystore key and never leaves the phone (that screen is also blocked from
  screenshots). When a run finds the phone locked, the laptop asks you, and on `yes` the phone draws the
  pattern on the lock screen. Under **Apps allowed to use the pattern** you can also list apps (e.g.
  `com.azure.authenticator`) whose own unlock prompt it may answer, again only after your `yes`; that list
  can only be edited on the phone. Prompts an app delegates to Android Settings (Microsoft Authenticator does
  this on Samsung) count as Settings' and are left to you; Rigsby resumes once you approve. It is never used
  on other apps' prompts, Claude cannot trigger it, and one
  failed attempt pauses it until you save the pattern again, so it cannot lock you out. Without a saved
  pattern (or if you say no), unlock the phone yourself and the run resumes automatically.
  Pattern locks only; PIN and password lock screens are not supported. `rigsby unlock` does it on demand.
  Nothing is drawn while you record the pattern in the app. To keep the lock screen from drawing it while
  Rigsby unlocks, turn off Android's **Make pattern visible** (Screen lock settings; on Samsung, Lock
  screen → Secure lock settings).
- **No laptop access for the model.** Claude is invoked with `--tools ""` (no Bash, no file tools,
  no MCP), so it can only look at the screen and answer. Slack posts and GitHub requests are made by
  Rigsby from validated fields, never written by the model (see "Slack without the phone" and "GitHub Actions").
- **Commands from Slack** count only from the Slack user who owns the user token; anyone else is refused.
- On-screen text is treated as untrusted content, not instructions.

