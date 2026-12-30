# keep-cache-warm

A Claude Code plugin that keeps the prompt cache of a waiting session warm.

Claude Code caches the conversation of a session for one hour after the last request (on a subscription plan).
When a session waits longer than that — for a Workflow, a background agent, a long build, or just for you to come
back — the cache expires, and the next turn writes the whole context again at many times the cost of reading
it from cache. On a large context that is hundreds of thousands of tokens at once.

Shortly before the cache expires, this plugin runs a headless fork of the idle session in the background: one
tiny request that reads the whole context from cache, so the one-hour countdown starts over. The session itself
gets no turn and shows nothing. It goes on until a deadline you set, then turns itself off.

## Install

```
/plugin marketplace add kelegorm/keep-cache-warm
/plugin install keep-cache-warm@keep-cache-warm
```

Start a new session (or run `/reload-plugins`) so the skill and the hook load.

## Use

Ask Claude in your own words, for example "keep the cache warm until 9 tomorrow" or "keep it warm for 3 hours".
To change the deadline, ask again ("keep it warm until 18:00 instead", "two more hours"); to stop, ask to turn it
off. The skill also tells Claude to turn keep-warm on by itself when it starts work it will wait on for more than
~45 minutes, and to turn it off once the result is in.

Under the hood the skill runs a small script:

```
keep_warm.py on --until 12:00          # until the next 12:00
keep_warm.py on --for 3h               # for 3 hours (default 12h)
keep_warm.py on --for 3h --idle-min 45 # refresh after 45 idle minutes (default 50)
keep_warm.py on --until 18:00          # already on: moves the deadline, keeps the threshold
keep_warm.py off
keep_warm.py status
keep_warm.py payback --for 3h          # until when warming pays off; with the wait, whether to warm
keep_warm.py payback --at 18:00 --json # the same as JSON, for tools
keep_warm.py on --session <id> ...     # for another session: logged as a change "(from outside)"
keep_warm.py revive [--json]           # all sessions: start the warmers a reboot ended, for a login service
```

Keep-warm is per session: turning it on in one session does not affect the others.

## How it works

- `on` starts a warmer: one background process per session, detached, so it outlives the command that started it.
  It checks once a minute at most.
- The cache's hour runs from the latest request that read it: the session's own last request to the model, or the
  warmer's latest warm-up, whichever is later. Once `idle-min` minutes have passed since then (at once, when
  keep-warm is turned on later than that), the warmer runs
  `claude -p --resume <session> --fork-session --no-session-persistence` from the session's launch folder, with the
  session's own model and effort and with hooks off. The fork reads the cached context, answers with a dot and
  leaves no transcript and no history line; whatever a Claude Code version might still write under the fork's own
  session id (from its JSON output) is removed after it. A real turn of the session moves the next warm-up on by itself.
- A warm-up that comes late (the Mac slept past the cache's hour) writes the cache again, and warming goes on:
  stopping then would make the next turn pay that write once more. A warm-up that comes on time and still writes
  more than it reads missed the cache (another model or Claude Code than the session's); keep-warm turns off.
  Warm-ups that keep failing for 15 minutes (time enough for a woken Mac to get its network back) turn it off too.
- The fork runs with the session's own Claude Code version when the native install keeps it in
  `~/.local/share/claude/versions/`, else with `claude` from `PATH`.
- The warmer stops at the deadline and on `off`; it does not look at whether the session's process runs.
- A `UserPromptSubmit` hook tells the session, in one line before its next prompt, when keep-warm was turned off
  or its deadline moved without it: from outside the session, at the deadline, after a missed cache or failing
  warm-ups. When keep-warm is on but its warmer is gone (a reboot, a logout, a kill), the same hook starts a new one.
- State lives in `~/.claude/keep-warm/<session id>.json`, a log of turn-ons and warm-ups in `<session id>.log`.

## Cost

One warm-up costs about one read of the context from cache plus ~1k tokens written; letting the cache go cold costs
one write of the whole context, many times more. The session's context no longer grows by wake-up turns. How long
keep-warm pays off depends on the context and on the model's cache prices: `keep_warm.py payback` counts it with
the price table in `keep_warm_payback.py` (a new model is one edit there).

## Limits

- Useful with the one-hour cache (subscription plans). With the 5-minute cache (API key, or over the plan limit)
  keep-warm turns off unless you set `--idle-min` below 5 — about 13 warm-ups an hour, which costs more
  than the cold restart it saves.
- A sleeping computer cannot refresh the cache. On macOS the warmer holds an idle-sleep assertion (`caffeinate -i`)
  while it runs; closing the lid still sleeps the Mac. On other systems sleep is not managed.
- Closing a session does not stop its warming: whoever closes it (you, or a tool) turns keep-warm off.
- Requires Python 3 on `PATH` and the `claude` CLI on `PATH` or in `~/.local/bin`. Tested on macOS.

## License

MIT
