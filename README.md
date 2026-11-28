# hermes-autonomous

**Your agent should remember to check on you.**

Most assistants wait. You ask, it answers, the thread closes — and the thing you mentioned on Tuesday
(you were sick, you had a meeting, you bought something) never comes back.

`hermes-autonomous` is a proactivity layer for [Hermes Agent](https://hermes-agent.nousresearch.com):
it quietly reads your past conversations, notices what is worth returning to, and comes back at the
right moment — sometimes with a useful check (weather, price, a deadline), sometimes with nothing more
than *"did your throat get better?"*

It is not a digest. It is not a task list. It does not require you to configure what it should watch.

[中文说明](README.zh-CN.md)

---

## Install

This fork supports Hermes Agent 0.23.5+ with a Docker or other isolated terminal backend. Run setup from the **Hermes host**, in the profile that should own the review:
Nothing identifying lives in this repo — your ids end up in
`~/.hermes/plugin-data/hermes-autonomous/settings.json` (mode 0600), on your machine only.

```bash
PROFILE=default  # Change this to the target Hermes profile.
CONFIG_PATH=$(hermes --profile "$PROFILE" config path)
export HERMES_HOME="${CONFIG_PATH%/*}"
PLUGIN="$HERMES_HOME/plugins/hermes-autonomous"
git clone --branch docker-safe-followups https://github.com/dimarez/hermes-autonomous.git "$PLUGIN"
hermes --profile "$PROFILE" plugins enable hermes-autonomous
# Set OWNER_ID and CHAT_ID to the user and private chat IDs in Telegram.
python3 "$PLUGIN/scripts/followups.py" setup --owner-id "$OWNER_ID" --dm-target "telegram:$CHAT_ID"
hermes --profile "$PROFILE" followups-cron
```

- `hermes followups-cron` installs the wake/digest scripts and limits the review to the plugin's tools. It never exposes the terminal or raw MCP tools to the model. Set up Hermes web search/extraction to let reviews verify public updates.
- Both normal results and failures stay in the cron log. Only a gated DM to the configured target leaves the job. Use `hermes followups-cron --paused` to stage a new job without scheduling it, and `hermes cron resume <job-id>` to enable it. Existing jobs keep their schedule and paused/running state.
- Only scheduled occurrences can use these tools. Manually running the job with extra instructions does not grant access to the board or send operation.
- Optional debug switch: `followups.py setup --dev-log` makes each run reply with a short developer
  log (off by default; `--no-dev-log` turns it back off).

Don't know your Telegram id? Message [@userinfobot](https://t.me/userinfobot), or ask Hermes — it can
read the id of the conversation it is in.

### Optional: read tracked flights from byAir

If your Hermes profile already has an authenticated MCP server named `byAir`, opt in to a
single read-only operation by adding the following fields to the existing plugin entry
in that profile (merge them into your config; do not replace other entries):

```yaml
plugins:
  entries:
    hermes-autonomous:
      mcp_allowlist: [byAir]
      settings:
        read_sources: [byair]
```

The review can then read status for up to ten of your own active trips. It cannot list
friends' trips, modify bookings, or manage tracked flights. Mail and calendar are not
connected. With no opt-in the plugin continues to use only web sources.

### Optional: read other configured MCP sources

To opt in, list the server names in both `mcp_allowlist` and `settings.read_sources`
under `plugins.entries.hermes-autonomous`. Supported names are `context7`, `figma`,
`VkusVill`, `obsidian`, `webapp` and `viajante`; use the exact spelling. Keep `byAir`
in `mcp_allowlist` and `byair` in `read_sources` only for the separate byAir integration.

The review sees only the audited operations in `MCP_READS`, and only if Hermes registered
the source and operation in this profile. It does not inherit the server's write tools,
and ordinary chat toolsets are unchanged. After updating this branch, rerun
`hermes followups-cron --existing` to refresh the scheduled prompt.

To automatically include reads from current and future MCP servers enabled in this
profile, opt in once:

```yaml
plugins:
  entries:
    hermes-autonomous:
      settings:
        auto_read_mcp: true
```

Merge this into the existing entry; the audited `read_sources` continue to work. New
operations require an explicit `readOnlyHint: true` from the server, checked again on
the live connection before the call. Disabled servers, profile-excluded tools,
write tools and tools without a read annotation are not added. Only enable MCP
servers you trust: annotations are server declarations, not proof of what the
server does. No per-server plugin change is needed for the automatic mode.

### Upgrade

Update the checkout of this fork, then run `hermes followups-cron --existing`. This refreshes the
embedded review instructions and migrates an existing job in place. Use `followups.py doctor` to
check the current setup; `doctor --fix` repairs a single detected job without creating a new one.

---

## What it actually does

```
every 15 min   a cheap script asks "is anything worth waking up for?"      ~0 tokens
when yes       read the last hours of conversation, update the board
               check the weather / price / page / calendar
               decide: stay silent · act and report · ask first
               at most one message, at most three items
```

Four things have to be true before it speaks:

| Gate | Rule |
|---|---|
| Due | that specific thing is worth revisiting *now* — not a fixed 9am digest |
| New | something changed since you last talked about it; a repeat is not a follow-up |
| Sourced | it can quote what you actually said; no source, no message |
| Rationed | ≤3 items and ≤6 lines per message, 90-minute cooldown, silence 23:00–08:00 |

The first three are judgment calls the agent makes against the rubric. The last one is enforced in
code: every DM goes out through `followups.py send`, which refuses at night, during the cooldown,
for more than 3 items or more than 6 lines. A refused message is not sent and not shortened — that
run simply ends without one. The cooldown also means one message per wake at most.

And the reason it does not become noise: **your reactions are written back.** At the start of each
review the agent records how you reacted to what it sent in the last 48 hours (`accepted`,
`ignored`, `annoyed`, `useless`). Within 30 days, one `annoyed` or three `ignored` on sent items mute
that whole category (`care` / `utility` / `risk` / `curiosity`): its due items no longer wake a
review, the digest marks them held, and `send` refuses them. Muting only happens once those outcomes
have been recorded; `followups.py why` shows what is muted.

## Two kinds of value (the part most assistants miss)

- **Utility** — the meeting is tomorrow: here is the weather and when to leave.
- **Care** — you said your throat hurt. Two days later: *"better?"* No action value at all, and still
  the most important message it can send.

That is why the decision runs on two separate scoring lines. Judging only by "is this actionable"
silently deletes every caring message.

## Why this shape

We read the post-mortems so you don't have to. ChatGPT Pulse was retired nine months after launch:
its own limitation note admitted it kept suggesting work you had already finished, and v1 shipped with
no off switch. The pattern behind every dead proactive assistant is the same — fixed schedules, no
completion write-back, configuration pushed onto the user.

This one binds to events, writes every outcome back, and asks for nothing but a yes/no answer in chat.
The full teardown and the research numbers (the best models score ~66% F1 on "should I speak", with
35–48% precision) are in [`docs/RESEARCH.md`](docs/RESEARCH.md) (Chinese) and
[`docs/teardown.md`](docs/teardown.md) (Chinese).

## How it decides

- [`prompts/decide.md`](prompts/decide.md) — the rubric: what counts as worth returning to, the two
  scoring lines, the three action tiers.
- [`scripts/decide.py`](scripts/decide.py) — run any scenario offline and see the exact judgment:
  `python3 scripts/decide.py --scenario scenarios/01-throat.json`
- [`docs/DECIDER.md`](docs/DECIDER.md) (Chinese) — inputs, gates, output schema.

The conversations in `scenarios/` are made-up examples; they do not belong to any real user.

## Your data

- Only sessions that belong to **your** user id are read, and by default only your DM with Hermes:
  your messages there and Hermes' replies. Group chats, threads, forum topics and channels
  (Discord/Slack threads, Telegram forum-group topics — i.e. any session Hermes records as
  `chat_type='group'`, `'thread'`, `'forum'` or `'channel'`; a Telegram private-chat topic stays
  `'dm'`) are off unless you run
  `followups.py setup --include-groups` — and once on, *everything* in those sessions is read,
  including what other members wrote there.
- State lives in `~/.hermes/plugin-data/hermes-autonomous/` (SQLite + settings, mode 0600), never in
  the repo.
- The repo ships with **no** ids, names, chats or personal scenarios — you configure them locally.

## What it touches (disclosure)

- **Reads** the Hermes session database `~/.hermes/state.db` — read-only, only sessions owned by your
  user id: user and assistant turns in your DM; group, thread, forum and channel sessions (all
  members' messages) only with `include_groups`.
- **Reads** Hermes' cron job store when `doctor` checks setup. Native tools verify the scheduler's
  frozen job definition rather than trusting model-supplied arguments.
- **Writes** its own data directory `~/.hermes/plugin-data/hermes-autonomous/`
  (SQLite board, settings, the authorized job ID, and a send lock).
- **Configures cron**: `hermes followups-cron` installs the two script helpers under the active
  profile's `scripts/` directory and creates or updates only the follow-up job. `doctor --fix`
  delegates to this command with `--existing`.
- **Network**: reviews can use the configured Hermes web backend for public lookups.
  `followups_send` checks the existing delivery limits and calls `hermes send` for text-only
  messages to the configured recipient in the same profile.
- **Execution**: the scheduler runs the wake and digest scripts on the host. `followups_apply` and
  `followups_send` call the existing helpers on the Hermes host without shell interpretation or
  mounting the profile into the agent's Docker sandbox. The offline `scripts/decide.py` calls
  `hermes -z` for a tool-less evaluation only when run manually.
- **Credentials**: none. Your Telegram ids live in the plugin's own `settings.json` (0600) — not in
  `.env`, `auth.json` or any keychain.
- No telemetry, no analytics.

## Docs

[中文说明](README.zh-CN.md) · [Design](docs/DESIGN.md) (Chinese) ·
[Research](docs/RESEARCH.md) (Chinese) · [Decider](docs/DECIDER.md) (Chinese) ·
[Teardown](docs/teardown.md) (Chinese)

Requires Hermes Agent 0.23.5 or later.

MIT.
