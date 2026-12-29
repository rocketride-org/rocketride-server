---
title: Pipelines in code
sidebar_label: Pipelines in Code
description: Build a RocketRide pipeline as a Python dict or TypeScript object instead of a .pipe file, validate it, name its connections and run it.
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
- A model node is configured with the connection it runs on and its selector
  value, for example `{"connection": "Anthropic", "model": "claude-haiku-5-5"}`.
  No `parameters` block and no key.
- Values are written in. Nothing fills a `${...}` placeholder in a pipeline: it
  is sent as plain text. The SDKs ignore the `env=` option and send nothing from
  your environment to a run.
- Provider keys come from Agent Connections: a node names its connection, and
  a run finds it by that name. See [Name the connections](#name-the-connections).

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
            'config': {'connection': 'Anthropic', 'model': 'claude-haiku-5-5'},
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
            # reused is true when another copy of this program holds the run
            if not started.get('reused'):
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
			config: { connection: 'Anthropic', model: 'claude-haiku-5-5' },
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
try {
	const check = await client.validate({ pipeline });
	console.log(check.errors, check.credentials);

	const { token, reused } = await client.use({ pipeline });
	try {
		const question = new Question();
		question.addQuestion('What is RocketRide?');
		const result = await client.chat({ token, question });
		console.log(result.answers?.[0]);
	} finally {
		// reused is true when another copy of this program holds the run
		if (!reused) await client.terminate(token);
	}
} finally {
	await client.disconnect();
}
```

## Name the connections

A node that calls a provider (`llm_1` above) holds no key. Its config names the
connection it runs on (`"connection": "Anthropic"`), and a run looks that name up
as your own connection, then your home team's, then the workspace's:

1. Run `validate()`. Its result lists each node that takes a connection under
   `credentials`, as `{node, type, label, name, status, ...}`, with `status`
   `bound` once the name finds a connection you may use. Validation writes
   nothing.
2. If `llm_1` reads `unbound`, add an Anthropic connection called `Anthropic` in
   Settings > Agent Connections. From code,
   `await client.credentials.create(type='anthropic', scope='user', name='Anthropic', secret_fields={'apikey': key})`
   (inside an async function) does the same in Python (see [Connections](/clients/python/credentials)).
3. Run `validate()` again: the node reads `bound`, and `use()` starts. Until
   then, `use()` is refused with `TASK_AUTH_REQUIRED`.

The connection belongs to whoever runs the pipeline, not to the pipeline: every
pipeline whose node names `Anthropic` finds the same connection, whatever its
`project_id`.

## Running the same pipeline again

`use()` with the same `project_id` and the same configuration attaches to the
pipeline that is already running and returns the same control id, with `reused`
set to `true`. A different configuration under the same `project_id` restarts
your run in place with the new pipeline: the reply keeps the same control id,
with `reused` `true` and `converged` `none`, and requests already open finish on
what they opened on. With `use_existing=True` (`useExisting: true` in
TypeScript), `use()` attaches to the running configuration instead and lists
`pipeline` in `ignored`. Only your own run changes: other callers' runs of the
same pipe are not touched. `terminate()` removes the control for every holder of
its id, so if two copies of a program run at once under the same key, skip
`terminate()` in the one whose `use()` returned `reused` `true`. Stop the run
with `terminate()`, or let it end after its idle time-to-live.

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
