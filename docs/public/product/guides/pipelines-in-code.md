---
title: Pipelines in code
sidebar_label: Pipelines in Code
description: Build a RocketRide pipeline as a Python dict or TypeScript object instead of a .pipe file, validate it, choose its connections and run it.
---

# Define pipelines in Python and TypeScript code

A pipeline does not have to live in a `.pipe` file. Both SDKs take the same
pipeline as a Python dict or a TypeScript object, so you can build it in code,
generate parts of it in a loop, and keep it next to the program that runs it.
`use()`, `submit()` and `validate()` accept it as `pipeline=` (Python) or
`{ pipeline }` (TypeScript).

## The rules a pipeline in code follows

A pipeline in code is the same JSON a `.pipe` file holds, without the
`{ "pipeline": ... }` wrapper:

- `"schema": 2` marks the pipeline format. Write it on every pipeline.
- `project_id` is a short literal id: one segment of letters, digits, `_` or
  `-`, with no dots. It names the pipeline in its address
  (`developerId.<project_id>.<source>`), and a start without it is refused.
- `source` is the id of the component that takes the input.
- A model node is configured with its selector value only, for example
  `{"model": "claude-haiku-4-5"}`. No `parameters` block and no key.
- Values are written in. Nothing fills a `${...}` placeholder in a pipeline: it
  is sent as plain text. The SDKs ignore the `env=` option and send nothing from
  your environment to a run.
- Provider keys come from Agent Connections, chosen per node. See
  [Choose the connections](#choose-the-connections).

## Python

```python
import asyncio

from rocketride import Question, RocketRideClient

PIPELINE = {
    'schema': 2,
    'project_id': 'faq-bot',
    'source': 'chat_1',
    'components': [
        {'id': 'chat_1', 'provider': 'rocketride.chat', 'config': {}},
        {
            'id': 'llm_1',
            'provider': 'rocketride.llm_anthropic',
            'config': {'model': 'claude-haiku-4-5'},
            'input': [{'lane': 'questions', 'from': 'chat_1'}],
        },
        {
            'id': 'response_1',
            'provider': 'rocketride.response_answers',
            'config': {'laneName': 'answers'},
            'input': [{'lane': 'answers', 'from': 'llm_1'}],
        },
    ],
}


async def main() -> None:
    async with RocketRideClient() as client:  # reads ROCKETRIDE_URI and ROCKETRIDE_APIKEY
        check = await client.validate(pipeline=PIPELINE)
        print(check['errors'], check.get('credentials'))

        started = await client.use(pipeline=PIPELINE)
        token = started['token']
        try:
            question = Question()
            question.addQuestion('What is RocketRide?')
            result = await client.chat(token=token, question=question)
            print(result['answers'][0])
        finally:
            await client.terminate(token)


asyncio.run(main())
```

## TypeScript

```typescript
import { RocketRideClient, Question, type PipelineConfig } from 'rocketride';

const pipeline: PipelineConfig = {
	schema: 2,
	project_id: 'faq-bot',
	source: 'chat_1',
	components: [
		{ id: 'chat_1', provider: 'rocketride.chat', config: {} },
		{
			id: 'llm_1',
			provider: 'rocketride.llm_anthropic',
			config: { model: 'claude-haiku-4-5' },
			input: [{ lane: 'questions', from: 'chat_1' }],
		},
		{
			id: 'response_1',
			provider: 'rocketride.response_answers',
			config: { laneName: 'answers' },
			input: [{ lane: 'answers', from: 'llm_1' }],
		},
	],
};

const client = new RocketRideClient(); // reads ROCKETRIDE_URI and ROCKETRIDE_APIKEY
await client.connect();
const check = await client.validate({ pipeline });
console.log(check.errors, check.credentials);

const { token } = await client.use({ pipeline });
try {
	const question = new Question();
	question.addQuestion('What is RocketRide?');
	const result = await client.chat({ token, question });
	console.log(result.answers?.[0]);
} finally {
	await client.terminate(token);
	await client.disconnect();
}
```

## Choose the connections

A node that calls a provider (`llm_1` above) holds no key. It runs on a
connection that you choose for it once, per pipeline:

1. Run `validate()`. Its result lists each node that needs a connection under
   `credentials`, with `status` `bound` once one is chosen. It also records what
   the pipeline needs, so the pipeline appears in Settings > Agent Connections.
2. In Settings > Agent Connections, add an Anthropic connection if you have none
   and choose it for `llm_1`. From code, `client.credentials.agents()` lists the
   pipeline and `client.credentials.choose()` sets the choice (see
   [Connections](/clients/python/credentials)).
   Before a connection exists, the Python sample above printed this on
   December 20, 2026 on a local engine built from the develop branch (version
   `4.0.0.11247`, commit `4787e237d7`) (`check['errors']`, then `check.get('credentials')`), and
   `use()` raised `CommandException` with the same message. Re-run it on your
   engine before relying on the exact text:

   ```text
   [{'id': 'llm_1', 'message': 'The pipeline needs a credential for "llm_1" (anthropic: no Anthropic connection yet: create one)'}] [{'id': 'llm_1', 'provider': 'rocketride.llm_anthropic', 'type': 'anthropic', 'status': 'unbound', 'reason': 'no_connection_of_type', 'message': 'The pipeline needs a credential for "llm_1" (anthropic: no Anthropic connection yet: create one)'}]
   ```

3. Run `validate()` again: the node reads `bound`, and `use()` starts. Until
   then, `use()` is refused with `TASK_AUTH_REQUIRED`.

The choice belongs to the pipeline's `project_id`, so keep the id stable. A new
`project_id` is a new pipeline and needs its connections chosen again.

## Running the same pipeline again

`use()` with the same `project_id` and the same configuration attaches to the
pipeline that is already running and returns the same control id, with `reused`
set to `true`. A different configuration under the same `project_id` starts a
second, separate pipeline beside the first: on a local 4.0 pre-release develop build it came back
with a new control id, `reused` `false` and the same `address`. Stop each one with `terminate()`, or
let it end after its idle time-to-live.

For one request without keeping the pipeline yourself, call
`submit(pipeline=PIPELINE, data=question.model_dump_json(), mimetype='application/rocketride-question')` (Python) or
`submit({ pipeline, data: JSON.stringify(question.toDict()), mimetype: 'application/rocketride-question' })` (TypeScript),
where `question` is the `Question` from the example: it starts or reuses the
pipeline and sends one request in a single call.

## Larger pipelines

A dict or object can hold any pipeline a `.pipe` file can, multi-agent ones
included. The [support agent recipe](/examples/sdk-agent-recipes#recipe-a-support-agent-with-two-read-only-specialists)
builds an orchestrator and two read-only specialist agents in code, with a helper
function for the repeated tool node. Every field is described in the
[Pipeline JSON reference](/reference/pipeline-reference).
