# keep-cache-warm

A Claude Code plugin that keeps the prompt cache of a waiting session warm.

Claude Code caches the conversation of a session for one hour after the last request (on a subscription plan).
When a session waits longer than that — for a Workflow, a background agent, a long build, or just for you to come
back — the cache expires, and the next turn writes the whole context again at 20 to 80 times the cost of reading
it from cache, depending on the model. On a large context that is hundreds of thousands of tokens at once.

This plugin wakes the idle session shortly before the cache expires. The wake-up is one tiny turn that reads the
context from cache, so the one-hour countdown starts over. It goes on until a deadline you set, then turns itself
off.

## Install

```
/plugin marketplace add kelegorm/keep-cache-warm
/plugin install keep-cache-warm@keep-cache-warm
```

Start a new session (or run `/reload-plugins`) so the hook and the skill load.

## Use

Ask Claude in your own words, for example "keep the cache warm until 9 tomorrow" or "keep it warm for 3 hours".
To change the deadline, ask again ("keep it warm until 18:00 instead", "two more hours"); to stop, ask to turn it
off. The skill also tells Claude to turn keep-warm on by itself when it starts work it will wait on for more than
~45 minutes, and to turn it off once the result is in.

Under the hood the skill runs a small script:

```
keep_warm.py on --until 12:00          # until the next 12:00
keep_warm.py on --for 3h               # for 3 hours (default 12h)
keep_warm.py on --for 3h --idle-min 45 # wake after 45 idle minutes (default 50)
keep_warm.py on --until 18:00          # already on: moves the deadline, keeps the threshold
keep_warm.py off
keep_warm.py status
```

Keep-warm is per session: turning it on in one session does not affect the others.

## How it works

- A `Stop` hook runs in the background after every turn of the main agent (`asyncRewake`). While keep-warm is off for
  the session, the hook waits for a turn-on as long as the cache may still be alive (an hour from the last request to
  the model; with the 5-minute cache it exits at once), checking once a minute.
- Once keep-warm is on — at the end of the turn or later — the hook waits until `idle-min` minutes have passed since
  the session's last request to the model (the cache's hour runs from that request, not from the end of the answer
  nor from the turn-on; past it already, it wakes at once) and exits with code 2. Claude Code then wakes the model with the hook's message; the model ends that turn with a minimal reply.
- A newer turn supersedes a waiting hook, so only one hook waits per session.
- State lives in `~/.claude/keep-warm/<session id>.json`, a log of turn-ons and wake-ups in `<session id>.log`.

## Cost

One wake-up costs about one read of the context from cache. Letting the cache go cold costs one write of the whole
context (2× the input price for the one-hour cache). A read from cache costs 0.1× the input price on most models and
less on some (see Anthropic's pricing page), so one cold restart pays for about 20 to 80 wake-ups — from about 16
hours of keep-warm to more than two days. The default 12 hours costs less than one cold restart on every model.

## Limits

- Useful with the one-hour cache (subscription plans). With the 5-minute cache (API key, or over the plan limit)
  the hook skips the session unless you set `--idle-min` below 5 — about 13 wake-ups an hour, which costs more
  than the cold restart it saves.
- A sleeping computer cannot wake the session. On macOS the hook holds an idle-sleep assertion (`caffeinate -i`)
  while it waits; closing the lid still sleeps the Mac. On other systems sleep is not managed.
- Requires Python 3 on `PATH`. Tested on macOS.

## License

MIT
