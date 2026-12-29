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
WARM_MARK = " warm: "
FROM_OUTSIDE = " (from outside)"  # marks a change made for this session by someone else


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


def log(sid, message, at=None):
    """Append a line stamped with local time: now, or the epoch seconds `at`."""
    moment = datetime.now() if at is None else datetime.fromtimestamp(at)
    STATE_DIR.mkdir(parents=True, exist_ok=True)
    with _path(sid, ".log").open("a") as f:
        f.write(f"{moment:%Y-%m-%d %H:%M:%S} {message}\n")


def told_path(sid):
    """Byte offset in the session's log up to which the notice hook has told the session."""
    return _path(sid, ".told")


def log_end(data):
    """Offset past the log's last complete line: a line still being written is read next time."""
    return data.rfind(b"\n") + 1


def mark_told(sid):
    """Move the told point to the log's end: what the session did itself is not told back."""
    try:
        data = _path(sid, ".log").read_bytes()
    except OSError:
        return
    told_path(sid).write_text(str(log_end(data)))


def log_lines(sid):
    try:
        return _path(sid, ".log").read_text().splitlines()
    except OSError:
        return []


def last_warm(sid):
    """Epoch seconds of the latest successful warm-up in the session's log, or None."""
    latest = None
    for line in log_lines(sid):
        if WARM_MARK not in line:
            continue
        try:
            moment = datetime.strptime(line[:19], "%Y-%m-%d %H:%M:%S").timestamp()
        except ValueError:
            continue
        latest = moment if latest is None else max(latest, moment)
    return latest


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


MAIN_SOURCES = ("repl_main_thread", "sdk")  # querySource of a main-thread request: the CLI's REPL, the Agent SDK


def _main_request(row):
    return row.get("type") == "api-request" and row.get("querySource") in MAIN_SOURCES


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
    of the answer. Claude Code writes an "api-request" row (querySource "repl_main_thread", or "sdk" in a
    session of the Agent SDK) as it sends each main-thread request. The other witness is the main-chain user
    row the latest response answered: the prompt or tool result written just before the request went out.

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
        if request is None and _main_request(row):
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


def last_main_params(transcript):
    """(model, effort, Claude Code version) of the main thread's latest request, from its "api-request" row.

    Without any such row, the model and version of the newest main-chain assistant row, with no effort;
    (None, None, None) without either. A fork that asks with another model, or through another Claude Code that
    builds the request otherwise, misses the session's cache and writes it all again.
    """
    answer = None
    for row in _tail_rows(transcript) or ():
        if _main_request(row):
            params = row.get("params") or {}
            return params.get("model"), (params.get("output_config") or {}).get("effort"), row.get("version")
        message = row.get("message")
        if answer is None and row.get("type") == "assistant" and not row.get("isSidechain") \
                and isinstance(message, dict) and message.get("model") and message["model"] != "<synthetic>":
            answer = (message["model"], None, row.get("version"))
    return answer or (None, None, None)


def launch_folder(transcript):
    """The folder the session was started in: `cwd` of the first row that has one (later rows follow a `cd`)."""
    try:
        with open(transcript, "rb") as f:
            for raw in f:
                try:
                    row = json.loads(raw)
                except ValueError:
                    continue
                if isinstance(row, dict) and isinstance(row.get("cwd"), str):
                    return row["cwd"]
    except (OSError, TypeError):
        pass
    return None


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
