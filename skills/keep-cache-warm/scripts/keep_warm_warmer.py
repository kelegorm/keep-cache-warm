#!/usr/bin/env python3
"""Warmer: one background process per session with keep-warm on; refreshes its cache by headless forks.

  keep_warm_warmer.py <session id>

Started detached by `keep_warm.py on`. The cache's lifetime runs from the latest request that read it: the
session's own last request to the model, or the latest warm-up, whichever is later. Once `idle_min` minutes
have passed since then, the warmer runs a fork of the session that reads the cache and resets its lifetime; the
session itself gets no turn. It warms until the deadline or until keep-warm is turned off, whether or not a
Claude Code process runs the session: the fork needs only the transcript.
"""

import os
import shutil
import signal
import subprocess
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import keep_warm_fork as fork  # noqa: E402
import keep_warm_state as kw  # noqa: E402

RETRY_SEC = 60
GIVE_UP_SEC = 15 * 60  # failing this long: a woken Mac has had time to get its network back
NEW_RUN_GAP_SEC = 3 * RETRY_SEC  # an attempt this long after the previous failure starts a new run (the Mac slept)


def main(argv):
    sid = argv[1] if len(argv) > 1 else None
    if not kw.valid_session_id(sid):
        return 2
    if not acquire_lock(sid):
        return 0  # another warmer holds the session
    signal.signal(signal.SIGTERM, lambda *_: sys.exit(0))
    try:
        _keep_mac_awake()
        run(sid)
    finally:
        if lock_holder(sid) == os.getpid():
            lock_path(sid).unlink(missing_ok=True)
    return 0


def run(sid):
    """The warmer's loop; returns when the warmer should exit."""
    started = time.time()
    stamp = f"{os.getpid()}-warmer-{started}"
    retry_at = 0
    failing_since = None  # first failure of the current run of failed warm-ups
    failed_at = None  # end of the latest failed warm-up: a slow fork must not stretch the gap to the next attempt
    own_warm = None  # exact epoch of this warmer's last fork: the log's local time is ambiguous when clocks go back
    while True:
        if lock_holder(sid) != os.getpid():
            return  # a racing start replaced the lock; the newer warmer goes on
        # Sessions started before keep-warm 1.1.0 may still run the old Stop hook, which wakes its session
        # unless the stamp is no longer its own: a fresh stamp makes it exit quietly instead.
        kw.write_stamp(sid, stamp)
        state = kw.load_state(sid)
        if not state:
            return
        now = time.time()
        if now >= state["until"]:
            kw.clear_state(sid)
            kw.log(sid, "deadline reached, turned off")
            return
        transcript = kw.find_transcript(sid)
        _, ttl, _ = kw.last_main_turn(transcript)
        if ttl == "5m" and state["idle_min"] >= 5:
            turn_off(sid, f"cache TTL is {ttl} but wake is set after {state['idle_min']:g} min idle: too late")
            return
        stamps = [t for t in (kw.last_main_request(transcript), kw.last_warm(sid), own_warm) if t is not None]
        anchor = max(stamps) if stamps else started
        idle, limit = now - anchor, state["idle_min"] * 60
        if idle < limit:
            failing_since = None  # the session's own request read the cache since: the run of failures is over
            time.sleep(min(60, max(5, (limit - idle) / 2)))
            continue
        if now < retry_at:
            time.sleep(retry_at - now)
            continue
        try:
            read, wrote = fork.warm(sid, transcript)
        except fork.ForkFailed as error:
            kw.log(sid, f"warm failed: {error}")
            if failing_since is None or now - failed_at > NEW_RUN_GAP_SEC:
                failing_since = now
            failed_at = time.time()
            if failed_at - failing_since >= GIVE_UP_SEC:
                turn_off(sid, f"warm-ups kept failing for {GIVE_UP_SEC // 60} min: {error}")
                return
            retry_at = time.time() + RETRY_SEC
            continue
        failing_since = None
        # Stamped with the fork's start: its request goes out seconds later, so this is the safe anchor.
        kw.log(sid, f"warm: idle {idle / 60:.0f} min, read {read}, wrote {wrote}", at=now)
        own_warm = now
        # A late fork (the Mac slept) rewrites a cache that has expired, and that is expected: stopping now would
        # make the person pay the rewrite again on return. A fork on time that still rewrote missed the cache: its
        # copy differs from the session's (another model or Claude Code), and more warm-ups would warm that copy.
        if idle < (300 if ttl == "5m" else 3600) and wrote > read:
            turn_off(sid, f"the warm-up came on time but missed the cache (read {read}, wrote {wrote})")
            return


def turn_off(sid, reason):
    kw.clear_state(sid)
    kw.log(sid, f"turned off: {reason}")


def lock_path(sid):
    return kw.STATE_DIR / f"{sid}.warmer"


def acquire_lock(sid):
    kw.STATE_DIR.mkdir(parents=True, exist_ok=True)
    for _ in range(2):
        try:
            fd = os.open(lock_path(sid), os.O_CREAT | os.O_EXCL | os.O_WRONLY)
        except FileExistsError:
            if warmer_pid(sid):
                return False
            lock_path(sid).unlink(missing_ok=True)  # left by a warmer that died
            continue
        with os.fdopen(fd, "w") as f:
            f.write(str(os.getpid()))
        return True
    return False


def lock_holder(sid):
    try:
        text = lock_path(sid).read_text().strip()
    except OSError:
        return None
    return int(text) if text.isdecimal() else None


def warmer_pid(sid):
    """Pid of the live warmer of the session, or None."""
    pid = lock_holder(sid)
    return pid if pid and _is_warmer(pid, sid) else None


def _is_warmer(pid, sid):
    if not kw.pid_alive(pid):
        return False
    if os.name == "nt":
        return True
    try:
        command = subprocess.run(["ps", "-o", "command=", "-p", str(pid)], capture_output=True, text=True,
                                 timeout=5).stdout
    except (OSError, subprocess.SubprocessError):
        return True
    return "keep_warm_warmer" in command and sid in command  # the pid may belong to another program by now


def ensure_running(sid):
    """Start a warmer for the session unless a live one holds it; return the pid of the one running."""
    pid = warmer_pid(sid)
    if pid:
        return pid
    process = subprocess.Popen([sys.executable, os.path.abspath(__file__), sid], stdin=subprocess.DEVNULL,
                               stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True)
    return process.pid


def stop(sid):
    pid = warmer_pid(sid)
    if pid:
        os.kill(pid, signal.SIGTERM)


def _keep_mac_awake():
    """Hold an idle-sleep assertion (macOS caffeinate) until this warmer exits: asleep, the cache goes cold."""
    caffeinate = shutil.which("caffeinate")
    if caffeinate:
        subprocess.Popen([caffeinate, "-i", "-w", str(os.getpid())], stdin=subprocess.DEVNULL,
                         stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


if __name__ == "__main__":
    sys.exit(main(sys.argv))
