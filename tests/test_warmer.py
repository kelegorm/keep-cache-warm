"""The warmer's decisions on a fake clock: when it forks the session, and when it does not.

The real warmer loop runs in-process; its sleeps advance the clock, and scheduled actions (a real turn
of the session, turn-off) happen between its checks. Forks go through the real fork call to the fake
`claude` of session_home, so the success line in the log is the one the warmer really writes.
The session's last request went out at 13:29:37.776Z, so its one-hour cache is cold from 14:29:37.776Z.
No Claude Code process runs the session in any of these tests: the warmer does not ask.
"""

import json
import os
import subprocess
import sys
import time
import unittest
from datetime import datetime
from pathlib import Path
from unittest import mock

from session_home import ANSWER_MODEL, ANSWER_VERSION, FIXTURES, REQUEST_SENT, SESSION, TRACES, SessionHome, kw

import keep_warm_fork as fork
import keep_warm_warmer as warmer

MIN = 60


class FakeClock:
    """time.time/time.sleep for the warmer; actions run once the clock passes their moment."""

    def __init__(self, start):
        self.now = start
        self.actions = []
        self.slept = 0
        self.checks_since_sleep = 0

    def time(self):
        self.checks_since_sleep += 1
        if self.checks_since_sleep > 5:  # fail rather than hang on a loop that forks again and again
            raise AssertionError("the warmer checks again and again without sleeping")
        return self.now

    def sleep(self, seconds):
        self.checks_since_sleep = 0
        self.slept += 1
        self.now += seconds
        due = sorted((action for action in self.actions if action[0] <= self.now), key=lambda action: action[0])
        self.actions = [action for action in self.actions if action[0] > self.now]
        for _, act in due:
            act()


class WarmerCase(unittest.TestCase):
    shift = 0.0

    def setUp(self):
        self.home = SessionHome(self, shift=self.shift)
        self.home.patch(self)
        self.fork_id = json.loads((FIXTURES / "fork_result.json").read_text())["session_id"]
        self.neighbour = self.home.config / "todos" / f"{SESSION}-agent-{SESSION}.json"
        self.neighbour.parent.mkdir()
        self.neighbour.write_text("the session's own")

    def assert_no_traces(self):
        self.assertEqual([name for name in TRACES if (self.home.config / name.format(id=self.fork_id)).exists()], [])
        for name in ("projects/-project/{id}", "session-env/{id}", "file-history/{id}"):
            self.assertFalse((self.home.config / name.format(id=self.fork_id)).exists(), name)
        self.assertTrue(self.neighbour.exists())
        self.assertTrue(self.home.transcript.exists())

    def run_warmer(self, start, stop, actions=()):
        """Turn keep-warm on, run the warmer from `start` and turn keep-warm off at `stop`."""
        clock = FakeClock(start)
        clock.actions += [*actions, (stop, lambda: kw.clear_state(SESSION))]
        self.enterContext(mock.patch.object(warmer, "time", clock))
        self.clock = clock
        kw.save_state(SESSION, {"until": start + 10 * 3600, "idle_min": kw.DEFAULT_IDLE_MIN})
        self.assertTrue(warmer.acquire_lock(SESSION))
        warmer.run(SESSION)
        return clock

    def warm_times(self):
        return [datetime.strptime(line[:19], "%Y-%m-%d %H:%M:%S").timestamp()
                for line in kw.log_lines(SESSION) if " warm: " in line]


