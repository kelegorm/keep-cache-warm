"""Shared pieces of keep-cache-warm: per-session settings, log, transcript facts, deadlines, process checks."""

import json
import os
import re
import subprocess
from datetime import datetime, timedelta
from pathlib import Path

CLAUDE_DIR = Path(os.environ.get("CLAUDE_CONFIG_DIR") or Path.home() / ".claude")
STATE_DIR = CLAUDE_DIR / "keep-warm"  # this plugin's own folder: only its files live here
PROJECTS_DIR = CLAUDE_DIR / "projects"
DEFAULT_IDLE_MIN = 50
DEFAULT_FOR = "12h"
TAIL_BYTES = 4 * 1024 * 1024


def valid_session_id(sid):
    """Whether sid is safe as a file name: letters, digits, '-' and '_' (Claude Code ids are UUIDs)."""
    return isinstance(sid, str) and re.fullmatch(r"[A-Za-z0-9_-]+", sid) is not None


def _path(sid, suffix):
    return STATE_DIR / f"{sid}{suffix}"


def load_state(sid):
    try:
        return json.loads(_path(sid, ".json").read_text())
    except (OSError, ValueError):
        return None


def save_state(sid, state):
    STATE_DIR.mkdir(parents=True, exist_ok=True)
    tmp = _path(sid, ".json.tmp")
    tmp.write_text(json.dumps(state))
    tmp.replace(_path(sid, ".json"))


def clear_state(sid):
    _path(sid, ".json").unlink(missing_ok=True)


def clear_stamp(sid):
    _path(sid, ".stamp").unlink(missing_ok=True)


def write_stamp(sid, stamp):
    STATE_DIR.mkdir(parents=True, exist_ok=True)
    _path(sid, ".stamp").write_text(stamp)


def read_stamp(sid):
    try:
        return _path(sid, ".stamp").read_text()
    except OSError:
        return None


def pid_alive(pid):
    """Whether a process with this pid is running, on any OS."""
    if os.name == "nt":  # there os.kill(pid, 0) sends Ctrl+C instead of checking
        rows = subprocess.run(["tasklist", "/FI", f"PID eq {pid}", "/FO", "CSV", "/NH"], capture_output=True).stdout
        return f'"{pid}"'.encode() in rows
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except OSError:
        pass  # exists, but not ours to signal
    return True


def log(sid, message):
    STATE_DIR.mkdir(parents=True, exist_ok=True)
    with _path(sid, ".log").open("a") as f:
        f.write(f"{datetime.now():%Y-%m-%d %H:%M:%S} {message}\n")


def log_lines(sid):
    try:
        return _path(sid, ".log").read_text().splitlines()
    except OSError:
        return []


def find_transcript(sid):
    hits = sorted(PROJECTS_DIR.glob(f"*/{sid}.jsonl"))
    return hits[0] if hits else None


def _tail_rows(transcript):
    """Rows of the transcript's last TAIL_BYTES, newest first; None when it cannot be read."""
    try:
        with open(transcript, "rb") as f:
            size = f.seek(0, 2)
            f.seek(max(0, size - TAIL_BYTES))
            lines = f.read().splitlines()
    except (OSError, TypeError):
        return None
    rows = []
    for raw in reversed(lines):
        try:
            row = json.loads(raw)
        except ValueError:
            continue
        if isinstance(row, dict):
            rows.append(row)
    return rows


def last_main_turn(transcript):
    """Facts about the main agent's latest API response.

    Returns (epoch seconds of that response or None, cache TTL "1h"/"5m"/None,
    context size in tokens or None). Subagent (sidechain) rows are skipped.
    """
    rows = _tail_rows(transcript)
    if rows is None:
        return None, None, None
    ts = ttl = context = None
    for row in rows:
        message = row.get("message")
        if row.get("type") != "assistant" or row.get("isSidechain") or not isinstance(message, dict):
            continue
        usage = message.get("usage") or {}
        if ts is None:
            ts = _epoch(row.get("timestamp"))
            context = sum(usage.get(k) or 0 for k in (
                "input_tokens", "cache_read_input_tokens", "cache_creation_input_tokens")) or None
        created = usage.get("cache_creation") or {}
        if created.get("ephemeral_1h_input_tokens"):
            ttl = "1h"
        elif created.get("ephemeral_5m_input_tokens"):
            ttl = "5m"
        if ts is not None and ttl is not None:
            break
    return ts, ttl, context


def last_main_request(transcript):
    """Epoch seconds when the main agent's latest request to the model was sent, or None.

    The prompt cache, and Claude Code's idle compaction, count from that moment, not from the end
    of the answer. Claude Code writes an "api-request" row (querySource "repl_main_thread") as it
    sends each main-thread request. The other witness is the main-chain user row the latest
    response answered: the prompt or tool result written just before the request went out.

    Both are lower bounds of the send time, so the later of the two wins. That keeps the anchor
    on the latest turn when its request has no "api-request" row (older Claude Code, or a request
    logged under another querySource) and the newest such row belongs to an older turn. With one
    witness only, it is the anchor; with neither, None.
    """
    request = None
    answered = None
    seen_reply = False
    for row in _tail_rows(transcript) or ():
        kind = row.get("type")
        if request is None and kind == "api-request" and row.get("querySource") == "repl_main_thread":
            request = _epoch(row.get("timestamp"))
        if answered is not None or row.get("isSidechain"):
            continue
        message = row.get("message")
        role = message.get("role") if isinstance(message, dict) else None
        if kind == "assistant" and role == "assistant":
            seen_reply = True
        elif seen_reply and kind == "user" and role == "user":
            answered = _epoch(row.get("timestamp"))
        if request is not None and answered is not None:
            break
    found = [stamp for stamp in (request, answered) if stamp is not None]
    return max(found) if found else None


def _epoch(stamp):
    try:
        return datetime.fromisoformat(stamp.replace("Z", "+00:00")).timestamp()
    except (AttributeError, ValueError):
        return None


def parse_deadline(until=None, duration=None, now=None):
    """Deadline from "HH:MM" (next such time), "YYYY-MM-DD HH:MM", or a span like "3h"/"90m"."""
    now = now or datetime.now()
    if until:
        text = until.strip().replace("T", " ")
        try:
            return datetime.strptime(text, "%Y-%m-%d %H:%M")
        except ValueError:
            pass
        moment = datetime.strptime(text, "%H:%M").time()
        deadline = datetime.combine(now.date(), moment)
        return deadline if deadline > now else deadline + timedelta(days=1)
    match = re.fullmatch(r"\s*(\d+(?:\.\d+)?)\s*([hm])\s*", duration or DEFAULT_FOR)
    if not match:
        raise ValueError(f"bad duration {duration!r} (examples: 3h, 90m)")
    amount, unit = float(match.group(1)), match.group(2)
    return now + (timedelta(hours=amount) if unit == "h" else timedelta(minutes=amount))
