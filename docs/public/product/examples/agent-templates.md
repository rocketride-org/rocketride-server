---
title: Agent Templates
description: "Agent templates: support triage, a draft-review-revise loop, a research assistant, a nightly report, booking with approval between runs, lead scoring."
---

# Agent Templates

Seven agent templates you can run as they are. Each is one `.pipe` file in
[`examples/agent-templates`](https://github.com/rocketride-org/rocketride-server/tree/develop/examples/agent-templates)
and uses the `agent_rocketride` node, `llm_anthropic` with the `claude-haiku-5-5`
model, and `memory_internal`. To use another model, change the `model` value
to any model listed in the `llm_anthropic` node page.

| Template | What it does |
| --- | --- |
| `support-triage.pipe` | A manager agent reads a ticket and hands it to a billing or a technical specialist agent. |
| `review-loop.pipe` | An editor agent has a writer agent draft, a reviewer agent check it, and repeats until the reviewer replies ACCEPT or three reviews have run. |
| `research-assistant.pipe` | A lead agent splits a question and sends a researcher agent to read pages with the HTTP request tool. |
| `nightly-report.pipe` | One agent fetches a public JSON feed, computes with the Python tool and writes a five-line status report. |
| `booking.pipe` | A booking agent checks a requested slot and is told to return a booking record only when the message contains `CONFIRMED: yes`. |
| `booking-approval.pipe` | Booking with approval between runs: the agent only proposes a booking as JSON, and the `booking_approval.py` script saves it, waits for a person's approval in a later command, checks that the slot is still in the offered list and books. |
| `lead-qualification.pipe` | One agent extracts company, role and team size from a message and scores the lead with the Python tool. |

## Run a template

Start an engine (see the [quickstart](/quickstart)), then install the Python SDK
in a virtual environment and set the engine connection:

```bash
python -m venv .venv && source .venv/bin/activate
pip install rocketride
export ROCKETRIDE_URI=ws://localhost:5565
export ROCKETRIDE_APIKEY=rr_local          # any non-empty value for a local engine started without a key
```

Get the templates and check one:

```bash
git clone --depth 1 https://github.com/rocketride-org/rocketride-server
cd rocketride-server/examples/agent-templates
rocketride validate support-triage.pipe
```

The Anthropic key is not part of the template. In each template's pipeline file,
the `llm_1` node names an Anthropic connection called `Anthropic`
(`"connection": "Anthropic"`, the first key of its config). Until you, your home
team or your workspace has an Anthropic connection by that name, validate prints
`connection: llm_1: no Anthropic connection called "Anthropic" is available to you`,
then `support-triage.pipe: invalid`, and exits 1.

Open Settings > Agent Connections in the RocketRide VS Code extension or the
RocketRide web app (the engine serves it at its own address,
http://localhost:5565 for the engine above) and add an Anthropic connection. The
screen offers the name `Anthropic`; keep it. From code, the Python SDK does the
same, inside an async function, with `await client.credentials.create(type='anthropic', scope='user', name='Anthropic', secret_fields={'apikey': key})`.
Then validate again; it prints `support-triage.pipe: valid`:

```bash
rocketride validate support-triage.pipe
```

Every template names the same connection, so one Anthropic connection serves all
six. A run whose node names a connection it cannot use is refused
(`TASK_AUTH_REQUIRED`). Then run the template with the shared runner
script
([`run.py`](https://github.com/rocketride-org/rocketride-server/blob/develop/examples/agent-templates/run.py)):

```bash
python run.py support-triage.pipe "I was charged twice for my Pro plan this month."
```

Expected output starts with `Routed to: billing`, followed by the billing
specialist's reply. Ask about a 500 error on a CSV export and it starts with
`Routed to: technical`.

## Booking with approval between runs

RocketRide does not pause a run to wait for a person (see
[Human approval and review loops](/guides/human-in-the-loop)). This template
puts the wait between two runs instead, so a decision can take minutes or days
and survive a restart. Its script,
[`booking_approval.py`](https://github.com/rocketride-org/rocketride-server/blob/develop/examples/agent-templates/booking_approval.py),
has three commands:

```bash
python booking_approval.py request "Book Ana Silva for a check-up on Tue 10:00"
python booking_approval.py approve <request-id>
python booking_approval.py reject <request-id>
```

- `request` runs `booking-approval.pipe` once. When the agent replies with a
  proposal, the script saves the message and the proposal to
  `pending/<request-id>.json`, prints the id and exits. Nothing keeps running.
- `approve` resumes from that file, in the same process or another one later.
  It runs the pipeline again to check that the slot is still in the offered list,
  and only then appends the booking to `bookings.jsonl`. It does not check earlier
  bookings: replace the file with your calendar, which should refuse a double
  booking. A slot that is no longer offered is not booked.
- `reject` deletes the saved request.

The agent never books: the approval and the write are in the script, and only
the script sends messages to the pipeline. Replace the file writes with your own
queue and calendar. Choose an Anthropic connection for `llm_1` the same way as
for the other templates before the first `request`.

## Agents and n8n

There is no n8n template on this page, because none was run for it. The
[`examples/n8n`](https://github.com/rocketride-org/rocketride-server/tree/develop/examples/n8n)
folder has pipelines for both directions: `n8n-agent.pipe` gives an
`agent_rocketride` agent an n8n tool (`tool_n8n`) that lists and triggers
workflows, and the [n8n guide](/connect/n8n) shows an n8n workflow calling a
RocketRide pipeline through the community node or an HTTP request, plus
approvals with n8n's Wait node.

## Run from a coding agent, or deploy

Each template is a plain `.pipe` file, so the same file works everywhere:

- **CLI**: `rocketride validate <file>.pipe`, then run it with `run.py` or your
  own SDK code as above.
- **MCP**: a coding agent connected to the [MCP server](/connect/mcp/http) can
  pass the file's JSON to `validate_pipeline`, then to `run_pipeline` with the
  message as `inputs`. Choose the Anthropic connection first;
  `list_integrations` names the steps. `save_template` keeps a copy in your
  account for later.
- **Deploy**: `rocketride deploy add <file>.pipe` registers the pipe as the
  next version of its project on your deployment target, the server in
  `ROCKETRIDE_DEPLOY_URI` (see [CLI Reference](/connect/cli)). Over MCP,
  `deploy_add` does the same and needs a `name` in the pipeline. Every template
  starts from a `chat` source, which is a request source: its callers start it,
  so a deploy schedule refuses it. Start a deployed template from your app or
  an external scheduler.

## Notes on each template

- **Shared model and memory.** In support triage, review loop and research assistant,
  every agent uses the same `llm_1` and `memory_1` nodes. That works: the engine treats
  a shared node as one, and memory keys carry the run id.
- **Support triage.** The two specialists are `agent_rocketride` nodes connected to the
  manager as tools, so the manager calls their `run_agent` function. The `agent_description`
  on each specialist is what the manager reads when it chooses.
- **Review loop.** The loop lives in the editor agent's instructions: draft, review, revise,
  stop on ACCEPT or after three reviews. Nothing pauses for a person. RocketRide has no
  built-in approval or pause node, so if you need a human to approve a draft, do it
  outside the run, for example by reading the answer and starting a new run.
- **Research assistant.** The question has to name the page. The template reads pages
  over HTTP and does not run a web search.
- **Nightly report.** The template's `chat` source is a request source, which a deploy
  schedule refuses. Start it from cron, a CI schedule or any scheduler with
  `python run.py nightly-report.pipe "Write tonight's report."`. Each run starts from
  scratch and does not resume an earlier one.
- **Booking.** The slot list is in the instructions, and the template only produces a
  booking record. It writes to no calendar. The confirmation is a phrase in the request
  that your calling code adds after your user agrees; the agent does not wait for anyone.
- **Lead qualification.** The score rules are in the instructions and run in the Python
  tool. Change the numbers there.

## Tested runs

On December 20, 2026 all seven templates were checked with `rocketride validate`
on a local engine built from the develop branch (version `4.0.0.11247`, commit
`4787e237d7`), with no model connection. Re-run the checks on your engine before relying on these
results. Each one
was refused only because `llm_1` had no Anthropic connection yet, and with
`llm_anthropic` swapped for a keyless `llm_ollama` node all seven passed, so the
rest of each pipeline is valid. `run.py` and `booking_approval.py request`
reached the engine and stopped at the same refusal (`TASK_AUTH_REQUIRED`), and
`booking_approval.py approve` with an unknown id exits with
`No saved request <id> in pending/`. No template was run end to end on 4.0,
because that needs a model key.

Recorded on engine 3.6 with `claude-haiku-4-5`, before Agent Connections, when the
Anthropic key came from an environment variable. These runs were not repeated on
the current engine, and they predate the current review-loop instructions and the
HTTP tool method settings in research assistant and nightly report:

| Template | Message | Result |
| --- | --- | --- |
| support-triage | "I was charged twice for my Pro plan this month." | `Routed to: billing`, with a billing reply |
| support-triage | "The dashboard shows a 500 error when I export a CSV." | `Routed to: technical`, with troubleshooting steps |
| review-loop | A 25-word blurb that must contain "durable" and end with a question mark | Accepted after 2 reviews, 25 words |
| research-assistant | "Read https://example.com and tell me, in one sentence, what the page says the domain may be used for." | Answered from the page |
| nightly-report | "Write tonight's report." | Stars, forks, open issues and last push from the GitHub API |
| booking | Tuesday 10:00 for Ana Silva, with and without `CONFIRMED: yes`; Friday 11:00 | Asked for confirmation; returned a `BOOKED:` record; refused the unavailable slot |
| lead-qualification | A CTO with 80 engineers and a Q1 deadline; a student side project | Score 100, tier hot; score 0, tier cold |
