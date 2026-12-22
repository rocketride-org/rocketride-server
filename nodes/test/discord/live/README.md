# Live Discord node tests

Tests for `nodes/src/nodes/discord` against a real Discord server. They catch what
the unit suite cannot: what Discord actually accepts and reports back, and whether
the gates hold on real Gateway objects. They post real messages, so every layer
is off unless `DISCORD_LIVE=1` is set; a normal run collects and skips them.

## Layers

| Layer | File | What is real | What is stubbed |
|---|---|---|---|
| L1 live I/O | `test_live_io.py` (D01..D19; backfill is in F35) | Discord, the node | engine and pipeline |
| L2 replay | `test_replay.py` | Discord, the node | engine and pipeline |
| L3 engine e2e | `test_engine_e2e.py` (E01..E04) | Discord, the node, the engine, a real model | nothing |
| L4 full engine suite | `test_engine_full.py` | Discord, the node, the engine | the model (`fake_llm.py`) or none (`echo` pipe) |

- **L1** drives `_on_message` (gating) and `_process_message` directly on a real
  bot connection: reply modes, mention and channel gating, outbound mentions,
  attachments, metadata, chunking, events, typing, fatal startup paths, and the
  support behaviours: thread history as context (D16), the escalation pause
  (D17), acknowledging a message aimed at someone else (D18) and feedback
  reactions (D19).
- **L2** posts the ten made-up questions in `replay_seeds.md` and checks the
  plumbing: one correlated text object in, one reply out.
- **L3** has a real engine spawn the node from `engine_min.pipe`; a second bot
  (the driver) posts questions and reads back what the node posted.
- **L4** walks every feature, success and failure, through real pipelines on
  the engine, driven by the same driver bot. The support behaviour cases are:

  | Case | Feature |
  |---|---|
  | F14 | `teamMentionAlias` rewritten to the first allowlisted role |
  | F20 | `threadHistoryLimit` / `threadHistoryMaxChars` |
  | F21, F22 | `escalationPause`: pause, team reply on `no_reply`, resume on mention, pause rebuilt after a restart |
  | F23, F23b | `ignoreAimedAtOthers` / `ackEmoji`; a reply to the bot is still answered |
  | F24 | `feedbackReactions` with `emitReactions` |
  | F25 | `sanitizeReplies`: envelope, scratchpad, error text, empty answer |
  | F26 | `nonAnswerRetries` |
  | F35 | `backfillLimit` with an unreadable channel |
  | F40 | the model endpoint rejecting every call |
  | F41b | `pipelineTimeoutSeconds` |
  | F45 | engine restarted mid-thread (needs `DISCORD_E2E_ENGINE_DIR`) |
  | F46 | one realistic AI run on a saved pipe (needs `DISCORD_E2E_AI_PIPE`) |

  F32..F34 cover event capture into a disposable PostgreSQL database and run
  only when the `DISCORD_E2E_PG_*` variables and `ROCKETRIDE_DISCORD_PG_PASSWORD`
  are set in the harness's environment. The capture node holds no login of its
  own: each case adds a `postgres` connection with those values to the keyring,
  names it in the node's config, and deletes it after:
  - F32: with no capture table yet, the check before the first insert creates
    `discord_events`, and the question and answer land with the configured
    `captureSource`.
  - F32b: a database user granted only `INSERT` on the existing table still
    gets the question and answer rows (the role it creates gets
    `ROCKETRIDE_DISCORD_PG_PASSWORD` as its password, and its connection logs
    in as the role).
  - F33: text plus a `.md` attachment keeps two `message` rows (`text`,
    `text:1`), and inserting the same rows again adds nothing.
  - F34: the database container is stopped mid-run; the bot still answers,
    that question's rows are dropped and the failure is logged, and capture
    resumes once the database is back and the node's 60-second backoff has
    passed, with a `recovered` log line. It passes
    only when both log lines are found, so it needs `DISCORD_E2E_ENGINE_LOG`
    and is skipped without it.

## How to run

```bash
# offline: everything here is collected and skipped
python3 -m pytest nodes/test/discord -q

# L1 + L2
DISCORD_LIVE=1 DISCORD_LIVE_TOKEN_FILE=<token file> DISCORD_LIVE_IDS_FILE=<ids file> \
  python3 -m pytest nodes/test/discord/live -v -s -p no:cacheprovider

# L3, against an engine that has the node
DISCORD_LIVE=1 DISCORD_LIVE_IDS_FILE=<ids file> ROCKETRIDE_URI=<engine uri> \
  ROCKETRIDE_DISCORD_DISCORD_BOT_TOKEN=<token of the bot under test> \
  python3 -m pytest nodes/test/discord/live/test_engine_e2e.py -v -s -p no:cacheprovider

# L4 (long; restarts the task many times)
DISCORD_LIVE=1 DISCORD_E2E_FULL=1 DISCORD_LIVE_IDS_FILE=<ids file> ROCKETRIDE_URI=<engine uri> \
  ROCKETRIDE_DISCORD_DISCORD_BOT_TOKEN=<token of the bot under test> \
  python3 -m pytest nodes/test/discord/live/test_engine_full.py \
  --confcutdir=nodes/test/discord/live -v -s -p no:cacheprovider
```

`--confcutdir` keeps pytest from loading `nodes/test/conftest.py`, which needs the
engine's `ai` package. Requirements: Python 3.10+ with `discord.py` installed, and
the `rocketride` SDK for L3 and L4.

## Configuration

All values come from the environment or from files the environment names. No
path, id or token is stored in the repo.

