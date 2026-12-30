#!/usr/bin/env python3
"""Turn keep-cache-warm on/off for the current Claude Code session and show its status.

  keep_warm.py on [--until 12:00 | --until "2026-10-09 12:00" | --for 3h] [--idle-min 50]
      (on again while it is on moves the deadline; --idle-min keeps its current value unless given)
  keep_warm.py off
  keep_warm.py status
  keep_warm.py payback [--at 18:00 | --for 3h] [--json]   until when warming pays off; with a wait, whether to warm
  keep_warm.py revive [--json]   start the warmers of all sessions still on whose warmer is gone (after a reboot)

  --session ID acts for another session; the session's log marks such changes "(from outside)".
"""

import argparse
import json
import os
import shutil
import subprocess
import sys
import time
from datetime import datetime

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import keep_warm_payback as payback_count  # noqa: E402
import keep_warm_state as kw  # noqa: E402
import keep_warm_warmer as warmer  # noqa: E402

NO_WAKEUPS = "a background fork of the session refreshes the cache; the session gets no wake-up turns"


def main():
    parser = argparse.ArgumentParser(description="Keep the prompt cache of this session warm")
    parser.add_argument("action", choices=("on", "off", "status", "payback", "revive"))
    parser.add_argument("--until", help='until when: "12:00" (the next one) or "2026-10-09 12:00"')
    parser.add_argument("--for", dest="duration", help="for how long: 3h, 90m (default 12h); with payback, the wait")
    parser.add_argument("--at", help='payback: when the session is needed again, "18:00" or "2026-10-09 18:00"')
    parser.add_argument("--json", action="store_true", help="payback, revive: print JSON")
    parser.add_argument("--idle-min", type=float,
                        help="refresh the cache after this many idle minutes "
                             "(default 50, or the current one when keep-warm is already on)")
    parser.add_argument("--session", default=os.environ.get("CLAUDE_CODE_SESSION_ID"))
    args = parser.parse_args()
    if args.action == "revive":
        return revive(args)
    if not args.session:
        sys.exit("no CLAUDE_CODE_SESSION_ID: run this from Bash inside a Claude Code session or pass --session")
    if not kw.valid_session_id(args.session):
        sys.exit(f"bad session id {args.session!r}: only letters, digits, '-' and '_' are allowed")
    return {"on": turn_on, "off": turn_off, "status": status, "payback": payback}[args.action](args)


def _whose(args):
    """The log mark of a change: none when the session makes it itself, else "(from outside)"."""
    return "" if os.environ.get("CLAUDE_CODE_SESSION_ID") == args.session else kw.FROM_OUTSIDE


def _own_change_told(args):
    """The session reports its own change itself; the notice hook must not tell it back."""
    if not _whose(args):
        kw.mark_told(args.session)


def turn_on(args):
    previous = kw.load_state(args.session)
    if previous and previous.get("until", 0) < time.time():
        previous = None
    idle_min = args.idle_min
    if idle_min is None:
        idle_min = previous["idle_min"] if previous else kw.DEFAULT_IDLE_MIN
    if not 0.5 <= idle_min <= 58:
        sys.exit("--idle-min must be 0.5..58: the cache lives 60 minutes")
    try:
        deadline = kw.parse_deadline(args.until, args.duration)
    except ValueError as error:
        sys.exit(f"bad deadline: {error}")
    if deadline <= datetime.now():
        sys.exit(f"{deadline:%Y-%m-%d %H:%M} is already in the past")
    _prune_finished()
    kw.save_state(args.session, {"until": deadline.timestamp(), "idle_min": idle_min})
    left = _span(deadline.timestamp() - time.time())
    if previous:
        before = datetime.fromtimestamp(previous["until"])
        kw.log(args.session, f"deadline moved from {before:%Y-%m-%d %H:%M} to {deadline:%Y-%m-%d %H:%M}, "
                             f"wake after {idle_min:g} min idle{_whose(args)}")
        _own_change_told(args)
        print(f"Keep-warm deadline moved from {_when(before)} to {_when(deadline)} ({left} from now). "
              f"After {idle_min:g} min idle, {NO_WAKEUPS}.")
    else:
        kw.log(args.session, f"on until {deadline:%Y-%m-%d %H:%M}, wake after {idle_min:g} min idle{_whose(args)}")
        _own_change_told(args)
        print(f"Keep-warm ON until {_when(deadline)} ({left} from now). "
              f"After {idle_min:g} min idle, {NO_WAKEUPS}.")
    warmer.ensure_running(args.session)
    _print_cache_facts(args.session)
    _print_payback_line(args.session)


