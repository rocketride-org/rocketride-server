---
title: How Agents Run
sidebar_position: 5
description: The pipeline wiring is fixed; the agent inside it plans, calls tools, checks its work and hands off to other agents at runtime. What the loop does, how it fails, and what it remembers.
---

# How agents run

A pipeline is a fixed graph: you decide which nodes exist and how they are
wired. An agent node inside that graph is not fixed. On every question it
decides at runtime which tools to call, in what order, how many times, and when
it is done. This page describes that loop for the native agent,
[`agent_rocketride`](/nodes/agent_rocketride), and what it does and does not do
today.

## The wiring is fixed, the agent is not

```text
chat (questions) ──> agent_rocketride ──> response (answers)
                         │ uses
                         ├── LLM      (plans and writes the answer)
                         ├── memory   (holds tool results while it works)
                         └── tools    (Python, HTTP, MCP, pipelines, agents)
```

The data lanes carry the question in and the answer out. The LLM, memory and
tools are attached through control connections (see
[Agents & tools](/concepts/agents-tools-skills)). Nothing in the wiring says
which tool runs when; the agent decides that while it works.

## The loop

The agent works in rounds called **waves**:

1. **Plan.** The LLM reads the question and the results so far and decides
   which tool calls to make next.
2. **Run.** The engine makes those calls. Independent calls in the same wave run
   in parallel (up to eight at a time; more wait for a free slot).
3. **Read.** The results go into the agent's memory, and the next plan sees a
   summary of them.
4. **Repeat or answer.** If the work is not done, the agent plans the next wave
   using what it just learned. When it is done, it writes the answer.

For example, asked to "compute the 30th Fibonacci number, then take that
result modulo 97", the agent calls its Python tool in wave 1, uses the result in
a second call in wave 2, and then answers.

## Rules you can put on the loop