class WarmerTest(WarmerCase):
    def test_turned_on_at_minute_49_forks_a_minute_later_with_the_sessions_model(self):
        self.run_warmer(REQUEST_SENT + 49 * MIN, stop=REQUEST_SENT + 53 * MIN)
        [warm_at] = self.warm_times()
        self.assertGreaterEqual(warm_at, REQUEST_SENT + 50 * MIN - 1)
        self.assertLess(warm_at, REQUEST_SENT + 50.5 * MIN)
        self.assertIn(f"{datetime.fromtimestamp(warm_at):%Y-%m-%d %H:%M:%S} warm: idle 50 min, read 194897, "
                      f"wrote 1201", kw.log_lines(SESSION))
        [call] = self.home.calls()
        self.assertEqual(call["argv"], [
            "-p", "--resume", SESSION, "--fork-session", "--no-session-persistence", "--model", "claude-opus-5-5",
            "--effort", "xhigh", "--settings", '{"disableAllHooks":true}', "--max-turns", "1",
            "--output-format", "json", fork.PROMPT])
        self.assertEqual(Path(call["cwd"]).resolve(), self.home.launch.resolve())
        for name in ("CLAUDE_CODE_SESSION_ID", "CLAUDE_PID", "CLAUDECODE"):
            self.assertNotIn(name, call["env"])
        self.assertEqual(call["env"]["CLAUDE_CONFIG_DIR"], str(self.home.config))
        self.assertEqual(call["env"]["CLAUDE_CODE_DISABLE_AUTO_MEMORY"], "1")
        self.assert_no_traces()

    def test_a_real_turn_after_a_warm_moves_the_next_warm(self):
        turn = REQUEST_SENT + 55 * MIN
        clock = self.run_warmer(REQUEST_SENT + 49 * MIN, stop=turn + 53 * MIN,
                                actions=[(turn, lambda: self.home.append_turn(turn))])
        first, second = self.warm_times()
        self.assertLess(first, REQUEST_SENT + 50.5 * MIN)
        self.assertGreaterEqual(second, turn + 50 * MIN - 1)  # not 50 min after the first warm
        self.assertLess(second, turn + 50.5 * MIN)
        self.assertEqual(len(self.home.calls()), 2)
        self.assertLess(clock.slept, 110)

    def test_a_warm_later_than_the_last_request_is_the_anchor(self):
        kw.log(SESSION, "warm: idle 50 min, read 194000, wrote 900", at=REQUEST_SENT + 40 * MIN)
        self.run_warmer(REQUEST_SENT + 55 * MIN, stop=REQUEST_SENT + 92 * MIN)
        warms = self.warm_times()
        self.assertEqual(len(warms), 2)
        self.assertGreaterEqual(warms[1], REQUEST_SENT + 90 * MIN - 1)
        self.assertLess(warms[1], REQUEST_SENT + 90.5 * MIN)

    def test_warms_on_while_the_registry_says_the_sessions_process_is_gone(self):
        finished = subprocess.run([sys.executable, "-c", "import os; print(os.getpid())"], capture_output=True,
                                  text=True).stdout.strip()
        registry = self.home.config / "sessions" / f"{finished}.json"
        registry.parent.mkdir()
        registry.write_text(json.dumps({"pid": int(finished), "sessionId": SESSION, "kind": "interactive"}))
        self.run_warmer(REQUEST_SENT + 49 * MIN, stop=REQUEST_SENT + 155 * MIN)
        self.assertEqual(len(self.home.calls()), 3, kw.log_lines(SESSION))  # minutes 50, 100, 150

    def test_the_fork_runs_the_sessions_own_claude_code_version_when_installed(self):
        versions = self.home.root / ".local" / "share" / "claude" / "versions"
        self.home.fake_claude(versions / "2.1.358")
        self.run_warmer(REQUEST_SENT + 49 * MIN, stop=REQUEST_SENT + 53 * MIN)
        self.assertEqual(len(self.home.calls(versions)), 1)
        self.assertEqual(self.home.calls(), [])

    def test_a_late_fork_that_rewrote_the_cache_goes_on(self):
        usage = self.home.bin / "usage.json"
        usage.write_text(json.dumps({"cache_read_input_tokens": 0, "cache_creation_input_tokens": 469470}))
        start = REQUEST_SENT + 75 * MIN  # the Mac slept past the cache's hour
        self.run_warmer(start, stop=start + 52 * MIN, actions=[(start + MIN, usage.unlink)])
        warms = [line for line in kw.log_lines(SESSION) if " warm: " in line]
        self.assertEqual(len(warms), 2, kw.log_lines(SESSION))
        self.assertTrue(warms[0].endswith(" warm: idle 75 min, read 0, wrote 469470"))
        self.assertFalse(any("turned off:" in line for line in kw.log_lines(SESSION)))

    def test_an_on_time_fork_that_missed_the_cache_turns_keep_warm_off(self):
        (self.home.bin / "usage.json").write_text(
            json.dumps({"cache_read_input_tokens": 0, "cache_creation_input_tokens": 342000}))
        self.run_warmer(REQUEST_SENT + 49 * MIN, stop=REQUEST_SENT + 3 * 60 * MIN)
        self.assertEqual(len(self.home.calls()), 1)
        self.assertIsNone(kw.load_state(SESSION))
        warm, off = kw.log_lines(SESSION)[-2:]
        self.assertTrue(warm.endswith(" warm: idle 50 min, read 0, wrote 342000"))
        self.assertTrue(off.endswith(" turned off: the warm-up came on time but missed the cache "
                                     "(read 0, wrote 342000)"))

    def test_failed_fork_is_logged_and_retried_a_minute_later(self):
        (self.home.bin / "fail").touch()
        self.run_warmer(REQUEST_SENT + 50 * MIN + 10, stop=REQUEST_SENT + 52.5 * MIN)
        lines = kw.log_lines(SESSION)
        self.assertEqual(self.warm_times(), [])
        failures = [line for line in lines if " warm failed: " in line]
        self.assertEqual(len(failures), 3, lines)
        self.assertTrue(failures[0].endswith(" warm failed: claude exited with 1: API Error: 529 overloaded"))
        self.assert_no_traces()

    def test_warm_ups_failing_for_15_minutes_turn_keep_warm_off(self):
        (self.home.bin / "fail").touch()
        self.run_warmer(REQUEST_SENT + 50 * MIN + 10, stop=REQUEST_SENT + 3 * 60 * MIN)
        lines = kw.log_lines(SESSION)
        self.assertEqual(len([line for line in lines if " warm failed: " in line]), 16, lines)  # minutes 0..15
        self.assertTrue(lines[-1].endswith(" turned off: warm-ups kept failing for 15 min: claude exited with 1: "
                                           "API Error: 529 overloaded"), lines[-1])
        self.assertIsNone(kw.load_state(SESSION))

    def test_a_failure_after_the_mac_slept_starts_a_new_run_of_15_minutes(self):
        (self.home.bin / "fail").touch()
        start = REQUEST_SENT + 50 * MIN + 10

        def mac_sleeps_3_hours():
            self.clock.now += 3 * 60 * MIN

        self.run_warmer(start, stop=start + 4 * 60 * MIN, actions=[(start + 10.5 * MIN, mac_sleeps_3_hours)])
        lines = kw.log_lines(SESSION)
        failures = [line for line in lines if " warm failed: " in line]
        self.assertEqual(len(failures), 11 + 16, lines)  # minutes 0..10, then minutes 0..15 after the wake
        self.assertTrue(lines[-1].endswith(" turned off: warm-ups kept failing for 15 min: claude exited with 1: "
                                           "API Error: 529 overloaded"), lines[-1])

    def test_a_warm_up_that_succeeds_starts_the_count_of_failures_again(self):
        fail = self.home.bin / "fail"
        fail.touch()
        start = REQUEST_SENT + 50 * MIN + 10
        success = start + 10 * MIN + 30
        self.run_warmer(start, stop=success + 64.5 * MIN,
                        actions=[(start + 10 * MIN + 30, fail.unlink), (success + MIN, fail.touch)])
        lines = kw.log_lines(SESSION)
        self.assertEqual(len(self.warm_times()), 1, lines)
        # 11 failures before the success, then over 13 minutes of failures again: more than 15 minutes in all
        self.assertGreaterEqual(len([line for line in lines if " warm failed: " in line]), 11 + 14, lines)
        self.assertFalse(any("turned off:" in line for line in lines), lines)


