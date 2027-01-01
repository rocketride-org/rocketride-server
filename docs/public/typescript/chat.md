---
title: "Chat (TypeScript SDK)"
sidebar_label: Chat
sidebar_position: 7
description: "Ask a pipeline questions from TypeScript: build a Question, send it with chat({ token, question }), and read the answers list."
---

# Chat

Conversational pipelines: build a `Question`, send it with `client.chat()`, and
parse the response with `Answer`. Class tables in the
[API reference](/clients/typescript/reference#question).

Chat is the conversational lane: it works against `chat`, `webhook`, and
`dropper` pipeline sources. Under the hood the
client opens a pipe with MIME type `application/rocketride-question`, writes the
serialized `Question`, closes the pipe, and returns the server result.

## Build a Question

```typescript
import { Question } from 'rocketride';

const question = new Question({ expectJson: true });
question.addInstruction('Format', 'Return a JSON object with keys: summary, keywords.');
question.addExample('Summarize X', { summary: '...', keywords: ['a', 'b'] });
question.addQuestion('Summarize the main points and list keywords.');
```

If you send the same question again and again with only its context, documents,
goals or questions changing (an agent loop does), set `question.cachePrefix = true`.
A provider that supports prompt caching (the Anthropic node, and Claude models on
the Bedrock node) may then cache the unchanging start of the prompt; other
providers ignore the flag.

`new Question({ type?, filter?, expectJson?, cachePrefix?, role? })` — `QuestionType` is one of
`QUESTION`, `SEMANTIC`, `KEYWORD`, `GET`, `PROMPT` (default `QUESTION`). Steer the
model with `addInstruction`, `addExample`, `addContext`, `addHistory` (for
multi-turn), `addDocuments`, `addGoal`, and `addQuestion`.

## Send it

```typescript
const response = await client.chat({ token, question });
```

`chat({ token, question, onSSE? })` takes one options object. `token` is the
control id from `use()` or `submit()`, or the pipeline's address. The optional `onSSE` callback streams
server-sent events (token-by-token output) as they arrive. The final answer is in
the result body.

## Parse the response with Answer

`Answer` extracts structure from AI text, which often arrives wrapped in markdown
or code fences. The client does **not** attach an `Answer` to the result — you read
the entry under `answers` with `Answer.fromResult`:

```typescript
import { Answer } from 'rocketride';

const answer = Answer.fromResult(response);
if (answer.error) throw new Error(answer.error.message);
const structured = answer.isJson() ? answer.getJson() : answer.getText();
```

Semantics worth knowing:

- `new Answer(expectJson = false)` — construct with `true` when you asked the model
  for JSON; `setAnswer()` then validates/parses the content as JSON.
- `isJson()` returns the `expectJson` flag the `Answer` was constructed with — it
  does **not** inspect the content.
- `getJson()` returns the parsed JSON and **throws** if the stored answer is not
  JSON-compatible; `getText()` returns plain text.
- `Answer.parsePython(value)` (static) extracts Python code from a code block.

A complete chat program is [example 6](/clients/typescript/examples#6-chat-question-with-instructions-and-examples-parse-json-answer).

## The answer entry, and how it may change

`Answer.fromEntry(entry)` reads one entry under a result's `answers` key
(`Answer.fromResult(result)` reads the last one). A server of this release
writes one of two forms:

- **The items form:** `{ answer: [items], expectJson, tokens, stopReason?, error? }`,
  each item `{ type, value }`. A failed call has `answer: []` and
  `error: { code, message, reason? }`.
- **The turn form**, for an answer in turn mode: `{ message, stopReason?, error?, tokens? }`,
  where `message` is the assistant turn (`role: 'assistant'`).

`fromEntry` reads these two forms and nothing else. Anything else, such as the
string, JSON value, turn error `{ error, tokens }` or Answer dump from before
items that an earlier version wrote, is refused with an `Error` that begins
`not an answer of this release` and names what it found (a string, a list, an
object with neither `answer` and `expectJson` nor a `message` object). An entry
holding `answer` and `expectJson` is always read as the items form, never as a
plain JSON answer. Conversations and traces saved by an earlier version do not
open as answers: the Playground and the trace view show each such answer as one
line saying an earlier version saved it.

The answer may grow within protocol 2, and a client of this release reads what a
newer server writes:

- An entry is told by its shape: the items form by `answer` (a list of
  `{ type, ... }` objects) beside `expectJson`, else the turn form by a
  `message` object. The turn form reads `message`, `stopReason`, `error` and
  `tokens` alone. A key the client does not know is ignored, inside `error` and
  inside a message's known content block too. A `message` with no `role` is the
  assistant's.
- A `stopReason`, `error.code` or `error.reason` the client does not know is kept
  as it came. `StopReason` and `AnswerError['code']` take any string beside the
  values they name, so compare with the values you handle and never treat the
  named ones as all there are; an unknown code is still a failure. A value of the
  wrong kind (a `stopReason` that is no string) is refused.
- An item type the client does not know is kept (`isKnownItem(item)` is false)
  and skipped by `getText()`, `getJson()`, `media()` and `toolCalls`. A content
  block of a type the client does not know is kept in a turn's `message` as an
  `UnknownBlock`, every field as it came, so `addMessage` sends it back unchanged;
  `items()` gives it as an `UnknownItem` of type `block` whose value is the block.
  Because of that open member, narrow a block with `isTextBlock`,
  `isToolCallBlock` or `isReasoningBlock`, not on `type` alone. A block that is no
  object with a string `type`, or a `tool_result` block in an assistant turn, is
  refused.
- A value of the wrong kind is refused with an `Error` whose sentence names the
  field, the same sentence the Python SDK gives: an `expectJson` that is not
  `true` or `false`; a `stopReason` that is not a string; an `error` that is not
  an object, or whose `code`, `message` or `reason` is not a string; `tokens` that
  is not an object; a `message` that is not an object, whose `role` is not
  `assistant`, or whose `content` is neither a string nor a list; and in that
  list a block that is not an object with a string `type`, a `text` block without
  its text, a `tool_call` block without a non-empty `id` and `name` or whose
  `args` are neither an object nor a string, a `reasoning` block whose `text` is
  not a string, and a `tool_result` block. A `reasoning` block without `text` or
  `state` reads with `text` `''` and `state` `null`.
- Adding a key, an item type, a block type, a stop reason, an error code or a
  reason stays within protocol 2. Renaming or removing one, or giving one a new
  meaning, raises the [protocol version](/connect/websocket#protocol-version); a
  turn `message` with no `content` is such a removal, and is refused.

## Native tool calling

Put the conversation in `messages` to send it as real model turns, with tools
the model can call. A non-empty `messages` is turn mode. The model answers with
a message you append unchanged, a stop reason, and any tool calls. You run the
tools and send each result back under the call's `id`.

```typescript
import { Answer, Question } from 'rocketride';

const question = new Question({ role: 'You file GitHub issues.' });
question.tools = [{ name: 'github.create_issue', description: 'Create an issue.', inputSchema: schema }];
question.addMessage({ role: 'user', content: 'File an issue about the flaky test.' });
for (let turn = 0; turn < MAX_TURNS; turn++) {
	const answer = Answer.fromResult(await client.chat({ token, question }));
	if (answer.error) throw new Error(answer.error.message);
	question.addMessage(answer.message!);
	if (answer.stopReason !== 'tool_use') {
		console.log(answer.getText());
		break;
	}
	for (const call of answer.toolCalls) {
		try {
			question.addToolResult(call.id, await runTool(call.name, call.args));
		} catch (e) {
			question.addToolResult(call.id, String(e), true);
		}
	}
}
```

Treat each call as untrusted input: a document or a tool result can carry a
prompt injection. Keep a turn limit, and have `runTool` refuse a name you did
not send and arguments that do not match the tool's `inputSchema`.

- Tool names stay yours, dots included. The engine maps them to names the
  provider accepts and maps calls back.
- `call.args` is an object, or the raw string when the model's arguments were
  not valid JSON. Answer a string with `addToolResult(call.id, '...', true)`.
- The system prompt is `role`, instructions and examples. Context, documents and
  goals are added to the last user message. Retrieval nodes take their query from
  `questions`, which turn mode rejects, so pass retrieved text in `context` yourself.
  `history`, `questions` and `expectJson` are rejected in turn mode.
- Before the LLM node, a prompt node keeps the conversation and tools and adds its
  instructions to the system prompt, and a guardrails node checks the text and tool
  results of the last user message. Agent nodes read `questions`, so they do not
  take a turn.
- Reasoning blocks in `answer.message` carry provider state. Keep them as they
  are; the next request needs them.
- With `cachePrefix: true`, the Anthropic node caches the system prompt and the
  conversation so far.
- The Anthropic, OpenAI and OpenAI-Compatible API nodes support turn mode. Any
  other LLM node answers with `answer.error.code === 'tools_unsupported'` before
  calling its model. Two tool names that become the same provider name get
  `invalid_request`: rename one rather than retry. A Question that breaks a turn
  rule (for example a last message from the assistant, after a `max_tokens` stop)
  is never sent: `client.chat()` throws an `Error` that names the rule.
- `toDict()` sends `messages` and `tools` only when set, so other questions go
  out exactly as before. An engine older than turn mode ignores `messages` and
  answers a near-empty prompt as text, so `fromResult` returns a text `Answer`
  with no `message`.
