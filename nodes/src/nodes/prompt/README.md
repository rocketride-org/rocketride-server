# prompt

A RocketRide transformation node that merges multiple pipeline inputs into a single enriched question before it reaches an LLM or agent.

## What it does

Assembles a structured `Question` object from multiple pipeline inputs and emits it downstream. This is the primary mechanism for injecting retrieved documents, extracted text, and table content into a question before it reaches an LLM or agent node.

Each input lane maps to a different section of the rendered prompt. Inputs are collected as they arrive; the fully assembled question is not emitted until the node is flushed, at which point all accumulated inputs are merged with the configured instructions and the enriched question is emitted on the `questions` lane.

If no `instructions` are configured, the default profile supplies a single instruction: `"Please provide a detailed and helpful response to the following question:"`. If an error occurs during the merge, the node logs the error and the enriched question is not emitted. A node that received nothing during the object emits nothing.

### Prompt nodes compose

A question arriving on the `questions` lane is carried forward: its questions, its
conversation (history, or messages and tools), and the context, documents and
instructions an upstream node attached to it. So prompt nodes chain (prompt → prompt)
and join (two prompt branches → one prompt):

- What the caller attached to the question they sent (the instructions, context and
  documents on a `chat()` question) is not carried by a prompt node. The caller's
  question text and conversation are. In a published `chat → prompt → LLM` agent the
  caller therefore cannot put instructions ahead of the publisher's. Items a node adds
  to the caller's question are carried: in `chat → search → prompt → LLM` the
  documents the search attached reach the model. An LLM or agent node that receives
  the caller's question directly still sees all of it. The rule is kept only for
  what arrives on a question: documents on the `documents` lane are added whoever
  first supplied them, so in `chat → rerank → prompt` (Hybrid Rerank or Cohere
  Rerank wired to this node's `documents` lane) the caller's documents, ranked by
  the rerank node, reach the model in the prompt's Documents section.

- Upstream items come first, in the order they arrived; this node's own instructions
  are added after them, so a downstream prompt refines what came before it.
- An item held twice is held once: a context string, a document or an instruction
  (title and text) equal to one already held is not added again, so two branches that
  carry the same input give the join one copy of it. This applies to the node's own
  instructions too.
- A question that carries only context, documents or instructions is input: a join
  fed by two prompt branches emits.

Every upstream item reaches the model, so a chain of prompt nodes sends more context
(and uses more tokens) than its last node alone would.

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
their configured order, after any instructions an upstream prompt attached, and
are rendered before the collected context and question.

## Requirements

The node is marked GPU-capable in its metadata, but its implementation only
assembles a `Question` object and does not load or call a model itself. Any
hardware requirement comes from the downstream LLM or agent that consumes the
result.

## Notes

### Rendered prompt structure

When the question is consumed by an LLM or agent, it is rendered in this order:

```
### System Instructions:
    1) **User Instruction**: [your configured instructions]

### Context:
    1) [text or table content from text/table lanes]

### Documents:
    Document 1) Content: [document content from documents lane]

### Current Task:
    [question text from questions lane]
```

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
| `instructions` | `array` | **Instructions**<br/>Multiple instructions to add to questions before sending to LLM |  |

## Source

[<svg viewBox="0 0 16 16" width="15" height="15" fill="currentColor" aria-hidden="true" style="vertical-align:-0.15em;margin-right:0.35em"><path d="M8 0C3.58 0 0 3.58 0 8c0 3.54 2.29 6.53 5.47 7.59.4.07.55-.17.55-.38 0-.19-.01-.82-.01-1.49-2.01.37-2.53-.49-2.69-.94-.09-.23-.48-.94-.82-1.13-.28-.15-.68-.52-.01-.53.63-.01 1.08.58 1.23.82.72 1.21 1.87.87 2.33.66.07-.52.28-.87.51-1.07-1.78-.2-3.64-.89-3.64-3.95 0-.87.31-1.59.82-2.15-.08-.2-.36-1.02.08-2.12 0 0 .67-.21 2.2.82.64-.18 1.32-.27 2-.27.68 0 1.36.09 2 .27 1.53-1.04 2.2-.82 2.2-.82.44 1.1.16 1.92.08 2.12.51.56.82 1.27.82 2.15 0 3.07-1.87 3.75-3.65 3.95.29.25.54.73.54 1.48 0 1.07-.01 1.93-.01 2.2 0 .21.15.46.55.38A8.013 8.013 0 0016 8c0-4.42-3.58-8-8-8z"/></svg> View source](https://github.com/rocketride-org/rocketride-server/tree/develop/nodes/src/nodes/prompt)
<!-- ROCKETRIDE:GENERATED:PARAMS END -->
