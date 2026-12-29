"""Idle time counts from the session's last request to the model, not from the end of the turn.

The fixture is a real turn of a Claude Code 2.1.312 session with all conversation text removed:
the tool result, the main-thread "api-request" row (sent 13:29:37.776Z), the two assistant rows
of the answer that streamed until 13:33:40Z, and the stop_hook_summary row that closed the turn.
Claude Code's idle compaction fired 54 min after the request, at 14:23:37.8Z.
"""

import json
import sys
import tempfile
import unittest
from datetime import datetime, timedelta
from pathlib import Path

SCRIPTS = Path(__file__).resolve().parent.parent / "skills" / "keep-cache-warm" / "scripts"
FIXTURE = Path(__file__).resolve().parent / "fixtures" / "turn_2026-10-29.jsonl"
sys.path.insert(0, str(SCRIPTS))
import keep_warm_state as kw  # noqa: E402

REQUEST_SENT = datetime.fromisoformat("2026-10-29T13:29:37.776+00:00")
TOOL_RESULT = datetime.fromisoformat("2026-10-29T13:29:37.737+00:00")
TURN_ENDED = datetime.fromisoformat("2026-10-29T13:33:40.174+00:00")
COMPACTION = datetime.fromisoformat("2026-10-29T14:23:37.786+00:00")


class TempDirTest(unittest.TestCase):
    def setUp(self):
        self.dir = Path(self.enterContext(tempfile.TemporaryDirectory()))

    def write_rows(self, rows, name="transcript.jsonl"):
        path = self.dir / name
        path.write_text("".join(json.dumps(row) + "\n" for row in rows))
        return path


def fixture_rows():
    return [json.loads(line) for line in FIXTURE.read_text().splitlines()]


class LastMainRequestTest(TempDirTest):
    def test_anchor_is_the_api_request_row(self):
        anchor = kw.last_main_request(FIXTURE)
        self.assertEqual(anchor, REQUEST_SENT.timestamp())
        wake = datetime.fromtimestamp(anchor, REQUEST_SENT.tzinfo) + timedelta(minutes=kw.DEFAULT_IDLE_MIN)
        self.assertEqual(wake, datetime.fromisoformat("2026-10-29T14:19:37.776+00:00"))
        self.assertLess(wake, COMPACTION - timedelta(minutes=3))  # the 4-min answer no longer eats the margin
        self.assertLess(wake, TURN_ENDED + timedelta(minutes=kw.DEFAULT_IDLE_MIN))

    def test_older_transcript_falls_back_to_the_row_the_response_answered(self):
        rows = [row for row in fixture_rows() if row["type"] != "api-request"]
        self.assertEqual(kw.last_main_request(self.write_rows(rows)), TOOL_RESULT.timestamp())

    def test_newer_turn_without_api_request_row_wins_over_the_older_request(self):
        newer_prompt = "2026-10-29T15:02:11.500Z"
        rows = fixture_rows() + [
            {"type": "user", "timestamp": newer_prompt, "message": {"role": "user"}},
            {"type": "assistant", "timestamp": "2026-10-29T15:02:19.000Z", "message": {"role": "assistant"}},
        ]
        expected = datetime.fromisoformat(newer_prompt.replace("Z", "+00:00")).timestamp()
        self.assertEqual(kw.last_main_request(self.write_rows(rows)), expected)

    def test_subagent_requests_and_rows_are_ignored(self):
        rows = fixture_rows() + [
            {"type": "api-request", "timestamp": "2026-10-29T13:40:00.000Z", "querySource": "agent:custom"},
            {"type": "user", "timestamp": "2026-10-29T13:41:00.000Z", "isSidechain": True,
             "message": {"role": "user"}},
        ]
        self.assertEqual(kw.last_main_request(self.write_rows(rows)), REQUEST_SENT.timestamp())

    def test_nothing_usable_gives_none(self):
        self.assertIsNone(kw.last_main_request(self.dir / "missing.jsonl"))
        self.assertIsNone(kw.last_main_request(None))
        system_only = [row for row in fixture_rows() if row["type"] == "system"]
        self.assertIsNone(kw.last_main_request(self.write_rows(system_only)))


if __name__ == "__main__":
    unittest.main()
