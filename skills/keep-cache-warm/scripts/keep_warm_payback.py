"""How long keep-warm pays off for a session, and whether to warm it for a wait of a known length.

Warm-ups pay off while all of them together cost less than one write of the whole context anew, which is what
the turn that finds the cache cold pays. A warm-up reads the context from cache and writes a little of its own;
a write anew pays the one-hour write price for every token. All prices are in prices of the model's input token.
"""

import math
import re
import statistics
from datetime import datetime, timezone

import keep_warm_state as kw

# The Claude API pricing page (https://platform.claude.com/docs/en/about-claude/pricing), read 2026-12-29, as
# multiples of the model's input price. A change of prices, or a new model, is an edit here and nowhere else.
CACHE_WRITE_1H = 2
OUTPUT = 5
STANDARD_READ = 0.1  # "all other models" of the page, and a model this table does not know
CACHE_READ = {
    "claude-opus-5-6": 0.05,
    "claude-opus-5-5": 0.05,
    "claude-sonnet-5-6": 0.05,
    "claude-sonnet-5-5": 0.05,
    "claude-fable-5-2": 0.025,
    "claude-mythos-5-2": 0.025,
    "claude-fable-5-1": 0.025,
    "claude-mythos-5-1": 0.025,
}

# One warm-up beyond reading the context; written: two live forks on 2026-12-29 wrote 1 201 and 995 tokens.
WARM_INPUT = 2
WARM_OUTPUT = 3
WARM_WRITTEN = 1200
MINUTE = 60


def cache_read_price(model):
    """The cache read multiple of a model; a name answers for its dated or suffixed forms, never a longer number."""
    name = (model or "").strip()
    for known, price in CACHE_READ.items():
        if name == known or (name.startswith(known) and not name[len(known)].isalnum()):
            return price
    return STANDARD_READ


def prices(context, model, written=WARM_WRITTEN):
    """(one warm-up, the cache going cold) in prices of the model's input token."""
    warm = context * cache_read_price(model) + WARM_INPUT + written * CACHE_WRITE_1H + WARM_OUTPUT * OUTPUT
    return warm, context * CACHE_WRITE_1H


def warm_ups_that_pay(warm, cold):
    """Warm-ups that together still cost less than going cold: strictly less, so equal no longer pays."""
    return max(0, math.ceil(cold / warm) - 1)


def horizon(last_request, ttl, warm_ups, idle_min):
    """Until when warming pays off, epoch seconds on the minute; None when nothing pays."""
    if last_request is None or ttl == "5m" or not warm_ups or not idle_min > 0:
        return None
    return on_the_minute(last_request + warm_ups * idle_min * MINUTE)


def decision(horizon_at, now, wait):
    """Whether to warm until `wait` (epoch seconds): {"warm": True, "until": t} or {"warm": False, "why": reason}.

    nothing-pays — no horizon; wait-over — the wait is not after now; payback-over — the horizon is past or under a
    minute ahead (a deadline must be in the future); wait-longer — the session is needed after the horizon, and
    going cold at once is cheaper than warming and going cold all the same.
    """
    if horizon_at is None:
        return {"warm": False, "why": "nothing-pays"}
    if wait is not None and wait <= now:
        return {"warm": False, "why": "wait-over"}
    if horizon_at <= now + MINUTE:
        return {"warm": False, "why": "payback-over"}
    if wait is None:
        return {"warm": True, "until": horizon_at}
    return {"warm": True, "until": on_the_minute(wait)} if wait <= horizon_at else {"warm": False, "why": "wait-longer"}


def on_the_minute(seconds):
    return math.ceil(seconds / MINUTE) * MINUTE


def written_per_warm_up(sid):
    """The median tokens written by this session's warm-ups, or the default without any."""
    wrote = [int(m.group(1)) for line in kw.log_lines(sid) if kw.WARM_MARK in line
             for m in [re.search(r"wrote (\d+)", line)] if m]
    return statistics.median(wrote) if wrote else WARM_WRITTEN


def report(sid, now, wait=None):
    """The payback of a session as the dict `keep_warm.py payback --json` prints; `decision` only with a wait."""
    transcript = kw.find_transcript(sid)
    _, ttl, context = kw.last_main_turn(transcript)
    model = kw.last_main_params(transcript)[0]
    last_request = kw.last_main_request(transcript)
    state = kw.load_state(sid)
    if state and state.get("until", 0) <= now:
        state = None
    idle_min = state["idle_min"] if state else kw.DEFAULT_IDLE_MIN
    warm = cold = warm_ups = None
    if context:
        warm, cold = prices(context, model, written_per_warm_up(sid))
        warm_ups = warm_ups_that_pay(warm, cold)
    horizon_at = horizon(last_request, ttl, warm_ups, idle_min)
    result = {
        "session": sid, "model": model, "context": context, "cache_ttl": ttl,
        "idle_min": int(idle_min) if float(idle_min).is_integer() else idle_min,
        "last_request": iso_utc(last_request),
        "warm_price": None if warm is None else round(float(warm), 2),
        "cold_price": None if cold is None else round(float(cold), 2),
        "warm_ups": warm_ups, "horizon": iso_utc(horizon_at),
        "on_until": iso_utc(state["until"]) if state else None,
    }
    if wait is not None:
        choice = decision(horizon_at, now, wait)
        result["decision"] = {**choice, "until": iso_utc(choice["until"])} if choice["warm"] else choice
    return result


def iso_utc(epoch):
    return None if epoch is None else datetime.fromtimestamp(epoch, timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