def turn_off(args):
    was_on = kw.load_state(args.session) is not None
    kw.clear_state(args.session)
    warmer.stop(args.session)
    if was_on:
        kw.log(args.session, f"turned off{_whose(args)}")
        _own_change_told(args)
    print("Keep-warm OFF." if was_on else "Keep-warm was already off.")


def status(args):
    state = kw.load_state(args.session)
    if state:
        until = datetime.fromtimestamp(state["until"])
        print(f"Keep-warm ON until {_when(until)} ({_span(state['until'] - time.time())} left). "
              f"After {state['idle_min']:g} min idle, {NO_WAKEUPS}.")
    else:
        print("Keep-warm OFF.")
    _print_cache_facts(args.session)
    _print_payback_line(args.session)
    warmer_pid = warmer.warmer_pid(args.session)
    print(f"Warmer running now: yes (pid {warmer_pid})." if warmer_pid else
          "Warmer running now: no (while keep-warm is on, the next prompt or `on` starts one).")
    _print_sleep_guard(warmer_pid)
    lines = kw.log_lines(args.session)
    warmups = [line for line in lines if kw.WARM_MARK in line]
    pings = sum(" ping:" in line for line in lines)  # wake-ups of keep-warm before 1.1.0
    print(f"Warm-ups in this session: {len(warmups) + pings}.")
    if warmups:
        print(f"Last warm-up at {warmups[-1][:16]}: {warmups[-1].split(', ', 1)[-1]}.")
    for line in lines[-5:]:
        print(f"  {line}")


def revive(args):
    """Start a warmer for every session still on whose warmer is gone, e.g. after a reboot; for a login service.

    Changes no state and writes nothing to the sessions' logs, as the prompt hook's revive does."""
    now, started, running = time.time(), [], []
    for path in sorted(kw.STATE_DIR.glob("*.json")):
        sid = path.stem
        state = kw.load_state(sid) if kw.valid_session_id(sid) else None
        if not isinstance(state, dict) or not isinstance(state.get("until"), (int, float)) or state["until"] <= now:
            continue
        pid = warmer.warmer_pid(sid)
        if pid:
            running.append(sid)
        else:
            pid = warmer.ensure_running(sid)
            started.append(sid)
        if not args.json:
            print(f"{sid}: warmer {'already running' if sid in running else 'started'} (pid {pid})")
    if args.json:
        print(json.dumps({"started": started, "running": running}))
    return 0


def _print_cache_facts(sid):
    last_turn, ttl, context = kw.last_main_turn(kw.find_transcript(sid))
    if last_turn is None:
        print("No model reply found in the session transcript yet.")
        return
    print(f"Last model reply {_span(time.time() - last_turn)} ago; cache TTL {ttl or 'unknown'}; "
          f"context ≈ {(context or 0) // 1000}k tokens.")
    if ttl == "5m":
        print("The cache is 5-minute now (API key or over the plan limit): only --idle-min under 5 (e.g. 4.5) can "
              "hold it; with a larger threshold the warmer turns keep-warm off.")


