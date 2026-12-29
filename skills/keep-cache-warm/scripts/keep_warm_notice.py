#!/usr/bin/env python3
"""UserPromptSubmit hook: tell the session about keep-warm changes it did not make itself.

Keep-warm can be turned on, moved or turned off for a session from outside it (another session, a tool) or by
the warmer itself (the deadline, a missed cache). Without a word about it the agent would go on telling the
user that the cache is kept warm. Before each prompt this reads the session's log past the point it told last
and, when the latest change came from outside or by itself, adds one line about it to the agent's context.
Quick and silent otherwise; it never blocks the prompt.
"""

import json
import os
import sys
from datetime import datetime

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import keep_warm_state as kw  # noqa: E402

PREFIX = "keep-cache-warm: "


def main():
    try:
        event = json.load(sys.stdin)
        sid = event.get("session_id") if isinstance(event, dict) else None
        if kw.valid_session_id(sid):
            notice = take_notice(sid)
            if notice:
                print(json.dumps({"hookSpecificOutput": {"hookEventName": "UserPromptSubmit",
                                                         "additionalContext": notice}}))
    except Exception:  # noqa: BLE001 - a notice is never worth a failed prompt
        pass
    return 0


def take_notice(sid):
    """The notice about the log lines not told yet, or None; marks them told."""
    log_path, told_path = kw.STATE_DIR / f"{sid}.log", kw.STATE_DIR / f"{sid}.told"
    try:
        data = log_path.read_bytes()
    except OSError:
        return None
    try:
        offset = int(told_path.read_text().strip())
    except (OSError, ValueError):
        offset = 0
    if offset > len(data):
        offset = 0  # the log was removed and started again
    end = data.rfind(b"\n") + 1  # a line still being written is told next time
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
