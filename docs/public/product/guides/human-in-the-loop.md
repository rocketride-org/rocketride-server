---
title: Human Approval and Review Loops
description: What works today for approvals and review loops, and what does not. The pause lives in your application; inside a run, an agent can be forced to pass a check before it answers.
---

# Human approval and review loops

RocketRide does not pause a run and wait for a person inside the pipeline.
There is no approval node, no pause and resume, and no checkpoint. The pause
lives in your application, which keeps the decision outside the model and the
audit trail in your own system. Four patterns work today.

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
    'project_id': 'review-example',
    'source': 'chat_1',
    'components': [
        {'id': 'chat_1', 'provider': 'chat', 'config': {}},
        {
            'id': 'llm_1',
            'provider': 'llm_anthropic',
            'config': {'profile': 'claude-haiku-4-5', 'claude-haiku-4-5': {'apikey': '${ROCKETRIDE_ANTHROPIC_KEY}'}},
            'input': [{'lane': 'questions', 'from': 'chat_1'}],
        },
        {'id': 'response_1', 'provider': 'response', 'config': {}, 'input': [{'lane': 'answers', 'from': 'llm_1'}]},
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

        if ask_reviewer(proposal):
            issue_refund(proposal['order_id'], proposal['amount_usd'])
        else:
            print('Rejected. Nothing ran.')
        await client.terminate(task['token'])


asyncio.run(main())
```

Real output, answering `y` and then `n`:

```text
Proposed: {"action": "issue_refund", "amount_usd": 45, "order_id": "A-1001", "reason": "Order arrived damaged"}
Approve? [y/N] Refunded 45 USD on order A-1001

Proposed: {"action": "issue_refund", "amount_usd": 45, "order_id": "A-1001", "reason": "Order arrived damaged"}
Approve? [y/N] Rejected. Nothing ran.
```

The `apikey` line is for engines that read a model key from the pipeline. Where
the engine takes the key from a connection instead, remove the `{'apikey': ...}`
value so the entry reads `'claude-haiku-4-5': {}` and choose a connection for
the `llm_1` node in Settings > Agent Connections.

Keep the pipeline running while the person decides. A pipeline started with
`use()` stops after its `ttl`, so size `ttl` for the wait.

## 2. Approve each tool call

With native tool calling, the model's tool calls come back to your code before
anything runs. Your code asks the person, runs the tool or answers with an
error to reject it, and sends the result back. The loop is described under
[Native tool calling](/clients/python/chat#native-tool-calling). It needs an
engine that includes native tool calling; an engine without it answers as plain
text, so check the version your engine runs.

## 3. Approval in a workflow tool

Use [`tool_n8n`](/nodes/tool_n8n) in async mode with n8n's Wait node, which
holds the call until a person acts or the node's `asyncTimeout` runs out (120
seconds by default, at most 3600). For an agent, raise its `tool_timeout` (300
by default) as well. An approval that comes later does not reach the run, but the n8n workflow still
resumes and does the approved action, so a retried run can trigger it twice.
Send a stable request ID with the call and have the workflow skip a request it
already handled. See
[Human-in-the-loop (approvals)](/connect/n8n#human-in-the-loop-approvals).

## 4. Review loops inside an agent

[`agent_rocketride`](/nodes/agent_rocketride) has settings that put a
check on its own loop (see [How agents run](/concepts/how-agents-run)):

| Setting | Effect |
| --- | --- |
| `verify_tool` | Names a connected tool that checks the work. After any other tool call, the agent must call it again until it does not fail before it may finish with `done`; a run that calls only the check may finish with `done` after a failing check and report what it found, so read the check result too; a check fails when the call errors or reports failure (for `tool_python`, a failed assert). At `max_waves` it still answers. |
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
`py_1` does the work. Asked to compute 17 times 23, the agent called
`py_1.execute`, then `py_2.execute`, then finished with the stop reason `done`.
With `max_waves` set to 1 and a question that needs two rounds, it stopped after
one with the stop reason `max_waves` and an answer that said the work was
incomplete.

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

## What is not built in

- Pause and resume inside a run, and checkpoints. If the engine stops, the run
  is lost and you start it again.
- An approval node. The `guardrails` node blocks by rule; it does not ask a
  person.

## Related

- [How agents run](/concepts/how-agents-run)
- [Advanced agents](/guides/advanced-agents)
- [Agent Templates](/examples/agent-templates)