def payback(args):
    now = time.time()
    try:
        wait = kw.parse_deadline(args.at, args.duration).timestamp() if args.at or args.duration else None
    except ValueError as error:
        sys.exit(f"bad wait: {error}")
    result = payback_count.report(args.session, now, wait)
    if args.json:
        print(json.dumps(result))
        return
    horizon = _epoch(result["horizon"])
    if horizon:
        print(f"Warming pays off until {_when(datetime.fromtimestamp(horizon))} "
              f"({_span(horizon - now)} from now).")
    else:
        print("Warming does not pay off for this session now.")
    if result["context"]:
        print(f"It stands on: context ≈ {result['context'] // 1000}k tokens, model {result['model'] or 'unknown'}, "
              f"cache TTL {result['cache_ttl'] or 'unknown'}; a warm-up costs {result['warm_price']:,.0f} and going "
              f"cold {result['cold_price']:,.0f} input-token prices, so {result['warm_ups']} warm-ups pay off, one "
              f"each {result['idle_min']:g} idle minutes from the last request at {_iso_local(result['last_request'])}.")
    else:
        print("No model reply with its context size found in the session transcript.")
    on_until = _epoch(result["on_until"])
    print(f"Keep-warm is ON until {_when(datetime.fromtimestamp(on_until))}." if on_until else "Keep-warm is OFF.")
    choice = result.get("decision")
    if choice:
        print(f"Decision: warm until {_iso_local(choice['until'])}." if choice["warm"] else
              f"Decision: do not warm ({choice['why']}).")


def _print_payback_line(sid):
    horizon = _epoch(payback_count.report(sid, time.time())["horizon"])
    print(f"For reference, not a deadline: warming pays off until {_when(datetime.fromtimestamp(horizon))}." if horizon
          else "For reference: warming does not pay off for this session now.")


def _epoch(iso):
    return datetime.fromisoformat(iso.replace("Z", "+00:00")).timestamp() if iso else None


def _iso_local(iso):
    return f"{datetime.fromtimestamp(_epoch(iso)):%Y-%m-%d %H:%M}" if iso else "unknown"


def _print_sleep_guard(warmer_pid):
    if not shutil.which("caffeinate"):
        print("Sleep is not managed on this system (no caffeinate): a sleeping machine lets the cache go cold.")
        return
    processes = subprocess.run(["ps", "-axo", "command="], capture_output=True, text=True).stdout.splitlines()
    held = warmer_pid and any(line.endswith(f"caffeinate -i -w {warmer_pid}") for line in processes)
    print(f"Mac kept from idle sleep now: {'yes' if held else 'no'}.")


def _prune_finished():
    now = time.time()
    for path in kw.STATE_DIR.glob("*.json"):
        if not kw.valid_session_id(path.stem):
            continue
        state = kw.load_state(path.stem)
        if state and state.get("until", 0) < now:
            kw.clear_state(path.stem)
    for path in kw.STATE_DIR.glob("*.stamp"):
        pid = (kw.read_stamp(path.stem) or "").split("-")[0]
        if kw.valid_session_id(path.stem) and not (pid.isdecimal() and kw.pid_alive(int(pid))):
            kw.clear_stamp(path.stem)  # left by a warmer or an old hook that has exited
    for path in kw.STATE_DIR.glob("*.warmer"):
        young = now - path.stat().st_mtime < 10  # a warmer starting this moment may not have written its pid
        if kw.valid_session_id(path.stem) and not young and not warmer.warmer_pid(path.stem):
            path.unlink(missing_ok=True)
    for path in kw.STATE_DIR.glob("*.log"):
        if kw.valid_session_id(path.stem) and now - path.stat().st_mtime > 7 * 86400:
            path.unlink(missing_ok=True)
            (kw.STATE_DIR / f"{path.stem}.told").unlink(missing_ok=True)
    for path in kw.STATE_DIR.glob("*.told"):
        # Written by the prompt hook for a session with no log yet; a session that never got one leaves it behind.
        if kw.valid_session_id(path.stem) and not (kw.STATE_DIR / f"{path.stem}.log").exists() \
                and now - path.stat().st_mtime > 7 * 86400:
            path.unlink(missing_ok=True)


def _span(seconds):
    minutes = round(max(0, seconds) / 60)
    return f"{minutes // 60}h {minutes % 60:02d}m" if minutes >= 60 else f"{minutes}m"


def _when(moment):
    days = (moment.date() - datetime.now().date()).days
    day = {0: "today", 1: "tomorrow"}.get(days, f"{moment:%a %b} {moment.day}")
    return f"{day}, {moment:%H:%M}"


if __name__ == "__main__":
    sys.exit(main())
