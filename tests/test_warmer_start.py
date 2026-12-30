"""Real processes: `on` starts one warmer, `revive` starts the warmers of sessions still on, a second start does nothing, `off` from outside stops it, and the
prompt hook tells the session of that `off` once, while its own `on` goes untold, and tells a session with no log
yet of the `on` from outside that creates it; the prompt hook restarts a warmer that died while keep-warm is on. The old Stop hook is a no-op.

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

    def script(self, name, *args, stdin="", env=None):
        return subprocess.run([sys.executable, str(SCRIPTS / name), *args], input=stdin, env=env or self.env,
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

    def notice(self):
        event = {"session_id": SESSION, "transcript_path": str(self.home.transcript), "cwd": str(self.home.launch),
                 "hook_event_name": "UserPromptSubmit", "prompt": "how is it going?"}
        run = self.script("keep_warm_notice.py", stdin=json.dumps(event))
        self.assertEqual(run.returncode, 0, run.stderr)
        return run.stdout

    def test_on_starts_one_warmer_off_from_outside_stops_it_and_the_session_is_told_once(self):
        own = {**self.env, "CLAUDE_CODE_SESSION_ID": SESSION}
        on = self.script("keep_warm.py", "on", "--for", "2h", env=own)
        self.assertIn("the session gets no wake-up turns", on.stdout)
        self.assertIn("For reference, not a deadline: warming pays off until", on.stdout)
        pid = self.wait_for(lambda: warmer.warmer_pid(SESSION))
        self.addCleanup(self.stop_if_running, pid)

        second = self.script("keep_warm_warmer.py", SESSION)
        self.assertEqual(second.returncode, 0, second.stderr)
        self.script("keep_warm.py", "on", "--for", "3h", env=own)
        self.assertEqual(warmer.warmer_pid(SESSION), pid)
        self.assertIn(f"Warmer running now: yes (pid {pid})", self.script("keep_warm.py", "status", env=own).stdout)
        self.assertEqual(self.notice(), "")  # the session's own changes are not told back
        log = kw.STATE_DIR / f"{SESSION}.log"
        self.script("keep_warm.py", "on", "--for", "4h", env=own)
        self.assertEqual(kw.told_path(SESSION).read_text(), str(log.stat().st_size))  # own `on` moved the point

        self.script("keep_warm.py", "off", "--session", SESSION)
        self.wait_for(lambda: not kw.pid_alive(pid) or not warmer._is_warmer(pid, SESSION))
        self.assertFalse(warmer.lock_path(SESSION).exists())
        self.assertTrue(kw.log_lines(SESSION)[-1].endswith(" turned off (from outside)"))
        told = json.loads(self.notice())["hookSpecificOutput"]
        self.assertEqual(told["hookEventName"], "UserPromptSubmit")
        self.assertRegex(told["additionalContext"],
                         r"^keep-cache-warm: keep-warm was turned off from outside this session at \d\d:\d\d\.$")
        self.assertEqual(self.notice(), "")
        self.assertEqual(self.home.calls(), [])
        self.assertFalse(any(" warm" in line for line in kw.log_lines(SESSION)))

    def test_the_prompt_hook_restarts_a_warmer_that_died_and_tells_no_old_news(self):
        kw.save_state(SESSION, {"until": time.time() + 3600, "idle_min": kw.DEFAULT_IDLE_MIN})
        kw.log(SESSION, "turned off (from outside)")  # old news for a session resumed after the update
        kw.log(SESSION, "on until 2099-01-01 12:00, wake after 50 min idle (from outside)")
        self.assertEqual(self.notice(), "")
        pid = self.wait_for(lambda: warmer.warmer_pid(SESSION))
        self.addCleanup(self.stop_if_running, pid)
        self.assertEqual(self.notice(), "")
        self.assertEqual(warmer.warmer_pid(SESSION), pid)  # a live warmer is left alone

    def test_a_session_with_no_log_yet_is_told_of_the_on_that_creates_it(self):
        self.assertEqual(self.notice(), "")
        self.script("keep_warm.py", "on", "--for", "2h", "--session", SESSION)
        pid = self.wait_for(lambda: warmer.warmer_pid(SESSION))
        self.addCleanup(self.stop_if_running, pid)
        told = json.loads(self.notice())["hookSpecificOutput"]["additionalContext"]
        self.assertRegex(told, r"^keep-cache-warm: keep-warm was turned on from outside this session at \d\d:\d\d: "
                               r"on until \d{4}-\d\d-\d\d \d\d:\d\d\.$")

    def test_revive_starts_the_warmers_of_sessions_still_on_and_leaves_running_ones_alone(self):
        past = "0b8da6d3-0000-4000-8000-000000000000"
        kw.save_state(SESSION, {"until": time.time() + 3600, "idle_min": kw.DEFAULT_IDLE_MIN})
        kw.save_state(past, {"until": time.time() - 60, "idle_min": kw.DEFAULT_IDLE_MIN})
        (kw.STATE_DIR / "not a session.json").write_text("{}")
        first = self.script("keep_warm.py", "revive")
        self.assertEqual(first.returncode, 0, first.stderr)
        pid = self.wait_for(lambda: warmer.warmer_pid(SESSION))
        self.addCleanup(self.stop_if_running, pid)
        self.assertEqual(first.stdout, f"{SESSION}: warmer started (pid {pid})\n")
        second = self.script("keep_warm.py", "revive", "--json")
        self.assertEqual((second.returncode, json.loads(second.stdout)), (0, {"started": [], "running": [SESSION]}))
        self.assertEqual(warmer.warmer_pid(SESSION), pid)
        self.assertFalse(warmer.lock_path(past).exists())
        self.assertEqual(kw.log_lines(SESSION), [])

    def test_the_prompt_hook_starts_no_warmer_past_the_deadline(self):
        kw.save_state(SESSION, {"until": time.time() - 60, "idle_min": kw.DEFAULT_IDLE_MIN})
        self.assertEqual(self.notice(), "")
        time.sleep(0.5)
        self.assertFalse(warmer.lock_path(SESSION).exists())

    def test_the_old_stop_hook_is_a_no_op_whatever_it_gets(self):
        kw.save_state(SESSION, {"until": time.time() + 3600, "idle_min": kw.DEFAULT_IDLE_MIN})
        event = json.dumps({"session_id": SESSION, "hook_event_name": "Stop", "stop_hook_active": False})
        for stdin in (event, "", "not json"):
            hook = self.script("keep_warm_hook.py", stdin=stdin)
            self.assertEqual((hook.returncode, hook.stdout, hook.stderr), (0, "", ""))
        self.assertIsNone(warmer.warmer_pid(SESSION))


if __name__ == "__main__":
    unittest.main()
