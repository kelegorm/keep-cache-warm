"""Refresh a session's prompt cache with a headless fork of the session.

`claude -p --resume <sid> --fork-session --no-session-persistence` sends the session's whole context with
one tiny question: the request reads the cached prefix, which restarts the cache's lifetime, and the fork
leaves no transcript, no history line and no turn in the session itself. What a Claude Code version might
still write under the fork's own id is removed after each fork.
"""

import json
import os
import re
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
    model, effort, version = kw.last_main_params(transcript)
    if not model:
        raise ForkFailed("no main-thread api-request or assistant row with a model in the transcript")
    folder = kw.launch_folder(transcript)
    if not folder or not Path(folder).is_dir():
        raise ForkFailed("the session's launch folder is missing")  # --resume finds the session by it
    claude = find_claude(version)
    if not claude:
        raise ForkFailed("claude CLI not found on PATH or in ~/.local/bin")
    command = [claude, "-p", "--resume", sid, "--fork-session", "--no-session-persistence", "--model", model]
    if effort:
        command += ["--effort", effort]
    command += ["--settings", '{"disableAllHooks":true}', "--max-turns", "1", "--output-format", "json", PROMPT]
    env = {key: value for key, value in os.environ.items() if key not in SESSION_ENV}
    env["CLAUDE_CODE_DISABLE_AUTO_MEMORY"] = "1"  # a changed MEMORY.md would be re-sent whole on every resume and written to the cache
    try:
        process = subprocess.Popen(command, cwd=folder, env=env, stdin=subprocess.DEVNULL,
                                   stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
    except OSError as error:
        raise ForkFailed(f"cannot run claude: {error}") from None
    try:
        out, err = process.communicate(timeout=TIME_LIMIT_SEC)
    except subprocess.TimeoutExpired:
        process.kill()
        out, _ = process.communicate()
        remove_traces(_parse(out), sid)
        raise ForkFailed(f"no answer in {TIME_LIMIT_SEC} s, the fork was killed") from None
    result = _parse(out)
    remove_traces(result, sid)
    if process.returncode != 0:
        raise ForkFailed(f"claude exited with {process.returncode}: {_first_line(err or out)}")
    if result is None:
        raise ForkFailed(f"unreadable claude output: {_first_line(out)}")
    if result.get("is_error") is not False:
        raise ForkFailed(f"claude reported an error: {_first_line(str(result.get('result')))}")
    usage = result.get("usage") or {}
    return usage.get("cache_read_input_tokens") or 0, usage.get("cache_creation_input_tokens") or 0


def remove_traces(result, sid):
    """Remove whatever a Claude Code version may still write for the fork despite --no-session-persistence.

    Only paths named by the fork's own id; never the forked session's, should a version report that one.
    """
    fork_id = result.get("session_id") if result else None
    if not kw.valid_session_id(fork_id) or fork_id == sid:
        return
    projects = kw.CLAUDE_DIR / "projects"
    paths = [*projects.glob(f"*/{fork_id}.jsonl"), *projects.glob(f"*/{fork_id}"),
             kw.CLAUDE_DIR / "session-env" / fork_id, kw.CLAUDE_DIR / "file-history" / fork_id,
             *(kw.CLAUDE_DIR / "todos").glob(f"{fork_id}*")]
    for path in paths:
        try:
            if path.is_dir() and not path.is_symlink():
                shutil.rmtree(path)
            else:
                path.unlink(missing_ok=True)
        except OSError:
            pass  # a leftover is not worth failing a warm-up that already happened


def find_claude(version=None):
    """The session's own Claude Code version when it is installed natively, else `claude` from PATH or ~/.local/bin."""
    if isinstance(version, str) and re.fullmatch(r"[0-9A-Za-z][0-9A-Za-z.+_-]*", version):
        own = Path.home() / ".local" / "share" / "claude" / "versions" / version  # the native install keeps each version
        if own.is_file() and os.access(own, os.X_OK):
            return str(own)
    found = shutil.which("claude")
    if found:
        return found
    fallback = Path.home() / ".local" / "bin" / "claude"  # the native installer's place, often not on a service's PATH
    return str(fallback) if os.access(fallback, os.X_OK) else None


def _parse(out):
    """The fork's JSON result as a dict, or None."""
    try:
        result = json.loads(out or "")
    except ValueError:
        return None
    return result if isinstance(result, dict) else None


def _first_line(text):
    lines = (text or "").strip().splitlines()
    return (lines[0] if lines else "no output")[:200]