class OtherSessionKindsTest(unittest.TestCase):
    """The fork of a session started through the Agent SDK, and of a transcript with no request rows at all."""

    def fork_argv(self, request, versions=None):
        home = SessionHome(self, request=request)
        home.patch(self)
        if versions:
            home.fake_claude(home.root / ".local" / "share" / "claude" / "versions" / versions)
        fork.warm(SESSION, home.transcript)
        [call] = home.calls(home.root / ".local" / "share" / "claude" / "versions" if versions else None)
        return call["argv"]

    def test_an_sdk_session_forks_with_its_model_and_effort(self):
        argv = self.fork_argv("sdk")
        self.assertEqual(argv[argv.index("--model"):argv.index("--settings")],
                         ["--model", "claude-opus-5-5", "--effort", "medium"])

    def test_assistant_rows_only_fork_with_their_model_version_and_no_effort(self):
        argv = self.fork_argv("none", versions=ANSWER_VERSION)
        self.assertEqual(argv[argv.index("--model"):argv.index("--settings")], ["--model", ANSWER_MODEL])


class ClocksGoBackTest(WarmerCase):
    """New York, 1 Nov 2026: 01:00-02:00 local happens twice, and the log's local time reads as the first pass."""

    shift = datetime.fromisoformat("2026-11-01T05:20:00+00:00").timestamp() - REQUEST_SENT

    def setUp(self):
        self.addCleanup(time.tzset)  # cleanups run last-in first-out: this one after the TZ patch is undone
        self.enterContext(mock.patch.dict(os.environ, {"TZ": "America/New_York"}))
        time.tzset()
        super().setUp()

    def test_a_warm_in_the_repeated_hour_still_anchors_the_next_one(self):
        sent = REQUEST_SENT + self.shift
        self.run_warmer(sent + 49 * MIN, stop=sent + 103 * MIN)
        self.assertEqual(len(self.home.calls()), 2, kw.log_lines(SESSION))  # 06:10 UTC, then 07:00 UTC


if __name__ == "__main__":
    unittest.main()