| Setting | What it does |
| --- | --- |
| `max_waves` | Caps the number of waves (default 10, from 1 to 50). When the cap is reached, the agent writes a best-effort answer from what it has, and the run stops with the reason `max_waves`. A tool call that ran past its time limit still holds the run until it returns, so a tool that never returns keeps the answer from reaching the caller. |
| `verify_tool` | Names a connected tool that checks the work, such as a test runner. The agent cannot finish with the reason `done` until that check has passed after its last change; see [The check tool](#the-check-tool). |
| `require_tool_call` | Refuses an answer unless the agent called at least one real tool, so an answer cannot come from the model alone. |
| `instructions` | Rules added to every planning step. |

### The check tool

With `verify_tool` set, the agent must call the check after its last change,
and it cannot finish with the reason `done` until that check has run without
failing. Every call to another tool counts as a change, so a check that passed
before a later change no longer counts. A run that calls no other tool makes no
change, so it can finish with `done` without calling the check.

A check fails when the call errors or its result reports a failure the agent
recognizes, such as `ok: false`, a non-zero `exit_code` or, for `tool_python`, a
failed `assert`. A result that only describes a problem in text, or a field such
as `valid: false`, is data for the agent to read, not a failed check.

If the check tool can also change things, such as a command runner, set
`verify_args` to the check's exact arguments as JSON text; otherwise every call
to that tool counts as a check.

The rule does not guarantee that every problem was fixed. A run that calls only
the check may finish with `done` after a failing check. If `max_waves` is
reached first, the agent still answers, with the reason `max_waves`. Read the
check result and the stop reason (see [Watch the agent work](#watch-the-agent-work)).

## When something fails

- **A tool call fails.** The error goes back to the agent, which can try another
  approach in the next wave. The agent does not repeat the same call by itself.
- **An LLM call hits a network error or rate limit.** The LLM node retries it
  with exponential backoff before giving up.
- **An LLM call fails for good** (for example, a rejected API key). If nothing
  was gathered yet, the run fails: the answer is an error, not text
  (`Answer.fromResult(result).error`, with the code `provider_error`). If earlier
  waves already ran, the agent answers from what it gathered. Either way the run
  stops with the reason `error`, and the `chat()` result's `stop_reason` says so
  (see [Watch the agent work](#watch-the-agent-work)).
- **The engine stops in the middle of a run.** The run is lost. Runs are not
  checkpointed and do not resume; start the question again.

## Handing work to other agents

Any agent node can be attached to another agent as a **tool**. The parent sees
it as `<nodeId>.run_agent` and can hand it a task; the sub-agent runs its own
loop with its LLM, memory and tools, then returns its answer.

```json
[
  { "id": "agent_1", "provider": "rocketride.agent_rocketride",
    "input": [{ "lane": "questions", "from": "chat_1" }] },
  { "id": "agent_2", "provider": "rocketride.agent_rocketride",
    "config": { "agent_description": "Specialist: does arithmetic with its Python tool." },
    "control": [{ "classType": "tool", "from": "agent_1" }] }
]
```

(Each `agent_rocketride` also needs an LLM and a memory node, wired to it with
`control`. They can be its own, or shared with other agents.)

- Handoffs nest: a sub-agent can have sub-agents of its own.
- An agent that receives questions on a data lane and also sends its output on
  a data lane to other nodes cannot also be another agent's tool. The engine
  refuses to start that pipeline.
- Two sub-agents can be wired as tools of each other. Nothing in the
  engine stops them from calling back and forth: each call starts a new run
  with its own `max_waves`, so prefer a tree: one coordinator, specialists
  below it.
- The `agent_description` setting is what the parent reads when it decides
  whether to delegate.

For a complete coordinator and specialists pipeline you can run, see
`support-triage.pipe` in [Agent Templates](/examples/agent-templates): a
manager agent reads a ticket and hands it to a billing or a technical specialist
agent.

`agent_rocketride` is the native agent. The `agent_crewai`, `agent_langchain`,
`agent_deepagent` and `agent_llamaindex` nodes run those frameworks inside a
pipeline instead.

## Memory and conversations

What the agent remembers depends on where the memory lives:

| What you want | How it works today |
| --- | --- |
| Keep tool results while answering one question | The agent's memory node (`memory_internal`) does this. When the run ends, it tries to delete what it stored there. A delete that fails is logged, and that value stays in the node. |
| Continue a conversation | Send the earlier messages with each question as history (below). The engine does not keep the conversation between messages. |
| Chat in the chat page (the chat source in VS Code or a browser) | The page sends the current question and up to five earlier messages as history with each question. |
| Remember across separate chats or after a restart | Keep the history in your application and send it with each question, or let the agent keep notes with a tool (below). The engine has no built-in conversation store yet. |

Send history from the Python SDK:

```python
from rocketride.schema import Question, QuestionHistory

question = Question()
question.addHistory(QuestionHistory(role='user', content='The code word is BLUEBIRD-42.'))
question.addHistory(QuestionHistory(role='assistant', content='OK'))
question.addQuestion('What is the code word?')

response = await client.chat(token=token, question=question)
```

Your application decides how much history to keep and where to store it, so it
survives restarts as long as your application keeps it.

### Let the agent keep notes

An agent can also manage its own long-term memory through a tool. Attach
[`tool_filesystem`](/nodes/tool_filesystem) and tell the agent where its notes
live:

```json
[
  { "id": "agent_1", "provider": "rocketride.agent_rocketride",
    "config": { "instructions": ["Your long-term memory is the file memory/notes.md. At the start of every question, read it if it exists. When the user asks you to remember something, add it to that file."] },
    "input": [{ "lane": "questions", "from": "chat_1" }] },
  { "id": "fs_1", "provider": "rocketride.tool_filesystem",
    "config": { "pathWhitelist": [{ "whitelistPattern": "^memory/" }] },
    "control": [{ "classType": "tool", "from": "agent_1" }] }
]
```

The `pathWhitelist` refuses any call whose path does not start with `memory/`,
and the store refuses paths with `..`. It checks the path the agent names, not
where the file really is: the agent cannot create links, but a symbolic link
that someone with access to the server places under `memory/` is followed. Do
not treat it as a sandbox.
Listing with no path still shows the top level of the node storage folder,
where other nodes keep files too; add `"allowList": false` to `fs_1` if the
agent must not see it.

The agent reads the file at the start of a chat and writes to it when asked to
remember something, so the notes carry over to later chats and engine
restarts. Keep in mind:

- It works because the agent follows its instructions; nothing forces it.
- The server picks the folder from the caller: each caller has their own, so
  two people chatting with one team deployment each get their own notes. Every
  chat and every pipeline of the same caller shares that folder.
- Two chats writing at the same moment can overwrite each other.
- In Docker, the file store is inside the container (under
  `/home/rocketride/.rocketlib/store`), not on the `/opt/data` volume: it
  survives a restart but not a recreated container, unless you mount that path
  too.

The same pattern works with any tool that can store and read data, such as a
database node or a memory service (`tool_mem0`, `tool_cognee`,
`tool_xtrace_memory`, `tool_laserdata_memory`). Every agent node accepts tools.

[`memory_persistent`](/nodes/memory_persistent) is experimental and does not
carry chat history yet: a question cannot carry the session id it needs, so it
stores nothing.

## Watch the agent work

The agent reports each step while it runs. Pass `on_sse` to `chat()` to receive
the steps ("Planning step 2...", "Running: py_1.execute", "Step 2 complete")
and the final stop reason:

```python
async def on_step(kind, data):
    print(kind, data.get('message'), data.get('tools'), data.get('stop_reason'))


response = await client.chat(token=token, question=question, on_sse=on_step)
```

The stop reason is `done` when the agent finished, `max_waves` when it hit its
wave cap, `empty_plan` when the planner returned no steps, and `error` when the
run failed or an answer was refused. A refused answer can report `done` first
and `error` after it, so act on the last stop reason you receive for the agent
that got the question. An agent called as a tool reports on the same stream, and
every event carries a `run_id`, so keep the `run_id` of the first event and
ignore stop reasons with another one. The callback
must be an `async` function: the SDK awaits it.

## Build it in code

A pipeline does not have to be a `.pipe` file. Pass the same structure as a
Python dict (or a TypeScript object) to `use()`:

```python
import asyncio

from rocketride import RocketRideClient
from rocketride.schema import Question

pipeline = {
    'schema': 2,
    'project_id': 'agent-example',
    'source': 'chat_1',
    'components': [
        {'id': 'chat_1', 'provider': 'rocketride.chat', 'config': {}},
        {
            'id': 'agent_1',
            'provider': 'rocketride.agent_rocketride',
            'config': {'max_waves': 10},
            'input': [{'lane': 'questions', 'from': 'chat_1'}],
        },
        {
            'id': 'llm_1',
            'provider': 'rocketride.llm_anthropic',
            'config': {'connection': 'Anthropic', 'model': 'claude-haiku-5-5'},
            'control': [{'classType': 'llm', 'from': 'agent_1'}],
        },
        {
            'id': 'mem_1',
            'provider': 'rocketride.memory_internal',
            'config': {},
            'control': [{'classType': 'memory', 'from': 'agent_1'}],
        },
        {
            'id': 'py_1',
            'provider': 'rocketride.tool_python',
            'config': {},
            'control': [{'classType': 'tool', 'from': 'agent_1'}],
        },
        {
            'id': 'response_1',
            'provider': 'rocketride.response',
            'config': {},
            'input': [{'lane': 'answers', 'from': 'agent_1'}],
        },
    ],
}


async def main():
    async with RocketRideClient() as client:
        task = await client.use(pipeline=pipeline)
        question = Question()
        question.addQuestion('Compute 2**64 with the Python tool, then add 1 in a second step.')
        response = await client.chat(token=task['token'], question=question)
        print(response['answers'][0])
        await client.terminate(task['token'])


asyncio.run(main())
```

The client reads `ROCKETRIDE_URI` and `ROCKETRIDE_APIKEY` from the environment.
The model key is not part of the pipeline: `llm_1` names a connection called
`Anthropic` in its config, and you, your home team or your workspace must have an
Anthropic connection by that name (see [Agent Connections](#agent-connections)).
Validate the pipeline before the first run, for example with
`await client.validate(pipeline=pipeline)`: its `credentials` says whether the
name finds a connection you may use. A run whose model node cannot use the
connection it names is refused (`TASK_AUTH_REQUIRED`).

`tool_python` runs code the agent writes in a sandbox: a default list of standard
modules with no network or file access. On a self-hosted engine you can allow
more modules, and they keep their normal abilities, so allowing a networking
module gives the code network access. To give the agent your own function, expose it
through an MCP server and attach [`tool_mcp_client`](/nodes/tool_mcp_client),
or call an HTTP endpoint with [`tool_http_request`](/nodes/tool_http_request).

## Agent Connections

An agent's model, vector store, database and other outside services are reached
through **connections**. A connection holds a type's fields (an endpoint, an API
key, a login), its secret fields sealed in the server's keyring. People and
admins manage them in **Settings > Agent Connections**, in the RocketRide web app
and the VS Code extension.

### How a pipeline uses one

A node names its connection in the pipeline file, as the first key of its config:

```json
{ "id": "llm_1", "provider": "rocketride.llm_openai", "config": { "connection": "OpenAI", "model": "gpt-6.2-sol" } }
```

When a person runs the pipeline, the name is looked up among their own
connections of the node's type, then their home team's, then the workspace's.
The first one found is used, for every pipeline they run, whoever published it. A
person from another organization who runs a public agent uses their own
organization's connections, never the publisher's. A run with no person behind
it (a schedule, a webhook, run-now) starts the lookup at the level the pipeline
was published on: the team, then the workspace, for a team publication; the
workspace for a workspace or public one; the publisher's own levels for a
personal one, which is refused once the publisher has left the organization.

A connection the name finds that is disabled, needs signing in again, or does not
allow what the node asks for refuses the run: the next level is not tried. The
refusal names each node and why, and opens this page.

### Adding a connection

1. Open Settings > Agent Connections and add a connection of the type the node
   takes.
2. Keep the name the screen offers: the type's **standard name** (`OpenAI`,
   `Anthropic`, `Qdrant`), which is the name the builder writes into a newly
   dropped node. Another name works when the node's config names it. A name is
   1 to 64 letters, digits, spaces, `-`, `_` or `.`, compared without regard to
   case.
3. Enter its fields and secret fields.
4. Set what it allows. For a node setting the connection may narrow, such as a
   model or a collection, tick the choices it may use or list the values ("All,
   including ones added later" allows every choice, or every value). A new
   connection starts allowing everything: every choice, and any collection or
   database, until you untick "All" and list the ones it may use. The PostgreSQL, MySQL and
   MariaDB connections also have **May write**, on for a new connection. With May
   write off, the node reads with the connection's read-only user when it has
   one, else its main user, and refuses its own writes before anything is sent.
   With May write on, the node uses the main user for its reads too, a vector
   store's searches and the SQL a database node is given included; only the
   queries a database node generates (SQL a model wrote) run as the read-only
   user when the connection has one. Writes use the main user and need May write.

A connection added is found at the next start of a run. An edit reaches the runs
using it; disabling or deleting it ends its use. A process that hears of a disable
after the connection was turned on again treats it as an edit. This holds on the server process
that takes the change and on every process its message reaches; a run on a
process the message does not reach continues until it ends, and the failure is
logged.

### Sharing and overriding

- **Your own** connections take no role to add, edit or delete.
- **A team's** connections take an admin of that team. A connection provided for
  a team is shared with every member of that team, in any pipeline they run,
  within what it allows. The screen says so: "Everyone in &lt;team&gt; can use this
  connection in any pipeline they run."
- **The workspace's** connections take a workspace admin, and are shared with
  every member of the workspace in the same way.

Only the name decides: a node always names its connection, and a run never
picks one for it. A connection meant for fewer people is provided to a smaller
team.

Adding one of your own with the same type and name as a team's or the
workspace's is an **override**: yours is used wherever you run that name.
Deleting yours puts you back on the one above. A team admin can override a
workspace connection for the team the same way. A connection may be renamed; the
screen warns: "Pipelines that name &lt;old&gt; will no longer find this connection."

### Consent

Before the first run of an agent or app published by another organization, of a
pipeline sent by an installed app or by the AI assistant, or of any run in which
a node that is not a platform node takes a connection (such a node receives the
key itself), the owner of each connection the run will use is asked. The question
lists each connection and what for; the answers are allow this agent, trust this
publisher, or cancel. "Trust this publisher" never covers a node that is not a
platform node, and an app is asked for once, as a whole.

You answer for your own connections. Only an admin of a team or the workspace
answers for its connections; a member who is not an admin can send the request
to the admins, where it waits, or override with their own connection. The
question is asked again when a later version uses another connection or asks for
more, or when the name finds a different connection than the one allowed. Every
grant and waiting request is listed in Settings, under "Allowed agents and
publishers", where a grant can be revoked; revoking ends the runs that rest on it,
and their next start asks again. A revoke ends the runs on the server process that
takes it and on every process its message reaches; a run on a process the message
does not reach continues until it ends, and the failure is logged.

No question is asked for a pipeline you build and Play with your own key, one
published inside your organization, or one published by RocketRide, when every
node that takes a connection is a platform node; nor for a run with no person
behind it, nor on the open-source server.

### Sign-in connections

A **Google** or **Microsoft 365** connection is one you sign in to on the
connection screen (a popup on the web, the system browser in VS Code); signing in
again replaces the grant. The grant is never in a pipeline file or a node
setting. When the provider refuses it, the connection waits for a new sign-in and
runs that name it are refused until its owner signs in again.

### Before you publish

When a pipeline or app version is published, the server records what it uses:
each node that takes a connection, the type and name it gives, and the settings
the connection may narrow. Publishing to a team, the workspace or the store warns
about each name no connection provides at that level or above: the people the
agent is for will be refused until someone adds it. The README page of an agent
or app ends with "What this agent uses", drawn from that record, and says which
of those connections the reader already has.

## What agents do not do today

- Resume a run after the engine stops.
- Keep a conversation between messages without history sent by the caller.
- Remember across separate chats on their own, without history or a note-keeping tool.
- Branch or loop in the pipeline graph itself. Data lanes cannot form a cycle;
  loops happen inside the agent.
- Register a Python function from your application as a tool directly.

## Related

- [Agents & tools](/concepts/agents-tools-skills): how agents, LLMs, memory and
  tools are wired.
- [Advanced agents](/guides/advanced-agents): hierarchies, parallel tool calls,
  guardrails.
- [Python chat](/clients/python/chat): `Question`, history and `chat()`.
