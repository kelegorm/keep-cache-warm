#!/usr/bin/env python3
"""Warmer: one background process per session with keep-warm on; refreshes its cache by headless forks.

  keep_warm_warmer.py <session id>

Started detached by `keep_warm.py on` or by the Stop hook. The cache's lifetime runs from the latest
request that read it: the session's own last request to the model, or the latest warm-up, whichever is
later. Once `idle_min` minutes have passed since then, the warmer runs a fork of the session that reads the
cache and resets its lifetime; the session itself gets no turn. It stops at the deadline, when keep-warm is
turned off, and when no Claude Code process runs the session any more. A cache that went cold anyway (say,
the Mac slept) is not revived: the warmer waits for the session's next request and goes on from there.
"""

import json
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
    cold_logged = None
    own_warm = None  # exact epoch of this warmer's last fork: the log's local time is ambiguous when clocks go back
    while True:
        if lock_holder(sid) != os.getpid():
            return  # a racing start replaced the lock; the newer warmer goes on
        # Sessions started before keep-warm 1.1.0 still run the old Stop hook, which wakes its session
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
        if not session_running(sid):
            kw.log(sid, "no running Claude Code process has this session: warmer stopped")
            return
        transcript = kw.find_transcript(sid)
        _, ttl, _ = kw.last_main_turn(transcript)
        if ttl == "5m" and state["idle_min"] >= 5:
            kw.log(sid, f"cache TTL is {ttl} but wake is set after {state['idle_min']:g} min idle: too late, skipping")
            return
        stamps = [t for t in (kw.last_main_request(transcript), kw.last_warm(sid), own_warm) if t is not None]
        anchor = max(stamps) if stamps else started
        idle, limit = now - anchor, state["idle_min"] * 60
        if idle >= (300 if ttl == "5m" else 3600):
            if cold_logged != anchor:  # reviving a cold cache costs a full write nobody is waiting for
                kw.log(sid, f"cache went cold {idle / 60:.0f} min after the last request: "
                            f"waiting for the session's next request")
                cold_logged = anchor
            time.sleep(60)
            continue
        if idle < limit:
            time.sleep(min(60, max(5, (limit - idle) / 2)))
            continue
        if now < retry_at:
            time.sleep(retry_at - now)
            continue
        try:
            read, wrote = fork.warm(sid, transcript)
        except fork.ForkFailed as error:
            kw.log(sid, f"warm failed: {error}")
            retry_at = time.time() + RETRY_SEC
            continue
        # Stamped with the fork's start: its request goes out seconds later, so this is the safe anchor.
        kw.log(sid, f"warm: idle {idle / 60:.0f} min, read {read}, wrote {wrote}", at=now)
        own_warm = now


def session_running(sid):
    """Whether a live Claude Code process runs the session, by Claude Code's registry of its processes."""
    try:
        files = list(kw.SESSIONS_DIR.glob("*.json")) if kw.SESSIONS_DIR.is_dir() else None
    except OSError:
        files = None
    if files is None:
        return True  # the registry is undocumented: without it, assume the session is alive
    for path in files:
        try:
            entry = json.loads(path.read_text())
        except (OSError, ValueError):
            continue
        if not isinstance(entry, dict) or entry.get("sessionId") != sid:
            continue
        pid = entry.get("pid")
        if isinstance(pid, int) and kw.pid_alive(pid):
            return True
    return False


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
