# rigsby

[Rigsby](https://github.com/Rahul-Baradol/rigsby) is your laptop and phone co-pilot. Tell it what to do,
by typing or by voice, and it does it: on your Android phone, in Slack, in GitHub Actions, or with
Claude Code on your laptops. It remembers your preferences across your devices, and it works with other
people's Rigsbys in shared rooms.

This package is the laptop app: the `rigsby` command, push-to-talk voice (macOS), the local portal and
rooms. It talks to a Rigsby server (`rigsby-server`).

```
pip install rigsby               # or: pipx install rigsby / uv tool install rigsby
pip install "rigsby[voice]"      # macOS push-to-talk; add [whisper] for Whisper speech recognition
rigsby setup                     # once: your email, the code emailed to it, and your name
rigsby start                     # Rigsby in the background; the portal is at http://localhost:8766
rigsby run "tell Priya on Slack I'm running late"
```

Rigsby keeps its memory in git, so it needs `git` (macOS: `xcode-select --install`). The full guide,
including the phone app and running your own server, is in the
[repository](https://github.com/Rahul-Baradol/rigsby#readme).

Licensed under the GNU Affero General Public License v3.0 or later.
