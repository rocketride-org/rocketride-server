---
title: Build your first agent
sidebar_label: Build your first agent
description: The smallest RocketRide program in Python, with Anthropic or OpenAI side by side, a venv and requirements.txt, and two ways to pass the model key.
---

# Build your first agent

This page builds the smallest program that sends a question to a model through
RocketRide and prints the answer. It runs against RocketRide Cloud or a local
engine, with Anthropic (`llm_anthropic`) or OpenAI (`llm_openai`). The last
section turns it into a tool-using agent.

## Set up Python

Use Python 3.10 or newer in a virtual environment. The `python3` that ships with
macOS is 3.9; if `python3 --version` shows that, use a newer interpreter such as
`python3.12` in the first line.

```bash
python3 -m venv .venv
source .venv/bin/activate
echo "rocketride" > requirements.txt
pip install -r requirements.txt
```

A `ModuleNotFoundError: No module named 'rocketride'` means the script ran
outside this environment. Activate it again, or run the script with
`.venv/bin/python`.

## Set the keys

The client reads the engine address and your RocketRide key from the
environment. The model key goes in a variable of its own. Set the one for the
provider you use:

| Variable | RocketRide Cloud | Local engine |
| --- | --- | --- |
| `ROCKETRIDE_URI` | `wss://api.rocketride.ai` | `ws://localhost:5565` |
| `ROCKETRIDE_APIKEY` | your `rr_` API key | the key the engine was started with |
| `ROCKETRIDE_ANTHROPIC_KEY` (Anthropic) | your Anthropic key (`sk-ant-...`) | same |
| `ROCKETRIDE_OPENAI_KEY` (OpenAI) | your OpenAI key (`sk-...`) | same |

```bash
export ROCKETRIDE_URI=wss://api.rocketride.ai
export ROCKETRIDE_APIKEY=rr_...
export ROCKETRIDE_ANTHROPIC_KEY=sk-ant-...   # or: export ROCKETRIDE_OPENAI_KEY=sk-...
```

The Python client also reads a `.env` file in the current folder. A variable
exported in the shell wins over the same name in `.env`. Keep `.env` out of
version control.

## The pipeline

Three nodes: a `webhook` source takes the question, the model node answers it,
and `response_answers` returns the answer. Save one of these as `agent.pipe`.

Anthropic:

```json
{
  "components": [
    { "id": "in", "provider": "webhook", "config": {} },
    {
      "id": "llm",
      "provider": "llm_anthropic",
      "config": { "profile": "claude-sonnet-4-6", "apikey": "${ROCKETRIDE_ANTHROPIC_KEY}" },
      "input": [{ "lane": "questions", "from": "in" }]
    },
    { "id": "out", "provider": "response_answers", "config": {}, "input": [{ "lane": "answers", "from": "llm" }] }
  ],
  "source": "in"
}
```

OpenAI:

```json
{
  "components": [
    { "id": "in", "provider": "webhook", "config": {} },
    {
      "id": "llm",
      "provider": "llm_openai",
      "config": { "profile": "openai-4o-mini", "apikey": "${ROCKETRIDE_OPENAI_KEY}" },
      "input": [{ "lane": "questions", "from": "in" }]
    },
    { "id": "out", "provider": "response_answers", "config": {}, "input": [{ "lane": "answers", "from": "llm" }] }
  ],
  "source": "in"
}
```

The two files differ only in the model node: `provider`, `profile` and the key
variable. `profile` picks the model; the profile names for each provider are on
the [`llm_anthropic`](/nodes/llm_anthropic) and [`llm_openai`](/nodes/llm_openai)
node pages. Keep `"source": "in"`: the webhook has an empty config, so the
engine cannot work out the source by itself.

## The script

Save this as `agent.py` and run it with `python agent.py`:

```python
import asyncio
from rocketride import RocketRideClient
from rocketride.schema import Question


async def main():
    async with RocketRideClient() as client:
        task = await client.use(filepath='agent.pipe')
        question = Question()
        question.addQuestion('In one sentence, what is an AI agent?')
        try:
            result = await client.chat(token=task['token'], question=question)
            print(result['answers'][0])
        finally:
            await client.terminate(task['token'])


asyncio.run(main())
```

