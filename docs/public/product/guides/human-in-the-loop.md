---
title: Human Approval and Review Loops
description: "Approvals and review loops in RocketRide today: the pause lives in your application, and a verify_tool check can hold an agent's done answer."
---

# Human approval and review loops

RocketRide does not pause a run and wait for a person inside the pipeline.
There is no approval node, no pause and resume, and no checkpoint. The pause
lives in your application, which keeps the decision outside the model and the
audit trail in your own system. Four patterns work today, and
[Loops, state and approval](#loops-state-and-approval) puts a review loop and
a person's approval together in one runnable pipeline.

## 1. Propose, approve, execute

Give the model no tool that changes anything. Ask it to propose the action as
JSON, show the proposal to a person, and run the action in your own code only
after approval.

```python
import asyncio
import json

from rocketride import RocketRideClient
from rocketride.schema import Answer, Question

PIPELINE = {
    'schema': 2,
    'project_id': 'review-example',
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
            'provider': 'rocketride.response',
            'config': {},
            'input': [{'lane': 'answers', 'from': 'llm_1'}],
        },
    ],
}


def ask_reviewer(proposal):
    """Replace with your Slack button, web form or ticket queue."""
    print('Proposed:', json.dumps(proposal))
    return input('Approve? [y/N] ').strip().lower() == 'y'


def issue_refund(order_id, amount_usd):
    print(f'Refunded {amount_usd} USD on order {order_id}')


async def main():
    async with RocketRideClient() as client:
        task = await client.use(pipeline=PIPELINE)

        question = Question(expectJson=True)
        question.addInstruction(
            'Format',
            'Reply with only JSON: {"action": "issue_refund", "order_id": string, '
            '"amount_usd": number, "reason": string}',
        )
        question.addQuestion('Customer says order A-1001 arrived damaged. Propose a refund of 45 dollars.')
        result = await client.chat(token=task['token'], question=question)
        answer = Answer(expectJson=True)
        answer.setAnswer(result['answers'][0])
        proposal = answer.getJson()
        await client.terminate(task['token'])

        if proposal.get('action') == 'issue_refund' and ask_reviewer(proposal):
            issue_refund(proposal['order_id'], proposal['amount_usd'])
        else:
            print('Rejected. Nothing ran.')


asyncio.run(main())
```

Illustrative output, answering `y` and then `n` (the model's wording can differ):

```text
Proposed: {"action": "issue_refund", "amount_usd": 45, "order_id": "A-1001", "reason": "Order arrived damaged"}
Approve? [y/N] Refunded 45 USD on order A-1001

Proposed: {"action": "issue_refund", "amount_usd": 45, "order_id": "A-1001", "reason": "Order arrived damaged"}
Approve? [y/N] Rejected. Nothing ran.
```

The model key is not part of the pipeline: `llm_1` names a connection called
`Anthropic`, and you, your home team or your workspace must have an Anthropic
connection by that name. Add one in Settings > Agent Connections if none is
there. Before the first run, validate the pipeline once by running this in place
of `asyncio.run(main())`:

```python
async def check():
    async with RocketRideClient() as client:
        print(await client.validate(pipeline=PIPELINE))


asyncio.run(check())
```

Its `credentials` entry for `llm_1` has `status` `bound` when the name finds a
connection you may use; otherwise its `message` says why (such as
`no Anthropic connection called "Anthropic" is available to you`). Once it is
`bound`, run the example.

The example stops the pipeline before it asks the person, because the decision
does not need it. A pipeline started with `use()` stops by itself after its idle
`ttl`, so one left running through a slow decision could be gone when you call
`terminate()`.

## 2. Approve each tool call

With native tool calling, the model's tool calls come back to your code before
anything runs. Your code asks the person, runs the tool or answers with an
error to reject it, and sends the result back. The loop is described under
[Native tool calling](/clients/python/chat#native-tool-calling). Only the
Anthropic, OpenAI and OpenAI-Compatible LLM nodes support it; any other LLM node
answers with the error code `tools_unsupported`. It also needs an engine that
includes native tool calling; an engine without it answers as plain text, so
check the version your engine runs.

## 3. Approval in a workflow tool

Use [`tool_n8n`](/nodes/tool_n8n) in async mode with n8n's Wait node, which
holds the call until a person acts or the node's `asyncTimeout` runs out (120
seconds by default, at most 3600). Set the n8n Webhook node to respond
immediately: if it waits for the workflow to finish, the call waits under
`syncTimeout` (30 seconds by default) instead and can time out before anyone
approves. For an agent, raise its `tool_timeout` (300
by default) as well. An approval that comes later does not reach the run, but the n8n workflow still
resumes and does the approved action, so a retried run can trigger it twice.
Send a stable request ID with the call, have the workflow record it before the
Wait node, and skip a request whose ID it has already seen, whether that request
is still waiting or done. See
[Human-in-the-loop (approvals)](/connect/n8n#human-in-the-loop-approvals).

## 4. Review loops inside an agent

[`agent_rocketride`](/nodes/agent_rocketride) has settings that put a
check on its own loop (see [How agents run](/concepts/how-agents-run)):

| Setting | Effect |
| --- | --- |
| `verify_tool` | Names a connected tool that checks the work. The agent cannot finish with `done` until the check has passed after its last change (a run that calls no other tool needs no check), but it still answers at `max_waves`. What counts as a failed check, and what the rule does not guarantee, is under [The check tool](/concepts/how-agents-run#the-check-tool). |
| `verify_args` | The exact arguments of the check, as JSON text. Set it when the check tool can also change things, such as a code runner. |
| `require_tool_call` | Refuses an answer from a run that called no real tool. |
| `max_waves` | The most rounds the agent may take. At the limit it writes a best-effort answer and stops with the reason `max_waves`. |

```python
CHECKED = {
    'verify_tool': 'py_2.execute',
    'verify_args': json.dumps({'code': "assert 17 * 23 == 391\nresult = 'check passed'"}),
    'max_waves': 6,
}
```

Here `py_2` is a second `tool_python` node wired to the agent as a tool, and
`py_1` does the work. Asked to compute 17 times 23, the agent is expected to
call `py_1.execute`, then `py_2.execute`, then finish with the stop reason
`done`. With `max_waves` set to 1 and a question that needs two rounds, it stops
after one with the stop reason `max_waves` and a best-effort answer.

This check asserts a fixed fact, so it only shows the wiring; a real check reads
what the work produced, such as running the tests of the code the agent changed.

One agent can also call another as a tool, so a reviewer agent can check a
writer agent's work; see
[Handing work to other agents](/concepts/how-agents-run#handing-work-to-other-agents).
`review-loop.pipe` in [Agent Templates](/examples/agent-templates) is a
runnable version: an editor agent has a writer agent draft and a reviewer agent
check the draft. The editor's instructions tell it to stop when the reviewer
replies ACCEPT or after three reviews; the only limit the engine enforces is
each agent's `max_waves`. `booking.pipe` there is told to return a booking
record only when the message contains `CONFIRMED: yes`. That is an instruction
to the model, not an approval step: the run does not pause to ask a person, and
anyone who can send the message can type the phrase.

## Loops, state and approval

This section puts the three together in one runnable example: a loop that
drafts, critiques and revises inside a run, state that your code carries from
one run to the next, and a person who approves the result or sends it back.

### The loop: draft, critique, revise

The pipeline below is
[`review-loop.pipe`](https://github.com/rocketride-org/rocketride-server/blob/develop/examples/agent-templates/review-loop.pipe)
from [Agent Templates](/examples/agent-templates). An editor agent calls a
writer agent for a draft, a reviewer agent for a critique, and the writer again
to revise, until the reviewer replies `ACCEPT` or three reviews have run. The
writer and the reviewer are `agent_rocketride` nodes wired to the editor as
tools, and all three share one model node and one memory node.

```json
{
	"components": [
		{
			"id": "chat_1",
			"provider": "rocketride.chat",
			"config": {
				"hideForm": true,
				"mode": "Source",
				"type": "rocketride.chat"
			}
		},
		{
			"id": "editor_1",
			"provider": "rocketride.agent_rocketride",
			"config": {
				"instructions": [
					"You run a write-and-review loop with two agents. Call writer_1.run_agent with the brief to get a first draft. Then call reviewer_1.run_agent with a query that holds the brief and the draft, labeled 'Brief:' and 'Draft:'. Do the same for every later review.",
					"The reviewer replies 'ACCEPT' or 'REVISE:' followed by feedback. If it replies REVISE, call writer_1.run_agent again with the previous draft and the feedback, then review the new draft.",
					"Stop when the reviewer replies ACCEPT or after 3 reviews, whichever comes first. Final answer: the last draft, then a line 'Reviews: <number> (accepted)' or 'Reviews: 3 (not accepted, limit reached)'."
				],
				"max_waves": 12
			},
			"input": [
				{
					"lane": "questions",
					"from": "chat_1"
				}
			]
		},
		{
			"id": "writer_1",
			"provider": "rocketride.agent_rocketride",
			"config": {
				"instructions": [
					"You are a writer. Write the text the brief asks for, in plain English. When you are given a draft and feedback, return a revised draft that addresses every point. Return only the draft."
				],
				"max_waves": 8,
				"agent_description": "Writer. Give it a brief, or a previous draft plus reviewer feedback, and it returns a draft."
			},
			"control": [
				{
					"classType": "tool",
					"from": "editor_1"
				}
			]
		},
		{
			"id": "reviewer_1",
			"provider": "rocketride.agent_rocketride",
			"config": {
				"instructions": [
					"You are a strict reviewer. Check the draft against the brief for accuracy, clarity and length (at most 60 words). If it is good, reply with exactly 'ACCEPT'. Otherwise reply 'REVISE:' followed by at most three specific changes."
				],
				"max_waves": 8,
				"agent_description": "Reviewer. Give it a draft; it replies ACCEPT or REVISE with feedback."
			},
			"control": [
				{
					"classType": "tool",
					"from": "editor_1"
				}
			]
		},
		{
			"id": "llm_1",
			"provider": "rocketride.llm_anthropic",
			"config": {
				"model": "claude-haiku-4-5"
			},
			"control": [
				{
					"classType": "llm",
					"from": "editor_1"
				},
				{
					"classType": "llm",
					"from": "writer_1"
				},
				{
					"classType": "llm",
					"from": "reviewer_1"
				}
			]
		},
		{
			"id": "memory_1",
			"provider": "rocketride.memory_internal",
			"config": {},
			"control": [
				{
					"classType": "memory",
					"from": "editor_1"
				},
				{
					"classType": "memory",
					"from": "writer_1"
				},
				{
					"classType": "memory",
					"from": "reviewer_1"
				}
			]
		},
		{
			"id": "response_answers_1",
			"provider": "rocketride.response_answers",
			"config": {
				"laneName": "answers"
			},
			"input": [
				{
					"lane": "answers",
					"from": "editor_1"
				}
			]
		}
	],
	"project_id": "template-review-loop",
	"schema": 2,
	"version": 1
}
```

The three-review stop is an instruction to the editor. The limit the engine
enforces is each agent's `max_waves`: at that limit an agent ends with a
best-effort answer and the stop reason `max_waves`.

### The state: what lasts and where

| State | Where it lives | How long |
| --- | --- | --- |
| Drafts and reviews inside one run | The agents' keyed memory in `memory_1` | Until the run ends: each run stores its keys under its own prefix and clears them at the end |
| The draft, the feedback and the decision between runs | Your code, or the system it writes to | As long as you keep it |
| A conversation across questions | Your code: send the earlier turns with each question | As long as you keep it |

Nothing in the pipeline keeps a draft for the next run. `memory_internal` is
scratch space for one instance, and `memory_persistent` stores nothing yet
because a question cannot carry its `session_id`. So the approval step below
keeps the draft and the feedback itself and puts them in the next question.

### The approval: a person decides between runs

This script runs the loop, shows the result to a person, and either stops on
approval or starts the next round with the person's feedback in the question.
Save the pipeline above as `review-loop.pipe` next to it:

```python
import asyncio

from rocketride import Question, RocketRideClient

BRIEF = 'Write a 40-word product blurb for a reusable water bottle. It must mention that it keeps drinks cold for 24 hours.'


async def run_loop(client, text):
    task = await client.use(filepath='review-loop.pipe')
    try:
        question = Question()
        question.addQuestion(text)
        result = await client.chat(token=task['token'], question=question)
        return result['answers'][0]
    finally:
        await client.terminate(task['token'])


async def main():
    async with RocketRideClient() as client:
        text = BRIEF
        for round_number in range(1, 4):
            draft = await run_loop(client, text)
            print(f'--- Round {round_number} ---')
            print(draft)
            feedback = input('Press Enter to approve, or type what to change: ').strip()
            if not feedback:
                print('Approved.')
                return
            text = f'Brief: {BRIEF}\nPrevious draft: {draft}\nA person asked for these changes: {feedback}'
        print('Stopped after 3 rounds without approval.')


asyncio.run(main())
```

Each round is a new run, so the script stops the pipeline before it waits for
the person. A pipeline left running through a slow decision can stop on its
idle `ttl`. The next round starts from what the script kept, the brief, the
last draft and the feedback, which is the only state that crosses rounds.

The model key is a connection, as in the first example: validate the pipeline
once (`rocketride validate review-loop.pipe`), add an Anthropic connection in
Settings > Agent Connections, choose it for `llm_1`, and validate again before
the first run.

## What is not built in

- Pause and resume inside a run, and checkpoints. If the engine stops, the run
  is lost and you start it again.
- An approval node. The `guardrails` node blocks by rule; it does not ask a
  person.

## Related

- [How agents run](/concepts/how-agents-run)
- [Advanced agents](/guides/advanced-agents)
- [Agent Templates](/examples/agent-templates)
