"""Refresh a session's prompt cache with a headless fork of the session.

`claude -p --resume <sid> --fork-session --no-session-persistence` sends the session's whole context with
one tiny question: the request reads the cached prefix, which restarts the cache's lifetime, and the fork
leaves no transcript, no history line and no turn in the session itself.
"""

import json
import os
import shutil
import subprocess
from pathlib import Path

import keep_warm_state as kw

TIME_LIMIT_SEC = 180
PROMPT = "Reply with a single dot and nothing else."
SESSION_ENV = ("CLAUDE_CODE_SESSION_ID", "CLAUDE_PID", "CLAUDECODE")  # set when started from inside a session


class ForkFailed(Exception):
    """The fork did not run or did not answer; the message is a one-line reason."""


def warm(sid, transcript):
    """Run the fork of the session; return (tokens read from cache, tokens written to cache)."""
    model, effort = kw.last_main_params(transcript)
    if not model:
        raise ForkFailed("no main-thread api-request row with a model in the transcript")
    folder = kw.launch_folder(transcript)
    if not folder or not Path(folder).is_dir():
        raise ForkFailed("the session's launch folder is missing")  # --resume finds the session by it
    claude = find_claude()
    if not claude:
        raise ForkFailed("claude CLI not found on PATH or in ~/.local/bin")
    command = [claude, "-p", "--resume", sid, "--fork-session", "--no-session-persistence", "--model", model]
    if effort:
        command += ["--effort", effort]
    command += ["--settings", '{"disableAllHooks":true}', "--max-turns", "1", "--output-format", "json", PROMPT]
    env = {key: value for key, value in os.environ.items() if key not in SESSION_ENV}
    try:
        process = subprocess.Popen(command, cwd=folder, env=env, stdin=subprocess.DEVNULL,
                                   stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
    except OSError as error:
        raise ForkFailed(f"cannot run claude: {error}") from None
    try:
        out, err = process.communicate(timeout=TIME_LIMIT_SEC)
    except subprocess.TimeoutExpired:
        process.kill()
        process.communicate()
        raise ForkFailed(f"no answer in {TIME_LIMIT_SEC} s, the fork was killed") from None
    if process.returncode != 0:
        raise ForkFailed(f"claude exited with {process.returncode}: {_first_line(err or out)}")
    try:
        result = json.loads(out)
    except ValueError:
        raise ForkFailed(f"unreadable claude output: {_first_line(out)}") from None
    if not isinstance(result, dict) or result.get("is_error") is not False:
        text = result.get("result") if isinstance(result, dict) else out
        raise ForkFailed(f"claude reported an error: {_first_line(str(text))}")
    usage = result.get("usage") or {}
    return usage.get("cache_read_input_tokens") or 0, usage.get("cache_creation_input_tokens") or 0


def find_claude():
    found = shutil.which("claude")
    if found:
        return found
    fallback = Path.home() / ".local" / "bin" / "claude"  # the native installer's place, often not on a service's PATH
    return str(fallback) if os.access(fallback, os.X_OK) else None


def _first_line(text):
    lines = (text or "").strip().splitlines()
    return (lines[0] if lines else "no output")[:200]