| Variable | Used by | What it is |
|---|---|---|
| `DISCORD_LIVE` | all | `1` to run anything here |
| `DISCORD_LIVE_TOKEN_FILE` | L1, L2 | JSON file whose `token` key holds the token of the bot under test |
| `DISCORD_LIVE_IDS_FILE` | all | JSON file with the id map below |
| `DISCORD_LIVE_<KEY>` | L1, L2 | overrides one top-level key of the id map, e.g. `DISCORD_LIVE_GUILDID` |
| `ROCKETRIDE_URI` | L3, L4 | engine to run the pipes on |
| `ROCKETRIDE_DISCORD_DISCORD_BOT_TOKEN` | L3, L4 | token of the bot under test, held in the Discord connection the harness adds and each pipe it starts names |
| `DISCORD_E2E_<KEY>` | L3, L4 | overrides one key of the id map's `engine` block, e.g. `DISCORD_E2E_SUPPORTCHANNELID` |
| `DISCORD_E2E_FULL` | L4 | `1` to run the full suite |
| `DISCORD_E2E_ENGINE_LOG` | L4, optional; required for F34 | engine log file, grepped for evidence |
| `DISCORD_E2E_ENGINE_DIR` | L4, optional | engine install directory; F45 kills and restarts the engine from it |
| `DISCORD_E2E_AI_PIPE` | L4, optional | a saved AI pipe with a discord source, for F46; Slack tool and database components are removed before it runs |
| `DISCORD_E2E_RESULTS_DIR` | L4, optional | where result rows are written (default: system temp directory) |
| `DISCORD_E2E_PG_CONTAINER` | L4, optional | Docker container running a disposable PostgreSQL for F32..F34; F34 stops and starts it |
| `DISCORD_E2E_PG_HOST` | L4, optional | `host[:port]` (port 5432 when none) of the capture node's keyring connection |
| `DISCORD_E2E_PG_USER` | L4, optional | database user, for the capture connection and for `psql` inside the container |
| `DISCORD_E2E_PG_DATABASE` | L4, optional | database the capture cases drop and create `discord_events` in; the capture connection allows it |
| `DISCORD_E2E_PG_DISPOSABLE` | L4, required with the PG variables | Must be exactly `<container>/<database>` to confirm F32 may drop `discord_events` and F34 may stop the container; the cases also refuse a database holding any other table |
| `ROCKETRIDE_DISCORD_PG_PASSWORD` | L4, required with the PG variables | password of `DISCORD_E2E_PG_USER`, put in the capture connection's secret field |
| `DISCORD_LIVE_RESULTS_DIR` | L2, optional | where replay verdicts are written (default: system temp directory) |

Id map (empty strings mean "not provided"; the harness discovers what it can and
skips the rest with a reason):

```json
{
  "guildId": "<guild id>",
  "primaryChannelId": "<channel id>",
  "guestChannelId": "<second channel id>",
  "botUserId": "<bot under test user id>",
  "teamRoleId": "<optional: a plain role for mention tests>",
  "humanUserId": "<optional: a human member>",
  "noPermissionChannelId": "<optional: a channel the bot cannot use>",
  "engine": {
    "engineUri": "<engine uri>",
    "engineApiKey": "<engine api key>",
    "guildId": "<guild id>",
    "supportChannelId": "<channel the driver posts in>",
    "teamRoleId": "<role id>",
    "driverBotId": "<driver bot user id>",
    "botUserId": "<bot under test user id, needed by L4>",
    "driverTokenEnvFile": "<env-style file holding the driver bot token>",
    "driverTokenEnvKey": "<key of the driver token in that file>"
  }
}
```

In L3 and L4 the harness adds a `discord` connection of the signed-in person's
own, under a fresh name, holding the token of the bot under test
(`ROCKETRIDE_DISCORD_DISCORD_BOT_TOKEN` in the harness's environment); every
pipe it starts names that connection in the discord node's config, and the
connection is deleted when the engine session closes. The guild and support
channel ids (and, in L3, `teamRoleId` as the role the answers may
mention) come from the id map's `engine` block. Nothing is set on the engine
for them. L3's OpenAI node (`llm_openai_1` in `engine_min.pipe`) names the
connection `OpenAI`: the person the harness signs in as needs an OpenAI
connection of that name (their own, their home team's or the organization's)
in Settings > Agent Connections.

`ROCKETRIDE_DISCORD_PG_PASSWORD` (the password of `DISCORD_E2E_PG_USER`) is
read from the harness's environment too: F32..F34 put it in the capture node's
keyring connection.

Point the `DISCORD_E2E_PG_*` variables only at a database you can throw away.

## Residue policy

- Every harness post is prefixed `[LIVE-TEST <id>]` (L1, L2) or `[e2e <id>]` (L3,
  L4), posts are throttled, and mentions in harness posts are suppressed.
- At session end L1 and L2 delete every plain message the bot posted in the two
  channels and in the threads the run created. Threads cannot be deleted without
  Manage Threads, so they are archived and printed as residue.
- In L3 and L4 the driver deletes only its own messages; the node's answers and
  threads stay (the driver cannot delete another bot's posts) and are printed as
  residue. Use a private channel for these layers.
- `noPermissionChannelId` is never posted to; D01 only reads its permission bits.

## What these tests do not cover

- Slash commands, context-menu commands, and message edits or deletes (the node
  handles `MESSAGE_CREATE` only).
- Grading answer content: L2 checks plumbing only, and L3 checks a few fixed
  expectations of a real model.
