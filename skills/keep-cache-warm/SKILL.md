---
name: keep-cache-warm
description: Keeps the prompt cache of the current Claude Code session warm while it waits — after ~50 idle minutes a background fork of the session reads the cache, so it lives on until a set deadline, with no turns in the session. Use when you launch a Workflow, a background agent or a long command and will wait for its result, possibly over an hour; when the user asks, in any language, to keep the cache warm until some time or for some hours, or not to let it go cold.
---

# Keep the session cache warm

The main session's prompt cache lives 1 hour after the last request (on a subscription; 5 minutes on an API key).
Once it goes cold, the next turn writes the whole context again, at many times the cost of reading it from cache.
Keep-warm stops that: `on` starts a background warmer (`scripts/keep_warm_warmer.py`). Once `idle-min` minutes
have passed since the session's last request to the model or its last warm-up, whichever is later, the warmer runs
a headless fork of the session (`claude -p --resume … --fork-session --no-session-persistence`, the session's own
model) that reads the whole context from cache, and the one-hour countdown starts over. The session gets no turn
and sees nothing. Turned on when `idle-min` has already passed, it warms at once. It warms until the deadline or
`off`, whether or not the session's process still runs.

## Turn on, turn off, check

```bash
K="${CLAUDE_PLUGIN_ROOT}/skills/keep-cache-warm/scripts/keep_warm.py"
python3 "$K" on --until "2026-10-09 12:00"   # until an exact time (give the date when the user means tomorrow)
python3 "$K" on --until 12:00                # until the next 12:00
python3 "$K" on --for 3h                     # for 3 hours
python3 "$K" on --for 3h --idle-min 45       # refresh after 45 idle minutes (default 50)
python3 "$K" off
python3 "$K" status                          # deadline, cache TTL, context size, whether the warmer runs, warm-ups so far
python3 "$K" payback [--at 18:00 | --for 3h] # until when warming pays off; with the wait, whether to warm
```

The script takes the session from `CLAUDE_CODE_SESSION_ID`: turning it on affects only the session it runs in.
At the deadline keep-warm turns itself off.

To move the deadline, earlier or later, run `on` again with the new one: it replaces the old deadline, and the
warmer picks it up. The idle threshold stays as it was unless you pass `--idle-min`. To extend it by some
time, such as two more hours, take the current deadline from `status` and pass the new one with `--until`.

After `on`, tell the user until when keep-warm is on and, as a reference, until when it pays off — the script's
output has both, and the previous deadline when you moved it; if it warns about something, such as a 5-minute
cache, tell them that too. Say it in the user's language and in your own words.

## The deadline

- The user names a deadline — take it as is.
- The user names none — use the one they asked for before: keep it in your memory, and when they correct it in
  words, remember the correction. With nothing asked before, pick the expected wait plus a margin.
- Never take the payback horizon as the default: warming for days for a person who does not come back is money
  thrown away. It is a reference to tell the user, not a deadline.

## When keep-warm changes without you

It can be turned off, or its deadline moved, by someone outside this session or by itself (the deadline came, or
a warm-up missed the cache). Then a line starting with `keep-cache-warm:` arrives with the user's next message.
Tell the user in one short line, in their language, and from then on do not say the cache is kept warm when it
is not.

## When to turn it on and off

- You started work whose result you will wait for (a Workflow, a background agent, a long build), and the wait
  may run past ~45 minutes — turn it on for the expected time plus a margin. Once the result is in and you have
  reported it, turn it off (`off`), unless the user set the deadline.
- The user named a deadline (until noon tomorrow, while they sleep) — turn it on exactly until then and do not
  turn it off yourself.
- The user asks to move the deadline — run `on` again with the new one; from then on it is the user's deadline.
- The user asks to stop keeping the cache warm — turn it off.

## What it costs and when it is useless

- How long keep-warm pays off for this session: run `payback` — with `--at TIME` or `--for DURATION` when you
  know how long the wait is — and take its answer. Do not count it yourself.
- With a 5-minute cache (API key, or over the subscription limit) the 50-minute threshold is useless, and
  keep-warm turns itself off in such sessions. Only `--idle-min 4.5` can hold a 5-minute cache: about 13 warm-ups an hour,
  which already costs more than one cold restart (a 5-minute cache write is 1.25× the input price).
- Claude Code has its own idle compaction (context of 200k+, ~54 idle minutes, one-hour cache): while keep-warm
  refreshes the cache at minute 50, it never fires and the context stays whole.
- A sleeping computer cannot refresh the cache in time. On macOS, while the warmer runs, it keeps the Mac
  from idle sleep (`caffeinate -i`; the display can still sleep); `status` shows whether it holds it now. Closing
  the lid still puts the Mac to sleep, and the cache goes cold. On other systems sleep is not managed.

Keep-warm files: `~/.claude/keep-warm/<session id>.json` (deadline and threshold) and `.log` (turn-ons and
warm-ups); under `$CLAUDE_CONFIG_DIR` instead of `~/.claude` when that is set.
