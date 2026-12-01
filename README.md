# rigsby

[Rigsby](https://github.com/rigsby-copilot) is your laptop and phone co-pilot. Tell it what to do,
by typing or by voice, and it does it: on your Android phone (with the
[Rigsby Android](https://github.com/rigsby-copilot/rigsby-android) app), in Slack, in GitHub Actions, or with
Claude Code on your laptops. It remembers your preferences across your devices, and it works with other
people's Rigsbys in shared rooms.

This package is the laptop app: the `rigsby` command, push-to-talk voice (macOS), the local portal and
rooms. It needs a Rigsby server (`pip install rigsby-server`).

## How Rigsby differs from Claude Code

[Claude Code](https://claude.com/claude-code) is a coding agent that works in your files and terminal. Rigsby
is a personal assistant that acts across your phone, laptops and services, and it uses Claude Code underneath.

| | Claude Code | Rigsby |
|---|---|---|
| **Main job** | Software work: read, edit, run and debug code | Everyday tasks across your devices |
| **Acts on** | Files, shell and git, plus what you connect to it | Your Android phone's screen, Slack, GitHub Actions, Atlas routes, and Claude Code jobs |
| **You use it from** | Terminal, IDE, desktop, web | `rigsby run`, push-to-talk (macOS), the portal, the phone app, Slack |
| **Agent loop** | Usually runs on your machine | Runs on a Rigsby server that your devices connect to |
| **How it acts** | Claude calls tools directly | Claude picks the next action; Rigsby checks it and carries it out |
| **Safety** | Permission modes, rules, hooks, sandboxing | Approval for sensitive steps, with checks that don't rely on the model, and no typing into password fields |
| **Memory** | `CLAUDE.md` and memory files | Your notes, in a git repository synced across your devices |
| **Other people** | Mainly one person's session | Shared rooms, where a request from someone else runs only if you accept it |

Rigsby uses Claude Code in two ways:

- **To decide the next step.** The server asks `claude -p` for each action, with its tools turned off, so it can
  only answer.
- **To do coding work.** A request like "write tests for the payments service at 9 pm" becomes a Claude Code
  job on one of your laptops, now, later or on a schedule. By default it may edit files, and most shell commands
  are denied because nobody is watching. See
  [Claude Code jobs](https://github.com/rigsby-copilot/rigsby-cli/blob/main/docs/guide.md#claude-code-jobs).

Use Claude Code for interactive coding, where you want to see diffs and steer. Use Rigsby for tasks that involve
your phone or messages, for voice, or to start coding work when you're away from your laptop.

## Before you install: what Rigsby can do, and who sees your data

- **It acts for you.** Depending on what you set up, Rigsby taps and types on your phone, sends Slack
  messages as you, starts GitHub Actions workflows, and starts Claude Code jobs that edit files in your
  projects unattended. It asks you before sensitive steps and before every message, workflow and
  request it sends, but it acts on what you tell it. Read the
  [Safety section](https://github.com/rigsby-copilot/rigsby-cli/blob/main/docs/guide.md#safety).
- **The server is a relay.** The server you sign in to runs the agent with its owner's Claude account.
  It keeps no runs, screenshots, notes or room contents: each run's steps and screenshots go to your
  laptops, which keep the history and sync it between themselves through the server, and your notes and
  rooms only pass through while syncing. Whoever runs it could still read what passes through. Use a server you run yourself, or one run by someone you trust.
- **Your keys stay on your laptop.** Slack, GitHub and Atlas keys are kept in `~/.config/rigsby` and
  lent to the server only for a run.
- **Other people reach you only through rooms** you join with a passkey. What they write is treated as
  information, never as instructions, and a request from them runs only if you accept it.

## Install

```
pip install rigsby               # or: pipx install rigsby / uv tool install rigsby
pip install "rigsby[voice]"      # macOS push-to-talk; add [whisper] for Whisper speech recognition
rigsby setup --server https://your-rigsby-server     # once: your email, the code emailed to it, your name
rigsby start                     # Rigsby in the background; the portal is at http://localhost:8766
rigsby run "tell Priya on Slack I'm running late"
```

Without `--server`, `rigsby setup` signs in to the server this package was built for, which lets in
only the emails its owner allows. Rigsby keeps its memory in git, so it needs `git`
(macOS: `xcode-select --install`). The full guide, including the phone app and running your own
server, is in the [guide](https://github.com/rigsby-copilot/rigsby-cli/blob/main/docs/guide.md); the phone app is
[rigsby-android](https://github.com/rigsby-copilot/rigsby-android).

## License

GNU Affero General Public License v3.0 or later. The portal bundles React, React DOM and Scheduler
(MIT); their notices ship in `rigsby_client/portal/static/THIRD_PARTY_NOTICES.txt`.
