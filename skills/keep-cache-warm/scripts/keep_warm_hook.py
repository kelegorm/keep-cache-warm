#!/usr/bin/env python3
"""Stop hook: make sure a warmer runs for the session while keep-warm is on there.

Quick and silent: it never wakes the session. It restarts a warmer that died, and resumes warming in a
session resumed after its earlier process ended (the warmer stops when no process runs the session).
"""

import json
import os
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import keep_warm_state as kw  # noqa: E402
import keep_warm_warmer as warmer  # noqa: E402


def main():
    try:
        event = json.load(sys.stdin)
    except ValueError:
        return 0
    sid = event.get("session_id")
    if not kw.valid_session_id(sid) or event.get("agent_id"):
        return 0  # a subagent has a cache of its own
    state = kw.load_state(sid)
    if state and state.get("until", 0) > time.time():
        warmer.ensure_running(sid)
    return 0


if __name__ == "__main__":
    sys.exit(main())
