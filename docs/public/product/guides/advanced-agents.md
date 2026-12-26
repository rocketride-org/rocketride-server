---
title: Advanced Agents
sidebar_position: 9
description: Builds on Agents and Tools to cover multi-agent patterns, memory strategies, and safety techniques for production agent pipelines in RocketRide.
---

# Advanced Agents

This page builds on the foundations in [Agents & Tools](/concepts/agents-tools-skills)
to cover multi-agent patterns, memory strategies, and safety techniques for
production agent pipelines.

## Multi-agent hierarchies

A manager agent can invoke a specialist agent as a tool. The specialist is just
another pipeline; it has its own source, its own nodes, and its own response
target. The manager calls it the same way it calls any other tool: by sending a
question and receiving an answer.

```text
manager-pipeline.pipe
  source_1 (webhook)
  agent_1 (agent_rocketride)   ← manager
    ↓ invokes via tool call
    specialist-pipeline.pipe
      source_1 (webhook)
      llm_1 (llm_openai or llm_anthropic)
      target_1 (response)
```

The [`agent_rocketride`](/nodes/agent_rocketride) node supports this pattern
natively: add it as a tool of the manager agent and the manager calls it as
`<nodeId>.run_agent` (see [As a tool](/nodes/agent_rocketride#as-a-tool)). To
call a whole specialist pipeline instead, see [Agent-as-tool via MCP](#agent-as-tool-via-mcp).

This is useful when different specialists need different models, memory, or
tool sets. Keep each specialist pipeline small and single-purpose.

## Parallel tool calls

When an agent's reasoning step identifies multiple independent tool calls, the
engine fans them out concurrently. If the agent decides to search the vector
store AND look up a database row in the same step, both calls happen in
parallel and the results are merged before the next reasoning step.

This behaviour is automatic — no pipeline configuration is required. The
latency of a multi-tool step is bounded by the slowest tool, not the sum of all
tool latencies.

## Agent-as-tool via MCP

The engine's built-in [MCP server](/connect/mcp/http) lets any MCP client build,
validate, run and observe pipelines. Publish your pipeline, and a Claude, Claude
Code or Cursor session can find it with `search`, run it by its address and read
its result, making your pipeline an agent capability in an external system.

To run a pipeline from another RocketRide agent, add a `tool_mcp_client` node to
the consuming agent, choose the Streamable HTTP transport, point it at the
engine's `/mcp` endpoint and set an `rr_` API key as the bearer token. The agent
then gets the engine's five MCP tools (`search`, the three execute tools and
`upload_file`). It runs the specialist pipeline by its address once published,
or passes its definition, or a template saved with `save_template`, to the
`submit` function.

## Memory strategies

An agent's memory node and a conversation's history are different things:

| What you need | How | Lasts |
| --- | --- | --- |
| **Working memory** while the agent answers one question | [`memory_internal`](/nodes/memory_internal), the memory node `agent_rocketride` requires | One question; the run tries to clear it before the answer is sent, so a slow delete delays the answer (a failed delete is logged and the value stays) |
| **Conversation history** across messages | Send earlier messages with each question (`Question.history`). The chat page sends the current question and up to five earlier messages with each question | As long as the caller keeps the history |
| **Facts recalled across many chats** | [`tool_mem0`](/nodes/tool_mem0): the agent calls remember and recall tools | Stored in Mem0; requires a Mem0 account |

The engine does not keep a conversation between messages, and there is no
built-in store for chat history across chats yet. Keep the history in your
application and send it with each question; see
[How agents run](/concepts/how-agents-run#memory-and-conversations).
[`memory_persistent`](/nodes/memory_persistent) is experimental and does not
carry chat history yet.

Send only the history the agent needs: every message in it is sent to the LLM
on every planning step.

## Guardrails in agent pipelines

Place a [`guardrails`](/nodes/guardrails) node on the `answers` lane **between
the agent and the response target** to validate outputs before they reach the
caller:

```text
agent_1 → (answers lane) → guardrails_1 → target_1 (response)
```

A guardrails node checks what passes through it, so this one checks answers
only: the question reaches `agent_1` without passing it, and under every
profile the checks on questions (prompt injection, oversized input) do not
run. To check questions too, add a second `guardrails` node on the
`questions` lane, between the caller and `agent_1`.

On the `questions` lane the node checks a question's text, its context
and, when the question carries its conversation as `messages`,
the last message (its text and tool results). It passes the rest on
unchecked: the question's instructions, its documents and the earlier
conversation (`history`, or the messages before the last). A
[`prompt`](/nodes/prompt) node carries forward the whole question it
receives, so the instructions and documents a caller puts on a question
reach the model through it, and a guardrails node on the `questions` lane
does not check them. The answer they lead to still goes through the checks
of a guardrails node on the `answers` lane before it reaches the caller.

The guardrails node can check for:

- Prompt injection in questions, and PII in answers. **Basic** and **Strict**
  always run both; under **Custom** each has its own switch, on by default,
  and a check that is switched off does not run.
- Harmful content, ungrounded answers and oversized input (the **Strict**
  profile, or each one switched on under **Custom**). Oversized input has no
  switch under Custom: it is checked once **Max input length (chars)** or
  **Max tokens (estimate)** is set above 0, and both are 0 there by default.
- Outputs that fail a format constraint (`json`, `markdown`, `bullet_list` or
  `numbered_list`), set under **Strict** or **Custom**.

What a failed check does is the node's **Policy mode**. Under **Block** (the
Strict profile's default) the node does not pass the question or answer on and
logs a warning naming the rule; the run goes on, and the caller gets no answer
from that output. Under **Warn** (the default of the Basic and Custom profiles)
it logs the warning and passes the output on unchanged; under **Log** it passes
it on. Choose Block when an answer a check fails must never reach the caller.

Block acts only on what a check finds. The ungrounded-answer check compares an
answer with the documents that have reached the node's `documents` lane by the
time the answer is checked. With nothing wired to that lane, or when the
answer arrives before any non-blank document has, the check is skipped and
the answer passes that check, under any policy mode; the node's other checks
still run on it and can still withhold it. Wire the retrieved documents to the
guardrails node as well as the answers, upstream of the answer, so they
arrive first.

The check is a heuristic, not a guarantee. It looks for the words of each
sentence of the answer in the documents and passes over sentences of 10
characters or fewer, so a very short unsupported answer, or one that reuses the
documents' words to say something they do not, can pass with the documents
in hand. Use it to catch answers that drift from the sources, not as proof
that an answer is supported.

## Limiting agent scope

Agents are powerful, but an agent with too many tools becomes hard to reason
about and may make unexpected tool calls. Keep the tool set small and specific:

- Give each agent only the tools it needs for its task.
- Use a `prompt` node to explicitly tell the agent which tools to prefer.
- Use the `max_waves` config (where available) to cap reasoning loops —
  an unbounded loop is a latency and cost risk.

## Related

- [Concepts: Agents & Tools](/concepts/agents-tools-skills): control connections, wiring.
- [MCP Server](/connect/mcp/http): building and running pipelines over MCP.
- [Concepts: Error Handling](/guides/error-handling): handling agent failures.
- [Best Practices](/guides/best-practices): agents vs. direct LLM calls.
