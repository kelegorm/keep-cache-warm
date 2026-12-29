"""One real warmer process per session: the Stop hook starts it, a second start does nothing, `off` stops it.

The session's last request is shifted to two minutes ago, so the warmer only waits and never forks.
"""

import json
import os
import signal
import subprocess
import sys
import time
import unittest

from session_home import REQUEST_SENT, SCRIPTS, SESSION, SessionHome, kw

import keep_warm_warmer as warmer


class WarmerStartTest(unittest.TestCase):
    def setUp(self):
        self.home = SessionHome(self, shift=time.time() - 2 * 60 - REQUEST_SENT)
        self.home.patch(self)
        self.env = self.home.env()
        for name in ("CLAUDE_CODE_SESSION_ID", "CLAUDE_PID", "CLAUDECODE"):
            self.env.pop(name, None)

    def script(self, name, *args, stdin=""):
        return subprocess.run([sys.executable, str(SCRIPTS / name), *args], input=stdin, env=self.env,
                              capture_output=True, text=True, timeout=30)

    def wait_for(self, check):
        deadline = time.time() + 10
        while time.time() < deadline:
            value = check()
            if value:
                return value
            time.sleep(0.05)
        self.fail("timed out")

    def stop_if_running(self, pid):
        if warmer._is_warmer(pid, SESSION):
            os.kill(pid, signal.SIGTERM)

    def test_hook_starts_one_warmer_and_off_stops_it(self):
        kw.save_state(SESSION, {"until": time.time() + 3600, "idle_min": kw.DEFAULT_IDLE_MIN})
        event = {"session_id": SESSION, "transcript_path": str(self.home.transcript), "hook_event_name": "Stop",
                 "stop_hook_active": False}
        hook = self.script("keep_warm_hook.py", stdin=json.dumps(event))
        self.assertEqual(hook.returncode, 0, hook.stderr)
        pid = self.wait_for(lambda: warmer.warmer_pid(SESSION))
        self.addCleanup(self.stop_if_running, pid)

        second = self.script("keep_warm_warmer.py", SESSION)
        self.assertEqual(second.returncode, 0, second.stderr)
        self.script("keep_warm_hook.py", stdin=json.dumps(event))
        on = self.script("keep_warm.py", "on", "--for", "2h", "--session", SESSION)
        self.assertIn("the session gets no wake-up turns", on.stdout)
        self.assertEqual(warmer.warmer_pid(SESSION), pid)
        self.assertIn(f"Warmer running now: yes (pid {pid})", self.script("keep_warm.py", "status", "--session",
                                                                          SESSION).stdout)

        self.script("keep_warm.py", "off", "--session", SESSION)
        self.wait_for(lambda: not kw.pid_alive(pid) or not warmer._is_warmer(pid, SESSION))
        self.assertFalse(warmer.lock_path(SESSION).exists())
        self.assertEqual(self.home.calls(), [])
        self.assertFalse(any(" warm" in line for line in kw.log_lines(SESSION)))


if __name__ == "__main__":
    unittest.main()
