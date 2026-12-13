"""Keep-warm turned on after the turn ended still wakes the session, counting from the last request.

The real Stop hook runs in-process on a fake clock that starts when the fixture's turn ended
(13:33:40Z); its sleeps advance the clock, and scheduled actions (turn-on, turn-off, a newer
turn's stamp) happen between the hook's checks, the way the app or `keep_warm.py` would do them.
The fixture's request was sent at 13:29:37.776Z: with the default 50 idle minutes the wake-up is
due at 14:19:37.776Z, and the one-hour cache goes cold at 14:29:37.776Z.
"""

import io
import json
import os
import sys
import tempfile
import unittest
from datetime import datetime
from pathlib import Path
from unittest import mock

SCRIPTS = Path(__file__).resolve().parent.parent / "skills" / "keep-cache-warm" / "scripts"
FIXTURE = Path(__file__).resolve().parent / "fixtures" / "turn_2026-10-29.jsonl"
sys.path.insert(0, str(SCRIPTS))
import keep_warm_hook as hook  # noqa: E402
import keep_warm_state as kw  # noqa: E402

SESSION = "3e4cdb48-5997-41ba-b119-308baacfa71c"
TURN_ENDED = datetime.fromisoformat("2026-10-29T13:33:40.174+00:00")
WAKE_DUE = datetime.fromisoformat("2026-10-29T14:19:37.776+00:00")
CACHE_COLD = datetime.fromisoformat("2026-10-29T14:29:37.776+00:00")


def at(hhmm):
    return datetime.fromisoformat(f"2026-10-29T{hhmm}+00:00").timestamp()


class FakeClock:
    """time.time/time.sleep for the hook; actions run once the clock passes their moment."""

    def __init__(self, start):
        self.now = start
        self.actions = []
        self.slept = 0

    def time(self):
        return self.now

    def sleep(self, seconds):
        self.slept += 1
        self.now += seconds
        due = [action for action in self.actions if action[0] <= self.now]
        self.actions = [action for action in self.actions if action[0] > self.now]
        for _, act in sorted(due, key=lambda action: action[0]):
            act()


class LateTurnOnTest(unittest.TestCase):
    def setUp(self):
        self.dir = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(mock.patch.object(kw, "STATE_DIR", self.dir / "keep-warm"))
        self.enterContext(mock.patch.dict(os.environ, {"CLAUDE_PID": str(os.getpid())}))
        self.clock = FakeClock(TURN_ENDED.timestamp())
        self.enterContext(mock.patch.object(hook, "time", self.clock))
        self.awake_from = []
        self.enterContext(mock.patch.object(hook, "_keep_mac_awake", lambda: self.awake_from.append(self.clock.now)))
        self.transcript = FIXTURE

    def turn_on(self, idle_min=kw.DEFAULT_IDLE_MIN):
        kw.save_state(SESSION, {"until": at("23:00:00"), "idle_min": idle_min})

    def run_hook(self, **event):
        event = {"session_id": SESSION, "transcript_path": str(self.transcript), "hook_event_name": "Stop",
                 "stop_hook_active": False, **event}
        stderr = io.StringIO()
        with mock.patch.object(sys, "stdin", io.StringIO(json.dumps(event))), mock.patch.object(sys, "stderr", stderr):
            code = hook.main()
        return code, stderr.getvalue()

    def test_turned_on_after_the_turn_wakes_at_last_request_plus_idle_min(self):
        self.clock.actions.append((at("13:45:00"), self.turn_on))
        code, stderr = self.run_hook()
        self.assertEqual(code, 2, stderr)
        self.assertGreaterEqual(self.clock.now, WAKE_DUE.timestamp())
        self.assertLess(self.clock.now, WAKE_DUE.timestamp() + 10)
        self.assertIn("keep-cache-warm: session idle 50 min.", stderr)
        self.assertEqual(len(self.awake_from), 1)
        self.assertGreaterEqual(self.awake_from[0], at("13:45:00"))  # Mac kept awake only once on
        self.assertLess(self.awake_from[0], at("13:46:00"))

    def test_turned_on_past_idle_min_while_cache_alive_wakes_at_once(self):
        self.clock.actions.append((at("14:25:00"), self.turn_on))
        code, stderr = self.run_hook()
        self.assertEqual(code, 2, stderr)
        self.assertGreaterEqual(self.clock.now, at("14:25:00"))
        self.assertLess(self.clock.now, at("14:26:00"))

    def test_turned_on_after_cache_went_cold_does_not_wake(self):
        self.clock.actions.append((at("14:31:00"), self.turn_on))
        code, stderr = self.run_hook()
        self.assertEqual(code, 0, stderr)
        self.assertLess(self.clock.now, CACHE_COLD.timestamp() + 1)
        self.assertEqual(self.awake_from, [])
        self.assertLessEqual(self.clock.slept, 61)  # one check a minute, no busy loop

    def test_turned_off_during_the_wait_exits(self):
        self.clock.actions += [(at("13:45:00"), self.turn_on), (at("14:00:00"), lambda: kw.clear_state(SESSION))]
        code, stderr = self.run_hook()
        self.assertEqual(code, 0, stderr)
        self.assertLess(self.clock.now, at("14:02:00"))

    def assert_newer_stamp_ends_the_wait(self, moment):
        self.clock.actions.append((moment, lambda: kw.write_stamp(SESSION, "1-newer")))
        code, stderr = self.run_hook()
        self.assertEqual(code, 0, stderr)
        self.assertLess(self.clock.now, moment + 61)

    def test_newer_turn_supersedes_the_hook_waiting_for_a_turn_on(self):
        self.assert_newer_stamp_ends_the_wait(at("13:40:00"))

    def test_newer_turn_supersedes_the_hook_waiting_to_wake(self):
        self.clock.actions.append((at("13:45:00"), self.turn_on))
        self.assert_newer_stamp_ends_the_wait(at("14:10:00"))

    def test_five_minute_cache_while_off_exits_at_once(self):
        rows = [json.loads(line) for line in FIXTURE.read_text().splitlines()]
        for row in rows:
            created = (row.get("message") or {}).get("usage", {}).get("cache_creation")
            if created:
                created["ephemeral_5m_input_tokens"], created["ephemeral_1h_input_tokens"] = 15215, 0
        self.transcript = self.dir / "five_minute.jsonl"
        self.transcript.write_text("".join(json.dumps(row) + "\n" for row in rows))
        self.clock.actions.append((at("13:35:00"), self.turn_on))
        code, _ = self.run_hook()
        self.assertEqual(code, 0)
        self.assertEqual(self.clock.slept, 0)

    def test_subagent_turn_is_ignored(self):
        self.turn_on()
        code, _ = self.run_hook(agent_id="a1b2c3")
        self.assertEqual(code, 0)
        self.assertEqual(self.clock.slept, 0)
        self.assertIsNone(kw.read_stamp(SESSION))


if __name__ == "__main__":
    unittest.main()
