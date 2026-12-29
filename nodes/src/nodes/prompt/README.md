# prompt

A RocketRide transformation node that merges multiple pipeline inputs into a single enriched question before it reaches an LLM or agent.

## What it does

Assembles a structured `Question` object from multiple pipeline inputs and emits it downstream. This is the primary mechanism for injecting retrieved documents, extracted text, and table content into a question before it reaches an LLM or agent node. A question arriving on the `questions` lane is carried forward whole (its items, its conversation, context, documents, instructions, examples and goals, and its role, `expectJson`, filter, type and `mediaReturn`), so prompt nodes can be chained and joined; the rules are under Notes.

Use Prompt instead of Question when a downstream LLM needs a question together
with instructions or accumulated context. Use Question when text only needs to
be converted into a question without assembling a prompt.

## Lanes

| Lane in     | Lane out    | Description                                                                       |
| ----------- | ----------- | --------------------------------------------------------------------------------- |
| `documents` | (none)      | Added to the `### Documents:` section of the prompt                               |
| `text`      | (none)      | Added to the `### Context:` section of the prompt                                 |
| `table`     | (none)      | Added to the `### Context:` section of the prompt                                 |
| `questions` | `questions` | Collects question inputs with the context, documents and instructions they carry; emits the fully assembled question when the node is flushed |

## Configuration

The default profile supplies one detailed-response instruction. Most pipelines
only need to change the setting when their downstream model needs a different
role, format, or response constraint.

### Instructions

Each instruction is added with the name `User Instruction`; when multiple instructions are configured they are numbered (`User Instruction 1`, `User Instruction 2`, and so on). A single string value is also accepted and treated as a one-element list.

Use a short, specific instruction when the retrieved context already states
the task. Add separate instructions when their order matters; they are added in
their configured order, after every instruction the received questions carried,
and are rendered before the collected context and question.

## Requirements

The node is marked GPU-capable in its metadata, but its implementation only
assembles a `Question` object and does not load or call a model itself. Any
hardware requirement comes from the downstream LLM or agent that consumes the
result.

## Notes

### Merging and emitting

Each input lane maps to a different section of the rendered prompt. Inputs are collected as they arrive; the fully assembled question is not emitted until the node is flushed, at which point all accumulated inputs are merged with the configured instructions and the enriched question is emitted on the `questions` lane.

If no `instructions` are configured, the default profile supplies a single instruction: `"Please provide a detailed and helpful response to the following question:"`. If an error occurs during the merge, the node logs the error and the enriched question is not emitted. A node that received nothing during the object emits nothing.

### Questions are carried whole

A question arriving on the `questions` lane is carried forward whole, whoever put
its parts there: its questions, its items (text with an image, audio or video), its
conversation (history, whose entries hold text or items, or messages and tools),
its context, documents, instructions, `examples` and `goals`, and its `role`,
`expectJson`, `filter`, `type` and `mediaReturn`. A client's question (a `chat()` question with its
own instructions, context, documents, role or filter) reaches the next node with all
of them; so does a question an upstream node built or added to. So prompt nodes
chain (prompt → prompt) and join (two prompt branches → one prompt):

- Items keep the order they arrived in; this node's own instructions are added after
  every instruction it received, so a downstream prompt refines what came before it.
- An item already held from an earlier input is held once: a context string, a
  document, an instruction (title and text), an example (given and result) or a goal
  equal to one already held is not added again, so two branches that carry the same
  input give the join one copy of it. This applies to the node's own instructions
  too. Within one question nothing is dropped.
- A turn has one conversation: the history, or the messages and tools, come from the
  first question that has them.
- A question has one `role`, `expectJson`, `filter`, `type` and `mediaReturn`: where
  two questions differ in one of them, the first value received wins. A field left at
  the Question default (no role, `expectJson` false, the default filter, type
  `question`, no `mediaReturn`) is no
  value, so a later question that sets it is the first value received; when no
  question sets it, the emitted question keeps the default. The node has no setting
  of its own for these.
- A question that carries only context, documents or instructions is input: a join
  fed by two prompt branches emits.

Every item it received reaches the model, so a chain of prompt nodes sends more
context (and uses more tokens) than its last node alone would.

### Rendered prompt structure

When the question is consumed by an LLM or agent, it is rendered in this order:

```
[the role a received question carried]

### System Instructions:
    1) **JSON Response Format**: [only when a received question set expectJson]
    2) **[title]**: [each instruction a received question carried, in arrival order]
    3) **User Instruction**: [your configured instructions]

### Examples:
    [the examples the received questions carried, in arrival order]

### Conversation History:
    [the history a received question carried]

### Context:
    1) [context a received question carried, and text or table content, in arrival order]

### Documents:
    Document 1) Content: [documents a received question carried, and the documents lane, in arrival order]

### Ultimate Goal:
    1) [the goals the received questions carried, in arrival order]

### Current Task:
    [question text from questions lane]
```

A turn-mode question (one with `messages`) is sent as provider turns instead: the
role, instructions and examples, in the same order, are the system prompt, and the
context, documents and goals are added to the last user message. The `filter` and
`type` are not rendered: a store after the prompt searches with them.

---

### Typical use

The most common use is passing retrieved documents or extracted text alongside a question into an agent or LLM, giving it context it would not otherwise have.

**RAG into an LLM:**

```
           ┌──→ vector store ──→ documents ─┐
source ────┤                                ├──→ Prompt ──→ LLM
           └──────────────── questions ─────┘
```

**Passing context to an agent:**

```
text extractor ──→ text ──────────────────┐
vector store ───→ documents ──────────────┤
                                          ├──→ Prompt ──→ agent
source ─────────→ questions ──────────────┘
```

---

<!-- ROCKETRIDE:GENERATED:PARAMS START -->
<!-- Generated by nodes:docs-generate. Do not edit by hand. -->

## Schema

| Field | Type | Description | Default |
|---|---|---|---|
| `instructions` | `array<string>` | **Instructions**<br/>Multiple instructions to add to questions before sending to LLM | `["Please provide a detailed and helpful response to the following question:"]` |

## Source

[<svg viewBox="0 0 16 16" width="15" height="15" fill="currentColor" aria-hidden="true" style="vertical-align:-0.15em;margin-right:0.35em"><path d="M8 0C3.58 0 0 3.58 0 8c0 3.54 2.29 6.53 5.47 7.59.4.07.55-.17.55-.38 0-.19-.01-.82-.01-1.49-2.01.37-2.53-.49-2.69-.94-.09-.23-.48-.94-.82-1.13-.28-.15-.68-.52-.01-.53.63-.01 1.08.58 1.23.82.72 1.21 1.87.87 2.33.66.07-.52.28-.87.51-1.07-1.78-.2-3.64-.89-3.64-3.95 0-.87.31-1.59.82-2.15-.08-.2-.36-1.02.08-2.12 0 0 .67-.21 2.2.82.64-.18 1.32-.27 2-.27.68 0 1.36.09 2 .27 1.53-1.04 2.2-.82 2.2-.82.44 1.1.16 1.92.08 2.12.51.56.82 1.27.82 2.15 0 3.07-1.87 3.75-3.65 3.95.29.25.54.73.54 1.48 0 1.07-.01 1.93-.01 2.2 0 .21.15.46.55.38A8.013 8.013 0 0016 8c0-4.42-3.58-8-8-8z"/></svg> View source](https://github.com/rocketride-org/rocketride-server/tree/develop/nodes/src/nodes/prompt)
<!-- ROCKETRIDE:GENERATED:PARAMS END -->
