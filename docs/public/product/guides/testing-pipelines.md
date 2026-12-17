---
title: Test Your Pipelines
description: A pipeline is data, so it can live in your code and be tested like your code. Three layers of tests, cheapest first, with a pytest file you can run.
---

# Test your pipelines

A pipeline is data, so it can live in your code and be tested like your code.
Define it as a Python dict or a TypeScript object (the same shape a `.pipe`
file holds), build it in a function, and test that function.

There is no mock engine and there are no pytest fixtures in the SDK. Tests that
do not need an engine check structure and changes; tests of behavior run the
pipeline on a local engine.

| Layer | Needs an engine | Needs a model | What it catches |
| --- | --- | --- | --- |
| Structure test | No | No | A wire that points at a node that does not exist, duplicate ids |
| Diff test or CI check | No | No | A change that touches more than you meant |
| Engine validation | Yes | No | Wiring and settings the engine rejects, before anything runs |
| Behavior test | Yes | Only if the pipeline calls one | The pipeline answers the way you expect |

Run them in that order. The structure and diff tests take milliseconds.

## A pytest file

```python
"""Tests for a pipeline kept in code. Run: pytest -v test_pipelines.py"""

import asyncio
import os
import uuid

import pytest
from rocketride import RocketRideClient
from rocketride.pipediff import diff_pipes, load_pipe
from rocketride.schema import Question

URI = os.environ.get('ROCKETRIDE_URI', 'ws://127.0.0.1:5565')
APIKEY = os.environ.get('ROCKETRIDE_APIKEY', 'rr_local')
RUN_ENGINE_TESTS = os.environ.get('RUN_ENGINE_TESTS') == '1'
RUN_MODEL_TESTS = os.environ.get('RUN_MODEL_TESTS') == '1'

# Fixed, so the connection you choose for llm_1 in Settings > Agent Connections
# applies on every run: the choice is kept per project_id and node.
PROJECT_ID = 'pipeline-tests-chat'


def build_pipeline(model='claude-haiku-4-5'):
    """The pipeline under test: chat in, one LLM, answer out."""
    return {
        'schema': 2,
        'project_id': PROJECT_ID,
        'source': 'chat_1',
        'components': [
            {'id': 'chat_1', 'provider': 'rocketride.chat', 'config': {}},
            {
                'id': 'llm_1',
                'provider': 'rocketride.llm_anthropic',
                'config': {'model': model},
                'input': [{'lane': 'questions', 'from': 'chat_1'}],
            },
            {
                'id': 'response_1',
                'provider': 'rocketride.response',
                'config': {},
                'input': [{'lane': 'answers', 'from': 'llm_1'}],
            },
        ],
    }


# 1. Structure: no engine, no network.
def test_every_wire_points_at_a_real_node():
    pipe = build_pipeline()
    ids = [c['id'] for c in pipe['components']]
    assert len(ids) == len(set(ids)), 'duplicate component id'
    assert pipe['source'] in ids
    for comp in pipe['components']:
        for wire in comp.get('input', []) + comp.get('control', []):
            assert wire['from'] in ids, f'{comp["id"]} reads from unknown node {wire["from"]}'


# 2. Review: swapping the model must be one change on one component.
def test_changing_the_model_is_one_change():
    diff = diff_pipes(load_pipe(build_pipeline('claude-haiku-4-5')), load_pipe(build_pipeline('claude-sonnet-4-5')))
    assert [(n.id, n.kind) for n in diff.node_changes] == [('llm_1', 'config')]
    assert [(f.path, f.kind) for f in diff.node_changes[0].field_changes] == [('config.model', 'changed')]
    assert diff.edge_changes == []


# 3. Behavior: run the pipeline on an engine and assert on the answer.
async def ask(text):
    async with RocketRideClient(uri=URI, auth=APIKEY) as client:
        task = await client.use(pipeline=build_pipeline())
        try:
            question = Question()
            question.addQuestion(text)
            result = await client.chat(token=task['token'], question=question)
            return result['answers'][0]
        finally:
            await client.terminate(task['token'])


@pytest.mark.skipif(not RUN_MODEL_TESTS, reason='RUN_MODEL_TESTS not set')
@pytest.mark.parametrize(
    'question, must_contain',
    [
        ('Reply with exactly one word: PONG', 'PONG'),
        ('What is 17 + 25? Reply with only the number.', '42'),
    ],
)
def test_pipeline_answers(question, must_contain):
    assert must_contain in asyncio.run(ask(question))


# 4. A pipeline with no model is deterministic, so it can use an exact assertion.
ECHO = {
    'schema': 2,
    'project_id': str(uuid.uuid4()),
    'source': 'webhook_1',
    'components': [
        {
            'id': 'webhook_1',
            'provider': 'rocketride.webhook',
            'config': {'mode': 'Source', 'type': 'rocketride.webhook'},
        },
        {
            'id': 'text_1',
            'provider': 'rocketride.response_text',
            'config': {'laneName': 'text'},
            'input': [{'lane': 'text', 'from': 'webhook_1'}],
        },
    ],
}


@pytest.mark.skipif(not RUN_ENGINE_TESTS, reason='RUN_ENGINE_TESTS not set')
def test_engine_accepts_the_echo_pipeline():
    async def check():
        async with RocketRideClient(uri=URI, auth=APIKEY) as client:
            return await client.validate(pipeline=ECHO)

    assert asyncio.run(check())['errors'] == []


@pytest.mark.skipif(not RUN_ENGINE_TESTS, reason='RUN_ENGINE_TESTS not set')
def test_echo_pipeline_returns_the_text():
    async def run():
        async with RocketRideClient(uri=URI, auth=APIKEY) as client:
            task = await client.use(pipeline=ECHO)
            try:
                result = await client.send(task['token'], 'hello', mimetype='text/plain')
                return result['text'][0].strip()
            finally:
                await client.terminate(task['token'])

    assert asyncio.run(run()) == 'hello'
```

