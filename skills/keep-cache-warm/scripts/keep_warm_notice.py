#!/usr/bin/env python3
"""UserPromptSubmit hook: tell the session about keep-warm changes it did not make itself.

Keep-warm can be turned on, moved or turned off for a session from outside it (another session, a tool) or by
the warmer itself (the deadline, a missed cache). Without a word about it the agent would go on telling the
user that the cache is kept warm. Before each prompt this reads the session's log past the point it told last
and, when the latest change came from outside or by itself, adds one line about it to the agent's context.
It also starts a warmer again, silently, when keep-warm is on but its warmer is gone. Quick; never blocks the prompt.
"""

import json
import os
import sys
import time
from datetime import datetime

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import keep_warm_state as kw  # noqa: E402
import keep_warm_warmer as warmer  # noqa: E402

PREFIX = "keep-cache-warm: "


def main():
    try:
        event = json.load(sys.stdin)
        sid = event.get("session_id") if isinstance(event, dict) else None
    except Exception:  # noqa: BLE001 - a notice is never worth a failed prompt
        return 0
    if not kw.valid_session_id(sid):
        return 0
    try:
        notice = take_notice(sid)
        if notice:
            print(json.dumps({"hookSpecificOutput": {"hookEventName": "UserPromptSubmit",
                                                     "additionalContext": notice}}))
    except Exception:  # noqa: BLE001
        pass
    try:
        revive_warmer(sid)
    except Exception:  # noqa: BLE001
        pass
    return 0


def revive_warmer(sid):
    """Start a warmer when keep-warm is on but none runs: a reboot, a logout or a kill ended the old one."""
    state = kw.load_state(sid)
    if state and state.get("until", 0) > time.time():
        warmer.ensure_running(sid)


def take_notice(sid):
    """The notice about the log lines not told yet, or None; marks them told."""
    log_path, told_path = kw.STATE_DIR / f"{sid}.log", kw.told_path(sid)
    try:
        data = log_path.read_bytes()
    except OSError:
        if not told_path.exists():
            # No log yet: whatever it gets from now on is news, so a change from outside that creates it is told.
            kw.STATE_DIR.mkdir(parents=True, exist_ok=True)
            told_path.write_text("0")
        return None
    end = kw.log_end(data)
    try:
        offset = int(told_path.read_text().strip())
    except (OSError, ValueError):
        # The log was there before this session ran the hook (resumed after the update): its old news is not told.
        told_path.write_text(str(end))
        return None
    if offset > len(data):
        offset = 0  # the log was removed and started again
    if end <= offset:
        return None
    latest = None
    for line in data[offset:end].decode(errors="replace").splitlines():
        change = describe(line)
        if change is not False:
            latest = change  # the latest state matters, not the steps before it
    told_path.write_text(str(end))
    return latest


def describe(line):
    """For a line that changes keep-warm's state: the notice for it, or None when the session made it itself.

    False for other lines (warm-ups, failures).
    """
    when, message = line[:19], line[20:]
    try:
        moment = datetime.strptime(when, "%Y-%m-%d %H:%M:%S")
    except ValueError:
        return False
    at = f"{moment:%H:%M}" if moment.date() == datetime.now().date() else f"{moment:%Y-%m-%d %H:%M}"
    outside = message.endswith(kw.FROM_OUTSIDE)
    message = message.removesuffix(kw.FROM_OUTSIDE)
    if message == "deadline reached, turned off":
        return f"{PREFIX}keep-warm was turned off at {at}: its deadline was reached."
    if message.startswith("turned off: "):
        return f"{PREFIX}keep-warm was turned off at {at}: {message.removeprefix('turned off: ')}."
    if message == "turned off":
        return f"{PREFIX}keep-warm was turned off from outside this session at {at}." if outside else None
    if message.startswith("on until "):
        until = message.removeprefix("on until ").split(",")[0]
        return f"{PREFIX}keep-warm was turned on from outside this session at {at}: on until {until}." \
            if outside else None
    if message.startswith("deadline moved from "):
        until = message.split(" to ", 1)[-1].split(",")[0]
        return f"{PREFIX}keep-warm deadline was changed from outside this session at {at}: now on until {until}." \
            if outside else None
    return False


if __name__ == "__main__":
    sys.exit(main())
