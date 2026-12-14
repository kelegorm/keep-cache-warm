---
name: keep-cache-warm
description: Keeps the prompt cache of the current Claude Code session warm while it waits — after ~50 idle minutes a hook briefly wakes the session, so the cache lives on until a set deadline. Use when you launch a Workflow, a background agent or a long command and will wait for its result, possibly over an hour; when the user asks, in any language, to keep the cache warm until some time or for some hours, or not to let it go cold; when a wake-up message starting with "keep-cache-warm:" arrives.
---

# Keep the session cache warm

The main session's prompt cache lives 1 hour after the last request (on a subscription; 5 minutes on an API key).
Once it goes cold, the next turn writes the whole context again — 20 to 80 times the cost of reading it from cache,
depending on the model.
Keep-warm stops that: a Stop hook of this plugin (`scripts/keep_warm_hook.py`, registered with `asyncRewake`)
waits in the background after every turn; once `idle-min` minutes have passed since the session's last request
to the model (not since the turn ended), it wakes the session. The wake-up is one short model turn that reads the whole context from cache, and the one-hour countdown
starts over. The hook runs in every session; while keep-warm is off there, it only waits for a turn-on as long as
the cache may still be alive, so keep-warm turned on later still wakes the session counting from the last request
(at once, if `idle-min` has already passed). Turned on once the cache is cold, it starts from the next turn.

## Turn on, turn off, check

```bash
K="${CLAUDE_PLUGIN_ROOT}/skills/keep-cache-warm/scripts/keep_warm.py"
python3 "$K" on --until "2026-10-09 12:00"   # until an exact time (give the date when the user means tomorrow)
python3 "$K" on --until 12:00                # until the next 12:00
python3 "$K" on --for 3h                     # for 3 hours
python3 "$K" on                              # no deadline given: for 12 hours
python3 "$K" on --for 3h --idle-min 45       # wake after 45 idle minutes (default 50)
python3 "$K" off
python3 "$K" status                          # deadline, cache TTL, context size, whether the hook waits, wake-ups so far
```

The script takes the session from `CLAUDE_CODE_SESSION_ID`: turning it on affects only the session it runs in.
At the deadline keep-warm turns itself off.

To move the deadline, earlier or later, run `on` again with the new one: it replaces the old deadline, and the
waiting hook picks it up. The wake-up threshold stays as it was unless you pass `--idle-min`. To extend it by some
time, such as two more hours, take the current deadline from `status` and pass the new one with `--until`.

After `on`, tell the user until when keep-warm is on and after how many idle minutes it wakes the session —
the script's output has both, and the previous deadline when you moved it; if it warns about something, such as
a 5-minute cache, tell them that too. Say it in the user's language and in your own words.

## When to turn it on and off

- You started work whose result you will wait for (a Workflow, a background agent, a long build), and the wait
  may run past ~45 minutes — turn it on for the expected time plus a margin. Once the result is in and you have
  reported it, turn it off (`off`), unless the user set the deadline.
- The user named a deadline (until noon tomorrow, while they sleep) — turn it on exactly until then and do not
  turn it off yourself.
- The user asks to move the deadline — run `on` again with the new one; from then on it is the user's deadline.
- The user asks to stop keeping the cache warm — turn it off.

## When keep-warm wakes you

A Stop hook message arrives that starts with `keep-cache-warm:`. It is not the user speaking and not an error:
its only purpose is to refresh the cache. End the turn with the shortest reply you can — no tools, no summary,
no thinking out loud. Everything else (waiting for results, reporting) goes on as if the wake-up never happened.

## What it costs and when it is useless

- One wake-up ≈ reading the whole context from cache, against writing it again once cold (2× the input price for
  the one-hour cache). The cache-read price differs by model — 0.1× the input price on most, less on some (see the
  pricing page) — so one cold restart pays for about 20 to 80 wake-ups: from about 16 hours of keep-warm to more
  than two days. The default 12 hours costs less than one cold restart on every model. On a machine
  with continuity, `continuity session warm-payback` counts the payback for this session from its context and model.
- With a 5-minute cache (API key, or over the subscription limit) the 50-minute threshold is useless, and the hook
  skips such sessions by itself. Only `--idle-min 4.5` can hold a 5-minute cache: about 13 wake-ups an hour,
  which already costs more than one cold restart (a 5-minute cache write is 1.25× the input price).
- Claude Code has its own idle compaction (context of 200k+, ~54 idle minutes, one-hour cache): while keep-warm
  wakes the session at minute 50, it never fires and the context stays whole.
- A sleeping computer cannot wake the session in time. On macOS, while keep-warm waits, the hook keeps the Mac
  from idle sleep (`caffeinate -i`; the display can still sleep); `status` shows whether it holds it now. Closing
  the lid still puts the Mac to sleep, and the cache goes cold. On other systems sleep is not managed.

Keep-warm files: `~/.claude/keep-warm/<session id>.json` (deadline and threshold) and `.log` (turn-ons and
wake-ups); under `$CLAUDE_CONFIG_DIR` instead of `~/.claude` when that is set.
