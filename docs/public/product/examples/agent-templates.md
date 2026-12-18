---
title: Agent Templates
description: "Six runnable agent templates: support triage, a write-and-review loop, research, a nightly report, booking and lead qualification, each run end to end."
---

# Agent Templates

Six agent templates you can run as they are. Each is one `.pipe` file in
[`examples/agent-templates`](https://github.com/rocketride-org/rocketride-server/tree/develop/examples/agent-templates)
and uses the `agent_rocketride` node, `llm_anthropic` with the `claude-haiku-4-5`
model, and `memory_internal`. To use another model, change the `model` value
to any model listed in the `llm_anthropic` node page.

| Template | What it does |
| --- | --- |
| `support-triage.pipe` | A manager agent reads a ticket and hands it to a billing or a technical specialist agent. |
| `review-loop.pipe` | An editor agent has a writer agent draft, a reviewer agent check it, and repeats until the reviewer replies ACCEPT or three reviews have run. |
| `research-assistant.pipe` | A lead agent splits a question and sends a researcher agent to read pages with the HTTP request tool. |
| `nightly-report.pipe` | One agent fetches a public JSON feed, computes with the Python tool and writes a five-line status report. |
| `booking.pipe` | A booking agent checks a requested slot and is told to return a booking record only when the message contains `CONFIRMED: yes`. |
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

Get the templates and check one. Validating records which connection each node
needs, so the template then appears in Settings > Agent Connections:

```bash
git clone --depth 1 https://github.com/rocketride-org/rocketride-server
cd rocketride-server/examples/agent-templates
rocketride validate support-triage.pipe
```

The first validate reports that `llm_1` needs an Anthropic connection, prints
`support-triage.pipe: invalid` and exits 1. That is expected: you have no
Anthropic connection yet, and the validate added the node to Settings > Agent
Connections.

The Anthropic key is a connection, not part of the template. Open Settings >
Agent Connections in the RocketRide VS Code extension or the RocketRide web app
(the engine serves it at its own address, http://localhost:5565 for the engine
above) and add an Anthropic connection: your first connection of a type is your
default for it, so the template's `llm_1` node uses it with nothing more to
choose. From code, the Python SDK does the same with
`client.credentials.create()` (and `client.credentials.use()` to pick another of
your connections for that one node). Then validate again; it now prints
`support-triage.pipe: valid`:

```bash
rocketride validate support-triage.pipe
```

A choice of another connection is kept per template (each `.pipe` has its own
`project_id`). A run whose node has no connection of its type to use is
refused (`TASK_AUTH_REQUIRED`). Then run the template with the shared runner
script
([`run.py`](https://github.com/rocketride-org/rocketride-server/blob/develop/examples/agent-templates/run.py)):

```bash
python run.py support-triage.pipe "I was charged twice for my Pro plan this month."
```

Expected output starts with `Routed to: billing`, followed by the billing
specialist's reply. Ask about a 500 error on a CSV export and it starts with
`Routed to: technical`.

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
- **Nightly report.** RocketRide does not schedule runs in this template. Start it from
  cron, a CI schedule or any scheduler with `python run.py nightly-report.pipe "Write tonight's report."`.
  Each run starts from scratch and does not resume an earlier one.
- **Booking.** The slot list is in the instructions, and the template only produces a
  booking record. It writes to no calendar. The confirmation is a phrase in the request
  that your calling code adds after your user agrees; the agent does not wait for anyone.
- **Lead qualification.** The score rules are in the instructions and run in the Python
  tool. Change the numbers there.

## Tested runs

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