The structure test and the diff test need no engine, so a plain
`pytest -v test_pipelines.py` runs those two and skips the rest; it prints
`2 passed, 4 skipped`.

For the engine tests, start an engine (the VS Code extension runs one, or see
[Run the engine in Docker](/operate/self-hosting/docker)), set
`ROCKETRIDE_URI` and `ROCKETRIDE_APIKEY`, and set `RUN_ENGINE_TESTS=1`.

The model tests also need an Anthropic connection for `llm_1`. Set it up once:

1. Validate the pipeline, so the engine records what its nodes need:

   ```bash
   python -c "import json, test_pipelines; json.dump(test_pipelines.build_pipeline(), open('chat.pipe', 'w'))"
   rocketride validate chat.pipe
   ```

   The first validate reports that `llm_1` needs a connection and exits with
   `1`. That is expected.
2. In Settings > Agent Connections, add an Anthropic connection and choose it
   for `llm_1` of this pipeline. Use the VS Code extension or the RocketRide web
   app connected to the same engine, including one running in Docker (the
   engine serves the web app at its own address, http://localhost:5565 with the
   Docker quickstart). Sign in as the same user and organization as the CLI: a
   pipeline that is not published is listed only to the user who validated it.
3. Validate again; it now reports `valid`.
4. Set `RUN_MODEL_TESTS=1` and run the file.

The choice is kept for the pipeline's `project_id` and the node, which is why
`build_pipeline()` uses a fixed `PROJECT_ID`. A new `project_id` on each run
would never have a connection, and `llm_1` would fail with a missing
credential.

With one wire pointed at a node that does not exist, the structure test fails
and names it:

```text
AssertionError: response_1 reads from unknown node llm_typo
```

## Check changes in review

`rocketride diff` compares two versions of a `.pipe` file and ignores canvas
positions, so a review sees only what changed in behavior. It needs no engine
and exits with `1` when it finds a semantic change, so it works as a CI gate. It
does not compare the top-level `source` key. Test 1 only checks that `source`
names an existing component, so a change from `chat_1` to `llm_1` passes it.
Also compare the old and new `source` values in CI:

```bash
rocketride diff --git main rag.pipe
old=$(git show main:./rag.pipe | jq -e .source) && new=$(jq -e .source rag.pipe) && [ "$old" = "$new" ]
```

The second command needs `jq`. It fails when `jq` is missing, when either file
has no `source`, or when the values differ.

```text
Pipeline diff: 1 node changed

Config
  llm_1
    ~ config.model: claude-haiku-4-5 -> claude-sonnet-4-5
```

The same engine is importable as `rocketride.pipediff` (used in test 2 above).
See [Pipeline Diff](/clients/python/pipe-diff), including a ready CI action.

## Check the wiring on the engine

`client.validate(pipeline=...)` asks the engine to check a pipeline without
starting it. It needs an engine but no model call:

```python
report = await client.validate(pipeline=pipeline)
print(report['errors'])
# [{'ccode': 40, 'message': 'Component text_1 input references unknown component id: webhook_typo'}]
```

## What to assert on a model answer

Do not assert exact wording; a model words the same answer differently on each
run. Assert that the answer contains a fixed token, matches a pattern, or has a
given shape (valid JSON with the keys you need). Use short questions with one
checkable answer, a small model, and short outputs, so the tests stay cheap.

A pipeline with no model in it (parse, chunk, filter, route) is deterministic,
and an exact assertion is fine, as in the echo test.

Keep the behavior tests in their own file, or select them with `-k`, and run
them in a separate CI job from the tests that need nothing.

## Test a node you wrote

Node logic is Python, so it can be unit-tested directly. Nodes also have a
`test` block in `services.json` and a `nodes:test` task; see
[Testing nodes](https://github.com/rocketride-org/rocketride-server/blob/develop/docs/development/nodes/testing.md).

## When a test fails

Start with the earliest node whose output is wrong or empty, because errors
downstream are usually consequences. Re-run with `pipelineTraceLevel='full'`
(terminate the earlier run first, or `use()` returns its live control at the old
level; the result's `reused` must be false) to read each node's output (text is cut at 2,000 UTF-8 bytes; audio, image and video
show only type and size, classifications only a count); `summary` shows sizes
plus the final response, so it can contain the answer. See [Debug a pipeline](/guides/debugging) and
[Observability](/guides/observability).

## Keep pipelines in code

Store the function that builds the pipeline in your repository and test it
there. A `.pipe` file and a Python dict hold the same JSON, so
`json.dump(build_pipeline(), file)` writes a file that `client.use(filepath=...)`
runs. If your team also edits pipelines on the VS Code canvas, commit the
`.pipe` file and let `rocketride diff` keep the two honest.

## Related

- [Pipeline Diff](/clients/python/pipe-diff): semantic diffs and the CI action.
- [Chat](/clients/python/chat): `Question`, `Answer` and `chat()`.
- [Error handling](/guides/error-handling): what a failure looks like at runtime.
