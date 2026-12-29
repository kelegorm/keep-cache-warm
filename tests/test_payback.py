"""Until when warming pays off: the price table, the horizon of the fixture session, the decision, the JSON contract.

The fixture session's last request went out at 13:29:37.776Z with model claude-opus-5-5; its newest reply carries
a context of 2 + 454 253 + 15 215 = 469 470 tokens in a one-hour cache.
"""

import json
import subprocess
import sys
import time
import unittest

from session_home import REQUEST_SENT, SCRIPTS, SESSION, SessionHome, kw

import keep_warm_payback as payback

KEYS = ["session", "model", "context", "cache_ttl", "idle_min", "last_request", "warm_price", "cold_price",
        "warm_ups", "horizon", "on_until"]


class PriceTableTest(unittest.TestCase):
    def test_cache_read_by_model(self):
        expected = {
            "claude-opus-5-5": 0.05, "claude-opus-5-6": 0.05, "claude-sonnet-5-5": 0.05,
            "claude-opus-5-5-20261101": 0.05, "claude-opus-5-5[1m]": 0.05,
            "claude-fable-5-2": 0.025, "claude-mythos-5-1": 0.025,
            "claude-fable-5": 0.1, "claude-mythos-5": 0.1, "claude-haiku-4-5": 0.1, "claude-opus-5-50": 0.1, None: 0.1,
        }
        self.assertEqual({model: payback.cache_read_price(model) for model in expected}, expected)


class HorizonTest(unittest.TestCase):
    def setUp(self):
        self.home = SessionHome(self)
        self.home.patch(self)

    def test_the_fixture_session(self):
        result = payback.report(SESSION, now=REQUEST_SENT + 60)
        self.assertEqual(result, {
            "session": SESSION, "model": "claude-opus-5-5", "context": 469470, "cache_ttl": "1h", "idle_min": 50,
            "last_request": "2026-10-29T13:29:37Z",
            "warm_price": 25890.5,  # 469 470 × 0.05 + 2 + 1 200 × 2 + 3 × 5
            "cold_price": 938940.0, "warm_ups": 36,  # ceil(938 940 / 25 890.5) − 1
            "horizon": "2026-10-30T19:30:00Z",  # 36 × 50 min after the last request, up to the minute
            "on_until": None})

    def test_written_is_the_median_of_the_sessions_warm_ups(self):
        for wrote in (1201, 995):
            kw.log(SESSION, f"warm: idle 50 min, read 469000, wrote {wrote}")
        self.assertEqual(payback.report(SESSION, now=REQUEST_SENT + 60)["warm_price"], 25686.5)


    def test_an_sdk_session_names_its_model(self):
        SessionHome(self, request="sdk").patch(self)
        result = payback.report(SESSION, now=REQUEST_SENT + 60)
        self.assertEqual((result["model"], result["warm_price"]), ("claude-opus-5-5", 25890.5))


class DecisionTest(unittest.TestCase):
    def test_reasons_and_until(self):
        now, horizon = 1_000_000_020, 1_000_036_020  # on the minute
        self.assertEqual(payback.decision(None, now, now + 600), {"warm": False, "why": "nothing-pays"})
        self.assertEqual(payback.decision(horizon, now, now), {"warm": False, "why": "wait-over"})
        self.assertEqual(payback.decision(now + 30, now, now + 600), {"warm": False, "why": "payback-over"})
        self.assertEqual(payback.decision(horizon, now, horizon + 1), {"warm": False, "why": "wait-longer"})
        self.assertEqual(payback.decision(horizon, now, now + 610), {"warm": True, "until": now + 660})


class JsonContractTest(unittest.TestCase):
    def test_payback_json_from_outside_the_session(self):
        home = SessionHome(self, shift=time.time() - 2 * 60 - REQUEST_SENT)
        env = home.env()
        env.pop("CLAUDE_CODE_SESSION_ID", None)
        run = subprocess.run([sys.executable, str(SCRIPTS / "keep_warm.py"), "payback", "--session", SESSION,
                              "--for", "3h", "--json"], env=env, capture_output=True, text=True, timeout=30)
        self.assertEqual(run.returncode, 0, run.stderr)
        result = json.loads(run.stdout)
        self.assertEqual(list(result), [*KEYS, "decision"])
        self.assertEqual(result["on_until"], None)
        self.assertEqual(result["decision"]["warm"], True)
        self.assertRegex(result["decision"]["until"], r"^\d{4}-\d\d-\d\dT\d\d:\d\d:00Z$")
        self.assertRegex(result["horizon"], r"^\d{4}-\d\d-\d\dT\d\d:\d\d:00Z$")


if __name__ == "__main__":
    unittest.main()
