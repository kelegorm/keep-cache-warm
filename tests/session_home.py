"""A temporary home and Claude config folder with one session, and a fake `claude` first on PATH.

The transcript is the real turn of tests/fixtures/turn_2026-10-29.jsonl (request sent 13:29:37.776Z),
its "api-request" row replaced by the trimmed real row of Claude Code 2.1.358 (model, effort, version), and the
launch folder put into its first row. `request` names another kind of session: "sdk" takes the trimmed real row
of a session started through the Agent SDK (querySource "sdk", effort medium); "none" drops the "api-request" row
and gives the assistant rows the model and version, as a transcript with no request rows has them. No Claude Code process runs the session: there is no process registry.
The fake `claude` records its argv, cwd and env next to itself, leaves the files of TRACES named by the fork's id,
and prints the trimmed real result of a fork (its ids invented), with the usage of `usage.json` beside it if any.
HOME is the temporary root, so the real Claude Code versions under ~/.local/share/claude are never found.
"""

import json
import os
import shutil
import sys
import tempfile
from datetime import datetime
from pathlib import Path
from unittest import mock

TESTS = Path(__file__).resolve().parent
SCRIPTS = TESTS.parent / "skills" / "keep-cache-warm" / "scripts"
FIXTURES = TESTS / "fixtures"
sys.path.insert(0, str(SCRIPTS))
import keep_warm_state as kw  # noqa: E402

SESSION = "3e4cdb48-5997-41ba-b119-308baacfa71c"
REQUEST_SENT = datetime.fromisoformat("2026-10-29T13:29:37.776+00:00").timestamp()

FAKE_CLAUDE = """#!{python}
import json, os, sys
from pathlib import Path
here = Path(__file__).resolve().parent
with open(here / "calls.jsonl", "a") as f:
    f.write(json.dumps({{"argv": sys.argv[1:], "cwd": os.getcwd(), "env": dict(os.environ)}}) + "\\n")
result = json.loads(Path({result!r}).read_text())
if (here / "usage.json").exists():
    result["usage"].update(json.loads((here / "usage.json").read_text()))
fork, config = result["session_id"], Path(os.environ["CLAUDE_CONFIG_DIR"])
for name in {traces}:
    path = config / name.format(id=fork)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("left by the fork")
if (here / "fail").exists():
    print("API Error: 529 overloaded", file=sys.stderr)
    print(json.dumps({{**result, "is_error": True, "result": "API Error: 529 overloaded"}}))
    sys.exit(1)
print(json.dumps(result))
"""
REQUEST_ROWS = {"cli": "api_request_row.json", "sdk": "api_request_sdk_row.json"}
ANSWER_MODEL, ANSWER_VERSION = "claude-sonnet-5-5", "2.1.358"  # of the assistant rows when there is no request row

# What a Claude Code version might still write for a fork despite --no-session-persistence.
TRACES = ("projects/-project/{id}.jsonl", "projects/-project/{id}/subagents/agent-1.jsonl",
          "session-env/{id}/hook-1.sh", "file-history/{id}/edit-1", "todos/{id}-agent-{id}.json")


def iso(epoch):
    return datetime.fromtimestamp(epoch).astimezone().isoformat()


class SessionHome:
    def __init__(self, test, shift=0.0, request="cli"):
        self.root = Path(tempfile.mkdtemp())
        test.addCleanup(shutil.rmtree, self.root, ignore_errors=True)
        self.config, self.launch, self.bin = self.root / "claude", self.root / "project", self.root / "bin"
        for folder in (self.launch, self.bin):
            folder.mkdir(parents=True)
        self.fake_claude(self.bin / "claude")
        self.transcript = self.config / "projects" / "-project" / f"{SESSION}.jsonl"
        self.transcript.parent.mkdir(parents=True)
        self.transcript.write_text("".join(json.dumps(row) + "\n" for row in self._rows(shift, request)))

    def fake_claude(self, path):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(FAKE_CLAUDE.format(python=sys.executable, result=str(FIXTURES / "fork_result.json"),
                                           traces=repr(TRACES)))
        path.chmod(0o755)
        return path

    def _rows(self, shift, kind):
        request = json.loads((FIXTURES / REQUEST_ROWS[kind]).read_text()) if kind in REQUEST_ROWS else None
        rows = []
        for row in (json.loads(line) for line in (FIXTURES / "turn_2026-10-29.jsonl").read_text().splitlines()):
            if row["type"] == "api-request":
                if request is None:
                    continue
                row = {**request, "timestamp": row["timestamp"]}
            elif request is None and row["type"] == "assistant":
                row = {**row, "version": ANSWER_VERSION, "message": {**row["message"], "model": ANSWER_MODEL}}
            moved = kw._epoch(row["timestamp"]) + shift
            rows.append({**row, "timestamp": iso(moved), "cwd": str(self.launch / "sub") if rows else str(self.launch)})
        return rows

    def append_turn(self, epoch):
        """A real turn of the session: the prompt, the main-thread request, the answer."""
        request = json.loads((FIXTURES / "api_request_row.json").read_text())
        rows = [{"type": "user", "timestamp": iso(epoch), "message": {"role": "user"}},
                {**request, "timestamp": iso(epoch + 0.05)},
                {"type": "assistant", "timestamp": iso(epoch + 9), "message": {"role": "assistant", "usage": {
                    "cache_creation": {"ephemeral_1h_input_tokens": 900, "ephemeral_5m_input_tokens": 0}}}}]
        with self.transcript.open("a") as f:
            f.write("".join(json.dumps(row) + "\n" for row in rows))

    def env(self):
        return {**os.environ, "CLAUDE_CONFIG_DIR": str(self.config), "HOME": str(self.root),
                "PATH": f"{self.bin}{os.pathsep}{os.environ.get('PATH', '')}"}

    def patch(self, test):
        """Point the plugin's code in this process at the temporary folder, as a session's Bash tool would run it."""
        test.enterContext(mock.patch.dict(os.environ, {**self.env(), "CLAUDE_CODE_SESSION_ID": SESSION,
                                                       "CLAUDE_PID": str(os.getpid()), "CLAUDECODE": "1"}))
        test.enterContext(mock.patch.object(kw, "CLAUDE_DIR", self.config))
        for name, sub in (("STATE_DIR", "keep-warm"), ("PROJECTS_DIR", "projects")):
            test.enterContext(mock.patch.object(kw, name, self.config / sub))

    def calls(self, folder=None):
        path = (folder or self.bin) / "calls.jsonl"
        return [json.loads(line) for line in path.read_text().splitlines()] if path.exists() else []
