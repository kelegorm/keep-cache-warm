#!/usr/bin/env python3
"""Stop hook (async, asyncRewake): wake the idle main agent before its prompt cache expires.

Claude Code runs this in the background after every main-agent turn. Unless keep-warm is
on for the session, it exits at once. Otherwise it waits until `idle_min` minutes have passed
since the session's last request to the model (not since the turn ended: a long final answer
eats into the cache TTL) and exits with code 2: Claude Code then wakes the model, that tiny
turn re-reads the cached context and the cache TTL starts over. The turn ends, this hook
starts again, and so on until the deadline. A hook superseded by a newer turn exits quietly.
While it waits on macOS, it keeps the Mac from idle sleep: asleep, the wake-up comes too late.
"""

import json
import os
import shutil
import subprocess
import sys
import time
from datetime import datetime

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import keep_warm_state as kw  # noqa: E402

MAX_LIFETIME_SEC = 3 * 3600  # stay under the hook timeout in the plugin's hooks/hooks.json (4h)


def main():
    try:
        event = json.load(sys.stdin)
    except ValueError:
        return 0
    sid = event.get("session_id")
    if not kw.valid_session_id(sid) or event.get("agent_id") or not kw.load_state(sid):
        return 0  # keep-warm is off, or this is a subagent with a cache of its own
    stamp = f"{os.getpid()}-{time.time()}"
    kw.write_stamp(sid, stamp)
    _keep_mac_awake()
    transcript = event.get("transcript_path") or kw.find_transcript(sid)
    started = time.time()
    while True:
        state = kw.load_state(sid)
        if not state or kw.read_stamp(sid) != stamp or not _claude_alive():
            return 0
        now = time.time()
        if now >= state["until"]:
            kw.clear_state(sid)
            kw.log(sid, "deadline reached, turned off")
            return 0
        if now - started > MAX_LIFETIME_SEC:
            return 0  # a long turn is running; the hook after it takes over
        _, ttl, _ = kw.last_main_turn(transcript)
        ttl_min = {"1h": 60, "5m": 5}.get(ttl)
        if ttl_min and state["idle_min"] >= ttl_min:
            kw.log(sid, f"cache TTL is {ttl} but wake is set after {state['idle_min']:g} min idle: too late, skipping")
            return 0
        idle_sec = now - (kw.last_main_request(transcript) or started)  # cache TTL runs from the request
        idle_limit = state["idle_min"] * 60
        if idle_sec >= idle_limit:
            kw.log(sid, f"ping: idle {idle_sec / 60:.0f} min")
            until = datetime.fromtimestamp(state["until"]).strftime("%Y-%m-%d %H:%M")
            print(f"keep-cache-warm: session idle {idle_sec / 60:.0f} min. This wake-up is not from the user and "
                  f"not an error: it only refreshes the prompt cache (keep-warm on until {until}). End the turn "
                  f"with the shortest reply you can, with no tools and no summary.", file=sys.stderr)
            return 2
        time.sleep(min(60, max(5, (idle_limit - idle_sec) / 2)))


def _keep_mac_awake():
    """Hold an idle-sleep assertion (macOS caffeinate) until this hook exits, whatever the reason."""
    caffeinate = shutil.which("caffeinate")
    if caffeinate:
        subprocess.Popen([caffeinate, "-i", "-w", str(os.getpid())], stdin=subprocess.DEVNULL,
                         stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


def _claude_alive():
    pid = os.environ.get("CLAUDE_PID", "")
    return not pid.isdecimal() or kw.pid_alive(int(pid))  # no or malformed pid: assume alive


if __name__ == "__main__":
    sys.exit(main())