`use()` starts the pipeline and returns a dict whose `token` names the running
task. `chat()` sends the question to the pipeline's `questions` lane and
returns a dict: each response node adds its results under its result key, so
`response_answers` puts the model's replies in an `answers` list. The dict also
carries `result_types` (result key to lane type) and, when the object has them,
`name`, `path` and `metadata`. `terminate()` stops only the task this script
started.

## Two ways to pass the model key

**1. A placeholder in the pipeline (the files above).** The pipeline holds
`${ROCKETRIDE_ANTHROPIC_KEY}`, not the key. When `use()` starts it, the client
sends every `ROCKETRIDE_*` variable from its environment (the shell and `.env`)
along with the pipeline, and the engine fills in the placeholder. To pass a
value that is not in the environment, give it to `use()` directly:

```python
task = await client.use(filepath='agent.pipe', env={'ROCKETRIDE_ANTHROPIC_KEY': my_key})
```

**2. The key written into the config in code.** Load the pipeline, set the
model node's `apikey` from your own environment or secret store, and start it
with `pipeline=`:

```python
import json
import os

with open('agent.pipe') as f:
    pipeline = json.load(f)
for component in pipeline['components']:
    if component['id'] == 'llm':
        component['config']['apikey'] = os.environ['ROCKETRIDE_ANTHROPIC_KEY']
task = await client.use(pipeline=pipeline)
```

Either way, do not print the key or commit it in a `.pipe` file.

## TypeScript

The same program with the TypeScript SDK (`npm install rocketride`). The client
reads `ROCKETRIDE_URI`, `ROCKETRIDE_APIKEY` and the other `ROCKETRIDE_*`
variables from `process.env`; it does not read `.env` files.

```typescript
import { RocketRideClient, Question } from 'rocketride';

const client = new RocketRideClient();
await client.connect();
const { token } = await client.use({ filepath: './agent.pipe' });
try {
	const question = new Question();
	question.addQuestion('In one sentence, what is an AI agent?');
	const result = await client.chat({ token, question });
	console.log(result.answers?.[0]);
} finally {
	await client.terminate(token);
	await client.disconnect();
}
```

## Make it an agent

To let the model call tools, put an agent node between the source and the
response, and connect the model to the agent instead of the source. The model,
memory and tool nodes have no `input`. They attach to the agent through
`control`, which names the agent in `from`:

```json
{
  "components": [
    { "id": "in", "provider": "webhook", "config": {} },
    {
      "id": "agent",
      "provider": "agent_rocketride",
      "config": { "instructions": ["Answer the question. Use the HTTP tool when you need a web page."] },
      "input": [{ "lane": "questions", "from": "in" }]
    },
    {
      "id": "llm",
      "provider": "llm_anthropic",
      "config": { "profile": "claude-sonnet-4-6", "apikey": "${ROCKETRIDE_ANTHROPIC_KEY}" },
      "control": [{ "classType": "llm", "from": "agent" }]
    },
    { "id": "memory", "provider": "memory_internal", "config": { "type": "memory_internal" }, "control": [{ "classType": "memory", "from": "agent" }] },
    { "id": "http", "provider": "tool_http_request", "config": { "type": "tool_http_request" }, "control": [{ "classType": "tool", "from": "agent" }] },
    { "id": "out", "provider": "response_answers", "config": {}, "input": [{ "lane": "answers", "from": "agent" }] }
  ],
  "source": "in"
}
```

The script does not change. `agent_rocketride` needs exactly one `llm` connection
and a `memory` connection; `tool` connections are optional. The node is marked
experimental. For OpenAI, swap the model node as in the pipeline above. See
[`agent_rocketride`](/nodes/agent_rocketride), [Agents & Tools](/concepts/agents-tools-skills)
and [Advanced Agents](/guides/advanced-agents) for more patterns.

## Next

- [Agent Templates](/examples/agent-templates): runnable agent pipelines to start from, such as support triage with a manager and specialists, and a write-and-review loop.
- [Python SDK: Chat](/clients/python/chat): instructions, examples and JSON answers.
- [Python SDK: Sending Data](/clients/python/data): `send()` for text and files.
- [Webhook Pipeline](/examples/webhook-pipeline): call the same pipeline over HTTP with `curl`.
- [Use RocketRide from a coding agent](/quickstart/coding-agents): the hosted MCP server and a local engine.
