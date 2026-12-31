---
description: "Contributor overview of RocketRide nodes: what a node is, how nodes connect, and how to add, prototype and publish a new node."
---

# Pipeline Nodes

A node is the unit you build pipelines from. Each one does a single job (parse a
document, call an LLM, store embeddings, transcribe audio) and you chain them
together through their service definitions.

Every node is declared in one or more `services*.json` files under
`nodes/src/nodes/<node>/`. A single directory may register **several services**
(for example `core`, `webhook`, `remote`, `agent_crewai`, and `store_elasticsearch`
each expose multiple variants), so a node directory and a service are not the same
thing.

> **There is no hand-maintained node catalog here, by design.** Each node's
> co-located `README.md` is the catalog entry, and `./builder nodes:docs-generate`
> regenerates its parameter tables from `services*.json`. `docs:gather` publishes
> those READMEs to the site's Nodes section, grouped by `classType`. A second list
> kept by hand drifts the moment a node is added — the one that used to live here
> did. Browse the nodes at <https://docs.rocketride.ai/nodes>, or read
> `nodes/src/nodes/<node>/README.md` directly.
>
> For the file format, see [Node Service Definitions](services-schema.md); for the
> README contract, [Node README Schema](readme-schema.md); for testing,
> [Node Testing](testing.md).

---

## How nodes connect

Nodes connect in **two different ways**, and knowing which is which is the
difference between a pipeline that runs and one that doesn't, whether you wire it
by hand or hand the job to an LLM.

### 1. Data flow: typed lanes

Most nodes exchange data over **lanes**. A lane is a typed port: a node declares
which lane types it **consumes** (inputs) and which it **produces** (outputs) in
its `lanes` block. Two nodes are wire-compatible when an **output lane type of
the upstream node matches an input lane type of the downstream node**.

The complete lane-type ontology and who produces / consumes each type:

| Lane type   | Produced by | Consumed by | Meaning                                            |
| ----------- | :---------: | :---------: | -------------------------------------------------- |
| `questions` |     18      |     51      | A query/prompt envelope flowing toward a model     |
| `answers`   |     53      |     13      | A model/agent response                             |
| `documents` |     36      |     31      | Chunked/embeddable document records                |
| `text`      |     41      |     21      | Plain text                                         |
| `table`     |     18      |      7      | Structured/tabular data                            |
| `image`     |     15      |     22      | Image payloads                                     |
| `audio`     |      6      |      5      | Audio payloads                                     |
| `video`     |      5      |      8      | Video payloads                                     |
| `tags`      |      4      |      4      | Metadata/markers attached to records               |
| `_source`   |      0      |      5      | Entry lane of **source** nodes (external triggers) |

A typical RAG flow chains these types end to end:
`webhook (_source → questions)` → `embedding_openai (questions → questions)` →
`pinecone (questions → documents)` → `prompt (documents → questions)` →
`llm_openai (questions → answers)` → `response (answers → -)`.

#### The media lanes are streamed

`image`, `audio` and `video` do not arrive in one piece. They are delivered as a
`BEGIN` / `WRITE`… / `END` sequence through `writeImage`, `writeAudio` and
`writeVideo`, so a consumer can work with bounded memory no matter how large the
payload is. `BEGIN` carries the stream's **descriptor** — its source backlink,
MIME type and declared byte count — rather than media bytes; the bytes come on
the `WRITE` calls.

One object can produce **several streams on one lane**: a cropper turning an
album page into separate photos, a frame grabber pulling frames from a video.
`IInstanceBase` normalizes that for every node, so as a node author you can rely
on this:

> A media lane handler receives, per stream, exactly one `BEGIN`, zero or more
> `WRITE`s, and at most one `END`. That `END` is either the producer's own, passed
> through exactly as it arrives, or one the base supplies in its place — when the
> next stream begins on the lane, before your `flush` runs, or as the object
> closes.
>
> The base supplies one only for a stream that received every byte its `BEGIN`
> declared, so the guarantee is this and no more: a stream **displaced by the next
> `BEGIN`, or still open when the object closes**, is either ended or reported as
> lost — never dropped in silence. One case is deliberately left out of that: a
> stream that neither promised bytes nor delivered any goes without an `END` and
> without a word, having lost nothing. A producer's own `END` is never checked
> against the declared size, so if you must know the bytes are whole, check them
> yourself.
>
> A displaced stream that carried no bytes, fell short of what it declared, or
> declared nothing at all **gets no `END`**; you learn of it from the next `BEGIN`
> on that lane, or from `open()`, and must release whatever you were holding there.

So a consumer keeps one buffer (or one write handle) per lane, fills it on
`WRITE`, does its work on `END`, and drops whatever is still pending when a new
`BEGIN` or an `open()` arrives. It never needs to work out which stream is which
— the base delivers the `END` a producer failed to send before the next `BEGIN`
reaches you. Before each `flush` (or `closing`, its older name), the base
delivers the `END` of every stream that has received all the bytes it declared
but no `END`, so the output you write in `flush` includes it; a stream still
short of its declared size is left alone there, neither ended nor reported,
because `flush` may run again and the rest may still arrive. A failed object
gets no `END` at flush. A node that holds an operating-system resource, such as
an open file handle or a decoder, releases it in `close()`, which runs for every
object, completed, failed or cancelled. The base delivers the `END` of a
complete stream that still has none, one that completed after the last flush,
before your `close()` body runs, and reports any stream that never completed, so
release only what is left.

Producers are the other half of the contract: **declare the stream's byte count
on `BEGIN`**, because that is the only signal telling a complete stream from a
truncated one. Use the helpers in `ai.common.avi.descriptor` —
`description_to_payload(size=..., source_mime=..., ...)`, which writes whatever keys
you pass it as one flat JSON object, or the `forward_enriched_*` wrappers when you
hold the whole payload in memory. Nothing requires a key of you but the byte count is
worth sending, and whatever you do send belongs in your node's README. A stream
that declares nothing still completes on its own `END`, and several of them in a
row are fine as long as each one ends. What the base cannot rescue is the one whose
`END` never comes: with no byte count to check it against, it stays open until the
next `BEGIN` displaces it, and is then dropped and reported as lost.

### 2. Tool binding: agents and tools

A node whose `classType` includes `tool` **attaches to an agent node's tool
channel** and is invoked on demand by the agent instead of (or as well as) being
pulled along by the data flow. A tool is agent-agnostic: the same `tool_github`
or `tool_tavily` can attach to `agent_deepagent`, `agent_langchain`,
`agent_crewai`, or `agent_rocketride`.

**The two connection kinds are independent axes, not a choice.** A node declares
lanes or not, and includes `tool` in `classType` or not, and all four
combinations are legal:

| | No `tool` in `classType` | `tool` in `classType` |
| --- | --- | --- |
| **No `lanes`** | — | Pure tool: `tool_tavily`, `tool_python`, `tool_http_request` |
| **Has `lanes`** | Ordinary pipeline node: `prompt`, `llm_openai` | Both: `tool_n8n`, `tool_filesystem`, `agent_crewai` |

Roughly two in five of the services carrying `tool` also declare lanes. `tool_n8n`
(`classType: ["data", "tool"]`) consumes and produces six lane types *and* exposes
itself to agents; every `agent_*` node is `["agent", "tool"]` with `questions`
lanes, which is what lets one agent be another agent's tool; `tool_pipe` is
`["tool"]` alone yet still declares a `_source` lane. `scripts/validate-node-readme.py`
mirrors this — it requires a `Lanes` section when `lanes` is present and an
`As a tool` section when `tool` is in `classType`, evaluating the two conditions
separately.

> So: **wire** a node by its lanes, **bind** it by its `classType`. A node that
> declares both wants both, and leaving one side unconnected is what produces a
> pipeline that does not run — not the combination itself.

The vector-store nodes are one example of "both": their lanes and their tool
functions come from the shared store base, so a new store driver gets the whole
tool surface for free. [Vector-store tools](vector-store-tools.md) has the
contract a driver implements and the optional capabilities it can opt into.

---

## Core module

The `core` module (`nodes/src/nodes/core/`) is not a single node, it registers a
family of built-in services through several `services.common.*.json` files:

- **Sources / connectors:** local filesystem, S3, Azure Blob, Google Drive,
  OneDrive, SharePoint, Gmail, Confluence, Slack, SMB.
- **Processing:** document parsing, content hashing/fingerprinting, ZIP creation,
  word indexing, and vectorization helpers.

These are configured through pipeline service definitions rather than as
standalone catalog nodes.

---

## Adding a New Node

1. Create a directory in `nodes/src/nodes/<node_name>/`.
2. Implement the loader contract. The node package is **file-per-class**: the
   engine takes the dotted package name from the service definition's `"path"`
   (`nodes.my_node`) and imports each class from its own submodule, by file
   name. It never reads a class off the package itself, so `__init__.py` carries
   only the license header — no re-exports, no factories.

   - **`<path>.IInstance` is required.** `IPythonInstanceBase` imports
     `nodes.my_node.IInstance` and reads the `IInstance` class from it; a package
     without `IInstance.py` fails to load
     (`packages/server/engine-lib/engLib/store/python/python-instance.cpp`).
   - **`<path>.IGlobal` is optional.** When the pipeline runs, `IPythonGlobalBase`
     imports `nodes.my_node.IGlobal` if the file exists; an `IGlobal.py` that
     does not define `IGlobal` is an error. Without the file the engine uses
     `rocketlib.IGlobalBase`, which still resolves the node's configuration, so
     `self.settings` works in a node that ships only `IInstance.py`
     (`python-global.cpp`). The engine instantiates the global once per
     pipeline, injects `IEndpoint` and `glb`, and calls `beginGlobal()` /
     `endGlobal()` around the run. After a successful task initialization,
     teardown runs even when execution fails or is cancelled; an execution
     error takes precedence over a teardown error. Long-running Python sources
     must return from `scanObjects` on cancellation: poll
     `rocketlib.isCancelled()` between bounded waits when no scan callbacks are
     being emitted. It reports the native engine's global or calling-thread
     cancellation flag. Chat, Webhook, Dropper, and Tools do this automatically.
     Cleanup is bounded by the supervisor's graceful-stop deadline, so external
     resources should still have vendor-side timeouts for crashes or forced
     kills.
   - **`<path>.IValidator` is optional and used only to validate.** When the
     editor validates a configuration (CONFIG / PIPELINE_CONFIG mode) the engine
     imports `nodes.my_node.IValidator` and nothing else from the package —
     `IGlobal.py` and `IInstance.py` are never imported there, so they may import
     heavy libraries at module top. Without the file the engine uses
     `rocketlib.IValidatorBase`, which checks the stored configuration against
     the schema. Add `IValidator.py` only for semantic checks the schema cannot
     express (a connectivity probe, a JSON block parsed from text); keep it
     import-light (`rocketlib`, the standard library, light clients).
   - **`<path>.IEndpoint` is required for a node that registers as an
     endpoint** (a source); `IPythonEndpointBase` imports it the same way
     (`python-endpoint.cpp`). Filters do not need one.

   There is no `process()` entry point and no node class beyond these.

   ```text
   nodes/src/nodes/my_node/
   ├── __init__.py        # license header only
   ├── IGlobal.py         # optional: per-control caches (clients, models), never state
   ├── IInstance.py       # required: per-object state
   ├── IValidator.py      # optional: semantic config checks, import-light
   ├── services.json      # "path": "nodes.my_node"
   ├── my_node.svg
   └── requirements.txt
   ```

   ```python
   # nodes/src/nodes/my_node/IGlobal.py
   from rocketlib import IGlobalBase


   class IGlobal(IGlobalBase):
       """Per-control caches, built once from self.config; never state."""

       def beginGlobal(self) -> None:
           # Only called when the pipeline runs; validation imports IValidator
           # instead, so installing dependencies here is safe.
           from depends import load_depends

           load_depends(__file__)  # installs this node's requirements.txt

       def endGlobal(self) -> None:
           """Release anything beginGlobal acquired."""
   ```

   ```python
   # nodes/src/nodes/my_node/IInstance.py
   from rocketlib import Entry, IInstanceBase

   from .IGlobal import IGlobal


   class IInstance(IInstanceBase):
       """Per-object state. The engine injects IEndpoint, IGlobal, and instance."""

       IGlobal: IGlobal
       buffer: str = ''

       def open(self, obj: Entry) -> None:
           self.buffer = ''

       def writeText(self, text: str) -> None:
           self.buffer += text
           self.preventDefault()  # take the lane over; re-emit at flush

       def flush(self) -> None:
           text, self.buffer = self.buffer, ''
           if text:
               self.instance.writeText(text.upper())
   ```

   **`flush` and `close`.** The engine ends each object in two passes: `flush` on
   every node, then `close` on every node. `flush` finishes producing output for
   what arrived so far. It may run more than once between `open` and `close`, so it
   emits only what arrived since the previous flush, resets that state itself,
   emits nothing when nothing arrived, and releases nothing. `close` releases what
   the node holds (files, connections, temp folders, processes) and always runs,
   including for a cancelled request, which skips the remaining flushes. A `close`
   that commits checks `self.instance.currentObject.objectFailed` first. A `close`
   that raises skips its own releases after the raise and fails the object's
   close (the nodes after it still close, and the first error is the answer), so
   guard each release and log its failure. `closing` is the older name of `flush`; the engine still
   calls it, but the node lint refuses it (`closing-hook`), refuses releases in
   `flush` (`flush-release`; exempt a line with `# flush-release-ok: <why>`), and
   refuses unguarded releases in `close` (`close-unguarded`).

   **Only methods you actually override are bound.** At load time the engine walks
   a fixed list of callbacks and, for each, compares the method on your class with
   the one on `IInstanceBase`; if they are the same object the callback is left
   unbound and the engine never calls it. Inheriting a method therefore costs
   nothing — but a misspelled method name silently does nothing rather than
   erroring. The bindable set is `beginInstance`, `endInstance`, `checkChanged`,
   `control`, `open`, `flush` (or its older name `closing`), `close`, `writeTag`, `writeText`, `writeTable`,
   `writeWords`, `writeJson`, `writeAudio`, `writeVideo`, `writeImage`,
   `writeQuestions`, `writeAnswers`, `writeClassifications`,
   `writeClassificationContext`, `writeDocuments`, `getPermissions`,
   `getPermissionsBulk`, `outputPermissions`, and `getThreadCount`.

   Agent-facing behaviour does not go through that list: decorate `IInstance`
   methods with `@tool_function` (or `@invoke_function` for control-plane ops) and
   `IInstanceBase.invoke()` dispatches to them by name.

   **What a node reads, and where it keeps what must survive a call.** The
   IGlobal holds caches, never state: the balancer sends one pipeline's calls to
   different replicas and an idle IGlobal is swept, so anything whose loss
   changes an answer (a rolling window, a session, a counter) never lives on it,
   at module scope, or on the instance (which lives one call). The doors:

   - `self.config` (IGlobal): the configuration, the same for every call;
     reading a `param`-flagged key here raises.
   - `self.settings` (IInstance): this call's configuration, the configuration
     plus the call's parameters; a selector among them re-resolves which branch
     applies.
   - `self.caller` (IInstance): who the call is for, read-only and bound once
     by the engine. Use it for the node's own decisions and logs, never as a
     key for anything the node keeps.
   - `self.state` (IInstance): small JSON values that survive a call —
     `get`, `put(key, value, ttl=)`, `delete`, `incr`, and
     `with self.state.lock(key):` around a read-modify-write (a write to the
     locked key after the lock's lease lapsed is refused, never laid over the
     next holder's, when it goes through the same door as the lock: the same
     `at()` scope word, or the default door for both. A write through another
     word is not fenced, even when both words name one scope, such as `@team`
     and that team's own name, or the default door and `@me`; lock and write
     through one door). Rules that bound it:
     - **Keys are named `<provider>.<key>`.** The server stores a key under
       the scope it resolves (below) and the key AS THE NODE GIVES IT: no
       pipeline address and no node id. So one key names one value for every
       node of every pipeline that reaches the scope, and a node keeps its
       own by naming its keys after its provider (`anomaly_detector.cpu`,
       `memory_persistent.sessions`). The node lint refuses a key it can read
       at build time that does not start with the node's provider
       (`state-key`). Two nodes that should keep apart compose their keys from
       what they are about (a configured name, a host, a bucket), never from
       the component id, which repeats across pipelines (`llm_1` in one,
       `llm_5` in another).
     - **One pool of 64 keys per scope.** A scope holds at most 64 live keys,
       shared by every node of every pipeline that reaches it. A write that
       would create a 65th is refused with an error naming the limit and the
       key prefixes holding the most; nothing is evicted. Writing a key the
       scope already holds always succeeds, and a deleted or expired key frees
       its slot. A node with many small items (one per series, per session)
       bounds itself well below the pool, keeps them inside a few values, or
       deletes what it no longer needs.
     - **Every value expires, within 7 days.** A `put` or `incr` without a
       `ttl` takes the pipeline's idle timeout, 7 days at most, and 7 days when
       the pipeline has none; a `ttl` above 7 days is refused. Each write
       restarts the expiry, so a value still in use is kept alive by writing
       it. Never treat state as permanent storage: what must outlive a week of
       silence belongs in `self.files`.
   - `self.files` (IInstance; `IEndpoint.files` for a source's own scan): the
     `.node-storage` folder of the scope's file space, beside `.projects` and
     `.agents` — `read` (100 MB at most unless the node names `max_size`),
     `write`, `open_write`/`write_chunk`/`close_write`, `discard_write` (end
     a streaming write uncommitted when its source fails), `list_dir`,
     `stat`, `mkdir`, `rename`, `delete`, `put_json`/`get_json`, `create_json`
     (an atomic create-if-absent), `get_url` (a short expiry by default). A
     node's write that fails or is abandoned before its commit leaves the
     file as it was: a write handle still open when its binding ends (a
     standalone tool call or a submit when it returns, an open session when
     it closes, not each tool call on it) or when its engine ends was
     abandoned before its own `close_write`, so it is discarded, never
     committed. That is a node's rule only: a client's write handle still
     open when the client disconnects (a store `fs_open` over the client's
     own connection) is committed. A commit can complete without its answer
     reaching the node (the request timed out, the connection dropped):
     `close_write` or `write` then raises although the file may already hold
     the new content, or may get it a moment later, once a commit still
     running at the server ends. The raise does not say which: a node that
     must know reads the file back, and one that only needs the content
     there writes it again (a write that comes while that commit still runs
     is refused as the file being open for writing, so try again shortly).
     A committed write replaces the file whole, with one exception: on
     Windows, when
     another open handle holds the file past the store's retry window (about
     half a second), the bytes are written in place, as before, and a failure
     during that copy can leave the file short (the complete new content is
     then kept beside it, and the error names where). Paths are
     relative to the folder; a node reaches anything inside it and nothing
     outside it (`..` and every root are refused). The folder is shared by
     every node that reaches the scope, like one database shared by many
     tables: a node names its files and folders after its provider
     (`tool_gcs/...`, `memory_persistent/redis-namespace.json`). People see it
     in the file browser as `.node-storage`; in a person's own file space it
     holds one folder an org, named by the org's id, since a person may be a
     member of several orgs.
   - `self.files.tmp`: the same door, with the same methods, on the scope's
     `.tmp` folder instead of `.node-storage`. `.tmp` sits at the top of the
     scope's file space, and it is the very folder a client reaches with its
     own file calls: a person's `.tmp/<rest>` (`users/<uid>/files/.tmp`), a
     team's `@<team name>/.tmp/<rest>` (`teams/<tid>/files/.tmp`), the org's
     `@org/.tmp/<rest>` (`orgs/<oid>/files/.tmp`). So a node reads a file its
     caller uploaded before asking (`self.files.tmp.read('<the path after
     .tmp/>')`), and writes generated output there for the caller to fetch,
     by its path or by `self.files.tmp.get_url(path, expires_in=3600)` (the
     server caps a link at one hour). Unlike `.node-storage`, a person's
     `.tmp` names no org. Scopes combine either way round
     (`self.files.team.tmp`, `self.files.tmp.org`, `self.files.tmp.read('@team/x')`),
     and `self.files.folder('.node-storage')` is the way back. Paths are
     relative to `.tmp` and nothing outside the two folders is reachable, as
     for `.node-storage`. Name files so they never collide, such as
     `.tmp/<generated id>.<ext>` (a node writes `<id>.<ext>` through the door,
     as `tmp_file_name` names it). Nothing deletes what is in `.tmp` yet; a clean-up of
     old files is planned, so never keep anything there that must last.
   - `self.database`, `self.vector` and `self.graph` (IInstance): the scope's
     managed database, through arbitrary SQL, collection operations and Cypher.
     The server holds the connection and runs every operation; see "The
     database, vector and graph doors" below.

   **Whose data a door reaches.** The node never names an identity; the server
   resolves the scope of every request from its own records, never across an
   organization:

   - *A request with a caller* (a webhook, a chat, a tool call: any request
     source), on every rung: the default door is the **caller's own**; `@team`
     the caller's default team; `@org` the caller's organization; `@<team name>`
     that team of the caller's organization, for a member only. Two people
     calling one team deployment each reach their own state and files, and a
     caller from another organization reaches that organization's, never the
     publisher's.
   - *A run with no caller* (a listener or a scan): the rung it was started
     from: a person's run that person, a team deployment the team, an org
     deployment the organization. `@team` and `@org` are that rung's where it
     has them; `@me` only on a person's; a team name never (there is no caller
     whose membership could resolve it).

   A node picks another scope the same way on all five doors: `.team` for
   `@team`, `.org` for `@org`, and `.scope(word)` for any word, `@me` and
   `@<team name>` included (`.scope('')` is the door itself). Each returns a
   door of the same class bound to the same request, one per word:
   `self.state.team.get('provider.key')`,
   `self.files.org.read('provider/report.txt')`,
   `self.database.scope('@Development').read(...)`. On `state` and `files`,
   `at(word)` is the same call as `scope(word)`:
   `self.state.at('@team').get('provider.key')`. A word is `@me`, `@team`,
   `@org` or `@<team name>` in any case, or a team by its id, `=team/<tid>`.
   Every word but the caller's own (`@team`, `@org`, `@<team name>`,
   `=team/<tid>`) is decided by the account live, as the database door
   decides every word, on every `state` request and every `files` open: for
   a named team, a member of the team or an organization admin on a
   credential that is not narrowed (a delegated token or a scoped key reaches
   only its own teams); for `@team` and `@org`, the caller still a live
   member of the organization, its team still in it. The default door and
   `@me` ask nothing more. Every denial is audited; a named team's allow is
   audited once a minute per binding and team, however many requests reach
   it. The account's own decision writes the access log first and refuses
   when that write fails; the door's second record (the one naming the door
   and the binding) is written best-effort for a denial, which is refused
   either way, and a named team's allow whose second record cannot be written
   is refused (`audit_unavailable`). A file handle (`fs_open`) belongs to the call (binding) that opened
   it: no other call can read, write or close it, and it closes when that
   call ends. A write handle still open then is discarded: the file keeps its
   old content, so a node commits a write with `close_write` before its call
   ends. Its reads and writes
   ride the open's decision, so the next call opens the file again, which is
   decided again. A membership change takes effect at the next request, the
   next open, or the end of the call holding a handle, whichever comes first.
   A `get_url` link is a bearer link to one file of the asking call's scope:
   it lives up to an hour and is not withdrawn by a later membership change.
   Any other identity (`=user/...`, `=org/...`) or a path is refused with
   `DoorError` before anything is sent; `@spec`, `@public`, and a scope the
   request does not have, are refused by the server with `DoorRefused`. A files path may begin
   with the word instead (`self.files.read('@team/provider/x.txt')`), as client
   paths begin with their root; a door bound to a word refuses a path that
   names a second scope. Choose the narrowest scope that does the job: a
   conversation, a rate limit or a download is the caller's (the default); a
   history a whole team watches is `@team`.

   **What keeps two calls on one engine apart.** One engine can serve many
   calls at once, of different people and, for a public publication, of
   different organizations. Every door request carries the call's request id
   (`correlationId`), and that id is all the server has to tell the calls
   apart: the engine's token proves which engine is asking, never which of
   its calls. The server mints the id (a random UUID), records it before the
   call's first frame reaches the engine, and forgets it when the call ends,
   so an id that was never minted or whose call has ended reaches nothing.
   The trust boundary is therefore the engine process: the engine and the
   pipeline's node code that runs in it are trusted to present each call's
   id for that call only, and the server does not, and cannot, check it.
   Node code that learned another live call's id on the same engine (a log
   line, a module-level variable, shared memory) could act as that call on
   every door. Never log, store or hand on a request id, and never keep one
   call's state where another call's code can read it. The same boundary holds
   for several runs of one user on the same private engine (keyed by shape
   and that user), such as pipelines they sent: they share one Python process
   and WebSocket channel, so do not run untrusted node code alongside a run of
   theirs holding secrets.

   **The database, vector and graph doors.** Three doors reach the managed
   database RocketRide keeps for each organization, team and person: one
   physical database per scope backs all three. A door names only its scope
   word; the server resolves it exactly as above, checks that the request may
   still reach that database (an enabled member of the organization; for a
   team name, a member of the team; a database not retired), creates the
   database on its first use, and runs the operation. No connection string,
   database name or password reaches the engine: it holds only a token for
   the server's doors, issued when it starts, good only for its own requests
   while they are open. `rocketride_sql`, `rocketride_vector` and
   `rocketride_graph` use these doors. A node that connects to a customer's
   own server from its configuration (`db_postgres`, `store_qdrant`,
   `graph_neo4j` and the like) does not.

   - **Instance only.** The three doors exist on the IInstance, never on the
     IGlobal: an IGlobal holds only what its configuration determines, and
     several IGlobals already use `self.database` as the name of their own
     driver. A listener's or scan's work reaches them through the instances of
     its pipes.
   - **One connection per door and scope.** Each (instance, door, scope) gets
     its own connection on the server, opened by its first operation. Two
     nodes of one pipeline never share a transaction. `endInstance` closes
     every database, vector and graph door the instance opened, rolling back a
     transaction left open; `close()` does the same for one door and may be
     called again. The server also closes a door after 600 seconds with no
     operation; one with no transaction open reopens on its next operation,
     and one whose transaction was open is refused, naming what was rolled
     back.
   - **Shared, like files.** Everything that reaches a scope shares its
     database: `self.database` sees every table, including the tables
     `self.vector` keeps its collections in, and graphs are Apache AGE graphs
     in the same database. Name tables, collections and graphs after what owns
     them.
   - **Access is checked when a door opens,** against current membership, and
     again before an operation once a minute of use has passed since the last
     check, for a door on `@team`, `@org`, a team name or a team id (the
     caller's own door is not checked again). A member removed from a team
     loses a busy door on it within that minute: the next operation is
     refused, and a transaction open on it is rolled back. A request already
     running keeps its door until it ends.

   The door itself, with no word, is the caller's own database, as on every
   door. The three managed database nodes never use the bare door: they pass
   the scope their configuration names, `@org` unless it says otherwise, and
   an empty or missing `scope` in their configuration is read as `@org`, not
   as the caller's own.

   `self.database` takes arbitrary SQL. Nothing parses it for safety: the
   restriction sits at the database, which only its own database role may
   reach, and read-only work runs in a READ ONLY transaction.

   | Method | Returns | Behaviour |
   |---|---|---|
   | `dialect()` | `'postgresql'` or `'sqlite'` | The dialect the node builds its SQL for |
   | `execute(sql, params=None, *, row_mode='object', max_rows=25000, timeout=300)` | `{columns, rows, affected_rows}` | Runs in the open transaction, or as a unit of its own: committed on success, rolled back on failure |
   | `read(sql, params=None, *, max_rows=250, timeout=30, generated=False)` | the same | A READ ONLY transaction with a statement timeout of `timeout` seconds. Inside an open transaction it runs in a savepoint and sees the transaction's writes |
   | `explain(sql, *, generated=False)` | `{valid, error}` | `EXPLAIN` in a savepoint, or in a transaction of its own that is rolled back; a failed validation never aborts the caller's transaction |
   | `schema(tables=None, *, refresh=False)` | `{tables: {name: [{name, type, nullable}]}}` | The named tables, or all. The server keeps it for 60 seconds; `refresh=True`, and an `execute` that starts with `CREATE`, `ALTER` or `DROP`, drop that copy |
   | `begin()`, `commit()`, `rollback()` | `None` | One transaction per door. A commit of a transaction the database already aborted is rolled back and raises |
   | `in_transaction` | bool (property) | The door's own record of `begin` |
   | `close()` | `None` | Rolls back an open transaction; idempotent |

   - **Placeholders** are `$1..$n` on both dialects. **`row_mode`** `'object'`
     gives each row as `{column: value}`, `'array'` as a list.
   - **Values** are JSON plus `bytes`, `Decimal`, `datetime`, `date` and
     `time`, converted both ways.
   - **Generated SQL.** A node that sends SQL an LLM wrote passes
     `generated=True` to `read` and `explain`; while the door's transaction is
     open the server refuses it (`DoorQueryError`, kind
     `generated_in_transaction`). Refuse it in the node too, before asking the
     LLM.
   - **A transaction a failure ended.** A failed statement leaves the
     transaction open, to roll back or to continue from a savepoint, unless
     the failure ends the transaction itself: a statement past its time limit
     (`not_committed`), the connection lost (`lost` or `not_committed`), or
     the database rolling the whole transaction back with the statement
     (SQLite's `INSERT OR ROLLBACK`, a trigger's `RAISE(ROLLBACK)`; kind
     `not_committed`, with the database's own message). Each of these ends
     the door's `in_transaction` record as well. The door then refuses every statement
     with kind `aborted` until you acknowledge it, so the rest of a batch is
     never run outside its transaction and saved statement by statement.
     `rollback()` acknowledges it and succeeds; `commit()` acknowledges it
     and raises `aborted_commit` (nothing was committed); `begin()`
     acknowledges it and opens a new transaction. A statement outside any
     transaction is a unit of its own and is not affected.
   - **Limits.** `max_rows` above 25,000, or a result over 16 MiB (the most
     one door reply holds), fails the call (`overflow`) and rolls back its
     unit; a request over 16 MiB is refused before it runs. Every operation
     runs 30 seconds at most, whatever `timeout` asks for (the larger
     default of `execute` is cut to it), and past that it is stopped as a
     timeout (inside a transaction, the transaction ends: see above). One
     door object holds at most 6 handles at once. On RocketRide Cloud the pooler runs in transaction mode, so
     outside a transaction two statements may run on different server
     connections and session state (a plain `SET`, a temporary table, a
     session advisory lock) does not carry between them; and an open
     transaction holds one of the database's few server connections until it
     ends.

   `self.vector` takes collection operations, the primitives
   `DocumentStoreBase` asks of a backend; a node's search and document tools
   sit on top of them. A collection is a table of the scope's database.

   | Method | Returns |
   |---|---|
   | `ensure(collection, *, dims, metric='cosine', model='', index=None)` | `{created, dims, metric, model}`. Creates the table and its index when absent (`index` = `{m, ef_construction}`); refuses an existing collection whose dims or model differ |
   | `info(collection, *, count=False)` | `{exists, dims, model, metric, setupRows}`, plus `count` (every row, by a scan) only when `count=True` |
   | `upsert(collection, chunks, *, model=None)` | `{written}`. An object whose chunk 0 is in the batch is replaced whole: its old chunks are deleted first. Chunks of an object whose chunk 0 is not in the batch are added beside the ones it has, so send chunk 0 with any rewrite of an object, or the old chunks stay. With `model`, refused when the collection holds another model |
   | `search(collection, embedding, *, limit=10, filter=None, min_score=None, ef_search=None)` | chunks, each with `score` |
   | `keyword(collection, text, *, limit=10, filter=None)` | chunks |
   | `get(collection, *, filter=None, limit=100, offset=0)` | chunks |
   | `delete(collection, object_ids)` | `{deleted}` |
   | `set_deleted(collection, object_ids, deleted)` | `{updated}` |
   | `list(collection, *, parent=None, deleted=False, offset=0, limit=100)` | `{items: [{objectId, parent, chunks}], total}` |
   | `paths(collection, *, parent=None, offset=0, limit=1000)` | `{parent: objectId}` |
   | `render(collection, object_id)` | the chunks' content in chunk order. A long object is read in pages; if it changed between pages on three reads in a row, `render` raises `DoorRefused` with `kind == 'document_changed'`, and the caller may read it again later. That needs a server that answers each page's version; against an older server the pages are read as before, with no restart and no refusal |
   | `drop(collection)` | `None` |
   | `close()` | `None`; idempotent |

   A chunk is `{objectId, chunkId, content, embedding, parent, nodeId,
   permissionId, isTable, tableId}`; `filter` is a `DocFilter` as its
   `to_dict` gives it; an embedding is a list of floats (or a numpy array on
   the way in).

   `self.graph` takes Cypher. Each `query` is one transaction; the graph door
   has no `begin`, `commit` or `rollback`.

   | Method | Returns |
   |---|---|
   | `graphs()` | the graph names |
   | `ensure(graph)` | `{created}` |
   | `query(cypher, params=None, *, graph='rocketride', read_only=True, max_rows=1000, timeout=30)` | `{columns, rows, more}`. A read is cut at `max_rows` and answers `more: true`, so check `more` before treating the rows as complete; a write over `max_rows` fails before its commit. `read_only` makes it a READ ONLY transaction; `read_only=False` allows the write clauses (CREATE, MERGE, SET, DELETE, REMOVE) and nothing more: on both, a query calls only the Cypher functions, and `CALL` or a Postgres function (schema-qualified or not) is refused before anything is sent; `timeout` is at most 600 seconds |
   | `explain(cypher, *, graph='rocketride')` | `{valid, error}` |
   | `schema(graph='rocketride', *, refresh=False)` | `{nodes, edges}` with property types |
   | `info()` | `{engine: 'age', version}` |
   | `close()` | `None`; idempotent |

   ```python
   from rocketlib import DoorQueryError, DoorRefused

   db = self.database.team
   db.begin()
   try:
       db.execute('INSERT INTO my_provider_log (at, note) VALUES ($1, $2)', [now, note])
       db.commit()
   except DoorQueryError:
       # A failed commit has already ended the transaction; a rollback then would raise over this error
       if db.in_transaction:
           db.rollback()
       raise

   hits = self.vector.search('my_provider_docs', embedding, limit=5, min_score=0.5)
   rows = self.graph.query('MATCH (n:Item) RETURN n.name AS name LIMIT 10')['rows']
   ```

   The errors, all importable from `rocketlib`:

   | Error | Raised when |
   |---|---|
   | `DoorError` | The word is not a single `@` word or `=team/<team id>` (another identity, a path, a malformed team id); the node ran outside a task engine (no data channel); the transport failed. The base of the ones below |
   | `DoorRefused` | The server refused: a scope this request does not have (no default team, a team the caller is not a member of, `@me` on a team deployment's run with no caller), a retired database, a limit. Its message is a sentence for the user |
   | `DoorQueryError` | The database refused the statement. Its message is the database's own, without the statement or the bound values; its `kind` says which case: `query`, `aborted`, `aborted_commit`, `not_committed`, `lost`, `no_transaction`, `generated_in_transaction`, `overflow` or `timeout` |
   | `DoorMemoryError` | A `DoorQueryError` kept for nodes that catch it by name. The server no longer sends it: it keeps no memory budget for door results, and a result that does not fit one reply is a `DoorQueryError` of kind `overflow`. |

   On a self-hosted server without a database broker, each scope's database
   is a SQLite file under `<store root>/.node-db/<org>/`, outside every file
   space; `dialect()` returns `'sqlite'`. The vector door ranks there with no
   index and refuses to search a collection above 200,000 chunks (writes are
   not held to that number, so a collection can grow past it). The graph door is
   refused: "the graph door needs Postgres with Apache AGE; set
   RR_DB_BROKER_URL and RR_DB_BROKER_TOKEN". With those two set, the server
   provisions PostgreSQL as RocketRide Cloud does.

   **Where a node's messages go.** An engine can serve many callers, so a
   node's output takes one of two paths, and they reach different people:

   - *Engine output*: bare `print`, and `rocketlib.debug` / `warning` /
     `error`, go to the engine log, which names no request. On a private
     engine (your own run) the engine's own controls receive it. On an
     engine shared across users it is platform signal: it reaches only the
     operators' `OPS` stream (`apaevt_ops`, `sys.admin`), never a caller and
     never the pipe's publisher. Bare print is ops.
   - *Per-request output*: `self.instance.sendSSE(type, **data)` emits an
     `apaevt_sse` event tagged with this binding's `pipeId` and `traceId`, so
     the server delivers it to the control that made the request (its
     monitors and its run log) and to no other holder of the engine. Anything
     the caller should see goes this way; so do the `>DBG` flow traces and
     the data-op results the engine emits for the binding.
   - *From a worker thread or asyncio task*: take `logger = self.logger()`
     inside the call and use `logger.sendSSE(...)` from the worker.
     `self.instance` belongs to the call that built your instance: once that
     call's pipe is put back, every use of it (an event, a trace line, a
     write to the next node, `captureBinding`, `getPipe(parent=...)`, even
     an attribute read) raises `RuntimeError` naming the node, and the
     engine logs it once. It never reaches the next caller, whose request
     the slot may be serving by then; the logger keeps the ids it captured.
     A method you took off `self.instance` during the call is held to the
     same rule when you call it later. A worker that writes to the next node
     must finish before your call returns (join it in `close` or
     `endInstance`). Keeping the ids does not keep the
     request alive: send before the request's pipe is returned. For
     `CONST_BINDING_GRACE_SECONDS` (5 seconds) after that, an event still
     reaches the caller, marked `late: true`; after the grace window the tree
     has no owner and the event goes the way of engine output: to the
     engine's own controls on a private engine, and to the operators' `OPS`
     stream, never the caller, on an engine shared across users. Its
     `debug` / `warning` / `error` are the engine log, exactly like the
     module-level functions.
   - *The engine stamps every event.* The node names an event's type (1 to
     64 letters, digits, `_`, `.`, `:` or `-`) and its fields; the slot and
     the request tree come from the engine, never from the node. There is no
     call that takes a trace id: `rocketlib.monitorSSE` is gone, and
     `monitorOther` writes only `CHN`, refusing every other tag with
     `ValueError`, because those lines are the engine's to write. A source
     publishes its status-panel notes with `monitorUser(notes)` and clears
     them with `monitorUser()`. A sub-pipe joins a tree only through an
     instance of it, inside the call: `self.getPipe()` in a node, or
     `endpoint.getPipe(level, parent=self.instance)`.
   - *`self.instance` is a handle, not the engine's filter object.* It
     forwards every attribute and method of the filter instance (`writeText`,
     `sendSSE`, `hasListener`, `next`, `currentObject`, ...) while your call
     lasts; `isinstance(self.instance, IFilterInstance)` is False, and
     `self.instance.next` is a handle held to the same call.

   Debug a node in your own run, where the engine is private and its engine
   output reaches you.

   **How a node starts processes, threads and event loops.** Only through
   `self.process`, on the IGlobal, the IInstance (an instance's is its
   IGlobal's) or the IEndpoint (a listener's connection, a source's scan).
   Each request is charged for the CPU its own work uses, and
   `self.process` is how the engine knows which work is whose: every call
   charges the request current when it is made, and a call made outside any
   request (a listener's connection loop) charges none. `beginGlobal` and
   `endGlobal` run as engine work: the IGlobal is built inside whichever
   request first touches it but serves every control that shares it, so no
   request is current there, what they start is charged to no request, and
   their CPU is not the triggering request's.

   | Instead of | Use |
   |---|---|
   | `subprocess.run` / `call` / `check_output` | `self.process.run(...)` (the same arguments) |
   | `subprocess.Popen` | `self.process.popen(...)` |
   | `threading.Thread(...).start()` | `self.process.thread(fn, *args, name=..., daemon=...)` (started on return) |
   | a `ThreadPoolExecutor` you shut down | `self.process.new_executor(max_workers=n)` |
   | "run this on a thread" | `self.process.submit(fn, ...)` or `self.process.executor` |
   | `asyncio.run` | `self.process.run_async(coro)` |
   | `asyncio.new_event_loop` | `self.process.new_event_loop()` |

   `asyncio.to_thread` and `loop.run_in_executor(None, ...)` stay as they are:
   inside `run_async` or a loop from `new_event_loop` they use the metered
   pool. A helper class that is not the IGlobal or the IInstance takes the
   `ProcessApi` as a parameter from the node that builds it. A process a
   request starts is charged to it until it is reaped (its descendants
   included) and keeps the request open until then; end it where the request
   ends: `close` for a node with lanes, `endInstance` for one without. What a
   tool function starts ends inside the call or in `endInstance`: a tool call
   on a borrowed pipe opens no object, so it never reaches `close`.

   **`beginInstance` must not wait for work that uses its own node.** While
   your `beginInstance` runs, the node is being built, and any other thread
   that touches it (through `self.instance`, or by writing into it) waits
   until the build is done. If `beginInstance` starts a worker that uses the
   node and then waits for that worker (a `join`, an event, a future's
   result), the two wait for each other for ever: the engine cannot tell your
   worker from another caller that must wait. Start such work in
   `beginInstance` and wait for it later, in the call that needs it, or do it
   directly in `beginInstance`, with no worker. When a thread that is
   building nothing itself has waited longer than the bind wait for a node to
   be built, the engine logs one line naming the node, then goes on waiting.
   A thread that is itself building another node waits only for the bind wait,
   then gets a timeout error instead. Time spent building the node's
   `IGlobal` counts toward neither wait.

   Long-lived processes serving many requests (a pool of workers) live in a
   pool: `self.process.iglobal.define_pool(name, create, max_items)` in
   `beginGlobal` for items built from this IGlobal's configuration (IGlobals
   are shared by every control whose resolved configuration matches, so an
   item holds nothing of a caller), or `self.process.engine.define_pool(...)`
   for items shared by every IGlobal on the engine (their `create` is a
   module-level function that uses nothing of a control's configuration or
   environment). A request takes an item with `with self.process.iglobal.pool(name) as item:`,
   or `get`/`put` when a `with` block does not fit, and is charged for what
   the item's processes use while it holds it. An item holds no request's
   data between uses (pass `validate` to reset or refuse one as it comes
   back). Engine pool names are the node type's own: two node types that both
   name a pool `transcoder` get two pools.

   The node lint refuses the native calls in node code (ruff `TID251`,
   `nodes/ruff.toml`), naming the `self.process` call to use.

   A model loads only through `ai.common.models`. Its facade (`Detector`,
   `Whisper`, `Kokoro`, `FaceDetector`, `ImageEmbedding`, …) runs it on the
   model server when one is configured; otherwise the engine keeps one copy per
   model, device and options, shared by every control that names it
   (`ai.common.models.shared`), with one inference lock per copy
   (`facade.lock`, a no-op under a model server). A node that calls its facade
   from several threads takes that lock around the call, unless the facade
   takes it itself. The node lint refuses a model library or tensor runtime
   imported in node code and a `from_pretrained` on anything but a facade
   (`model-load`), and an import of another node's code (`other-node-import`):
   code two nodes share lives in `nodes.core` or `ai.common`.

   What belongs to one binding stays on its instance. One IGlobal serves every
   binding of a caller and one IEndpoint every caller, and a module global or a
   class attribute every binding in the process, so an instance never keeps
   itself, its pipe (`self.instance`), a bound method of its own or a closure
   over `self` on any of them: another binding's code could read it there. The
   node lint refuses that store (`instance-shared`): an assignment, `setattr`
   or a container's storing method (`append`, `add`, `setdefault`, `update`,
   `put`, …) into `self.IGlobal`, `self.IEndpoint`, the class, or a name the
   file binds at module level or imports (a registry in another file of the
   node, reached by its imported name). Passing `self` to a call is not a store
   and passes. The lint does not see a store made by a function the instance
   calls (`register(self)` in a helper of the node's own that keeps its
   argument), a holder reached through a local alias or a call's answer, or a
   closure that reaches `self` by another name: review reads those.

   **A client a node builds takes its proxy and trust from
   `ai.common.utils.outbound`.** An operator can name an outbound proxy
   (`RR_OUTBOUND_PROXY`) and a CA bundle trusted beside the usual roots
   (`RR_OUTBOUND_CA_FILE`), and every client a node builds for itself must
   honour both. The helpers return what each kind of client takes:

   - **httpx:** `httpx.Client(**httpx_kwargs(), ...)`. Pass `system_store=True`
     to add the system's store, and `extra_pem=` for a CA the node's own
     settings name.
   - **requests:** a session from `no_cookie_session()` (in `ai.common.utils`),
     which reads nothing from the environment and already carries the
     operator's proxy and CA, so set nothing on it. For a session another
     library built (google-auth's `AuthorizedSession`), use
     `outbound_session(session)`. A single call goes through one too:
     `no_cookie_session().get(url, ...)`. A bare `requests.get()` is refused by
     the lint (`http-client`), and `**requests_kwargs()` on it would carry the
     operator's proxy and CA but still read the environment.
   - **aiohttp:** `**aiohttp_kwargs()` on each request.
   - **An `ssl.SSLContext`:** `ssl_context(system_store=..., extra_pem=...)`.
   - **Roots as PEM text** (gRPC's `ssl_channel_credentials`, a driver's CA
     file): `roots_pem()`.
   - **A `verify` value a library takes as it is:** `with_operator_roots(verify)`.
   - **urllib:** send on `urllib_opener(*handlers)`, giving it any handler of
     the node's own (a redirect handler): `urllib_opener(handler).open(req,
     timeout=...)`. It reads nothing from the environment and carries the
     operator's proxy and CA. An `https://` operator proxy is reached over TLS,
     verified with the operator's CA beside the machine's store, with the
     `CONNECT` and its login inside that TLS and the target's own TLS inside the
     tunnel; a proxy whose certificate is not trusted is refused, naming
     `RR_OUTBOUND_CA_FILE`.

   Unset, every helper gives what a node passed before the setting existed.

   The node lint refuses (`outbound-client`) any client setting written by
   hand, outside the helpers:
   - a `trust_env` or `verify` keyword, dict key (`{'verify': ...}`) or
     subscript (`kw['verify'] = ...`);
   - another library's keyword for the same switch when it turns checking
     off: aiohttp's `ssl=False`, and `verify_certs`, `cert_reqs` or
     `verify_ssl` unless given a literal that keeps it on (`True`,
     `'CERT_REQUIRED'`);
   - `.trust_env =` or `.verify =`, and a context's own switches:
     `.verify_mode =` and `.check_hostname =`;
   - a call to `certifi.where`, `ssl.create_default_context`, `ssl.SSLContext`
     or `ssl._create_unverified_context`, under any import spelling
     (`import ssl as s`, `from certifi import where`), and a star import from
     `ssl` or `certifi`;
   - urllib's `urlopen`, `build_opener`, `install_opener`, `OpenerDirector`,
     `ProxyHandler` or `HTTPSHandler`, under any import spelling, and a star
     import from `urllib.request`: an opener built by hand takes neither the
     operator's proxy nor its CA, even one with `ProxyHandler({})`.

   A `verify=` given a helper's answer is not refused (directly, or through a
   name its function binds only from one). A literal `False` always is.

   The rule reads what is written, so it cannot see a client that is given
   nothing at all and whose library then ignores the operator's setting. A
   clean lint run means no node writes its own trust or environment. It does
   not mean every client takes the operator's proxy. One such omission it
   does check: an `aiohttp.ClientSession` whose requests do not spread
   `**aiohttp_kwargs()` (or a name the file binds from it) is refused. The
   helper's settings go on each request, spread directly or through a saved
   mapping, never on the session: a session built with them is refused too,
   since `ClientSession` takes no `ssl` keyword and would raise once the
   operator names a CA. A session bound to a variable is judged by every
   request the file makes through that same name (`self.session.get(...)`
   for a session bound to `self.session`). A request made through another
   name for it (`session = self.session`, then `session.get(...)`) is not
   counted, so make each request through the name the session is bound to;
   a session none of whose requests use its name passes when the file
   spreads the helper on any request. A session built in one file and used
   in another is not followed, so keep a session and its requests together.

   **Named exceptions.** Some sites are not a client's own trust or
   environment, and for those the rule has a named exception:
   - a library keyword that only shares the name: python-arango's
     `db(..., verify=)` pings and authenticates;
   - a node's own documented Verify TLS setting, handed to `requests`. Pass it
     as `verify=False` only when the setting is off, and otherwise pass
     nothing (or `verify=None`): `verify=True` on a call replaces the
     session's bundle, so a server whose certificate chains to the
     operator's CA would fail to verify.

   To add one:
   1. Add an `OutboundException` to `OUTBOUND_EXCEPTIONS` in
      `scripts/lint-node-code.py`. It names:
      - the node folder, the file, and the function the site sits in;
      - what the site is on, by dotted name: the call (`http.request`), the
        object an attribute is set on (`context`), or the dict a key is
        written in (`kwargs`);
      - the keyword, attribute or key (or none, for a call itself);
      - where the reason is about the value, the one parameter of that
        function the value must be (`value='verify_tls'`). A literal, a
        constant or another name is then still refused, and so is the
        parameter once the function binds it again or defaults it to
        `False`;
      - a reason a reader can check against the site.
   2. Make it as narrow as its reason: name the file, the function and the
      receiver whenever the reason is about one call.
   3. Add a test in `tests/test_lint_node_code.py` that the exception holds at
      that site, and that the same code in another file, function or node, or
      with another value, is still refused.

   A reviewer accepts an exception only when one of these holds:
   - the site is not a client's trust or environment at all;
   - it carries a setting the node documents (its README and its
     `services.json` field) that is on by default and turned off only by the
     user;
   - it carries a connection's own documented TLS mode with a standard
     meaning (libpq's `sslmode`), which the user chooses.

   The node test framework's two-replica harness (`nodes/test/framework/replicas.py`)
   runs a node's calls alternately on two independent replicas sharing only the
   server's state and files, and checks the answers match a single replica's.

3. Add a `services.json` (or `services.<variant>.json`) node definition. This is
   where you declare `classType`, `capabilities`, the `lanes` block (which makes
   the node wire-compatible with others), and the `propertyDefinitions` /
   `properties` config schema the canvas renders and the engine resolves.
4. Drop the node icon SVG next to `services.json` and reference it by filename:

   ```json
   {
     "icon": "my_node.svg"
   }
   ```

   The build pipeline auto-discovers every `nodes/src/nodes/<node>/*.svg`, no
   central registry to update. It also inspects each SVG and:

   - If the SVG is **monochrome** (one distinct fill/stroke color), it auto-rewrites
     the color to `currentColor` so the icon inherits the active light/dark theme
     color. Author the SVG in whichever single color you like (commonly `#000`);
     the theme handles re-tinting.
   - If the SVG is **multicolor** (two or more distinct colors, a gradient, or a
     pattern), it passes through unchanged and renders in its authored colors. Use
     this for brand logos.

   No theme flag, no manifest list to maintain.

5. Add `requirements.txt` for dependencies.
6. Optionally add a `test` section to `services.json` for automated testing (see
   [Node Testing](testing.md)).

---

## Publishing a node

A server takes nodes from its developers: anyone who holds the `node.publish`
permission on one of their teams may upload one. A published node runs under whichever runtime the operator
chose with `--runtime` (a subprocess, a container or a pod): a subprocess runs
the node's code on the server's own host, so whoever operates a server that
takes nodes from developers it does not trust runs it with `--runtime=docker`
or `--runtime=k8s`. A run downloads the version the server resolved for its
owner, over its own channel to the server, once it has started, unpacks it
into its `nodes/` folder, and loads the shared core and the nodes its pipeline
names, and no other folder beside them. Two versions of one node do not run at
once on runs that share a `nodes/` folder: the second starts once the run using
the first has stopped.

- **Upload.** `rocketride deploy add <node>.rrnode --kind node` stores the
  package as the next version of `<developerId>.<name>`, the folder inside it
  named `<developerId>__<name>`. The upload is refused if the package holds a
  symlink, a C++ node, a `_depends_hooks.py`, a folder named `services.*`, a
  name Windows rewrites on extraction (`\ : < > " | ? *`, a trailing dot or
  space), two paths that differ only in case, a requirements or `overrides.txt`
  file below the node's top folder, a requirement line that names an index, a
  URL, a direct reference (`name @ ...`) or a local path, or that holds an
  environment variable (`${NAME}`, which the installer would expand), services files over
  128 KiB together, or an icon that is not a plain SVG drawing. On Linux and
  Windows a run never installs `onnxruntime`: name `onnxruntime-gpu`, which
  also runs without a GPU. (A node in a container of its own, below, gets the
  packages it names, `onnxruntime` included; `onnxruntime-gpu` works in both.) The upload is also refused when the node could never load:
  no `services.json`, more than one services file (each would define the
  node's one type), no `IInstance.py` (or an `IInstance/` package with its
  `__init__.py`) at the node's top folder, or a module the engine imports by
  name that does not compile: the node's top `__init__.py`, `IGlobal.py`,
  `IInstance.py` or `IInstance/__init__.py`, `IEndpoint.py` and
  `IValidator.py` (the server compiles each one and runs none). One of these
  over 1 MiB is refused without being compiled. Any other `.py` file (a
  helper, a fixture, a template) is not compiled and may pass 1 MiB; it is
  read for its imports (below). A module the engine imports may hold a line
  of at most 16 KiB (the longest in the repo is under 1 KiB) and at most
  2,000 braces inside f-strings (each replacement field `{...}` opens one, as
  does a dict or set written in a field; the most in any file of the build's
  nodes is 108), limits that bound the time the compile check takes. The upload
  is also refused when the node's name (after `<developerId>.`) is empty,
  does not start with a lowercase letter, or holds any character other than a
  lowercase letter, a digit or `_`; when it takes the name of a node the
  platform provides, seeded or not (a node of the build, a type the engine
  defines itself such as `rocketride.null`, `rocketride.filesys` or
  `rocketride.zip`, a test node, and `rocketride.core`; a server whose seed
  manifest is there but cannot be read refuses every `rocketride.` name, since
  which names the build reserves is unknown). A Python node of the folder a
  server is started `--nodes` with, in a folder of its own, may be uploaded
  under its name, to run it in a task container. The upload is refused when
  the node's folder name is over 242 bytes (a run installs the node beside a
  lock file named `.rrnode-lock-<folder>`), when a file or folder name in it
  is over 255 bytes, which no file system takes, or a path over 512 bytes, which
  leaves room under the path limits (1,024 bytes on macOS) for the folder a run
  unpacks into;
  and when a `.py` file imports another node (`nodes.<other>`, or a relative
  import that climbs out of the node's folder): a run holds only the nodes its
  pipeline names, so a node imports only its own folder and `nodes.core`.
  This check is an early warning, not a guarantee: an import made at run time
  (`importlib`) is not seen, and the upload reads a helper only while it can
  do so in bounded time. It reads the modules the engine imports first, then
  the other `.py` files up to 4 MiB of Python in all (the largest node the
  build ships holds under 0.4 MiB), each read as UTF-8 whatever its coding
  cookie; a helper past that, with a line over 16 KiB, or that Python cannot
  tokenize (an unclosed bracket or string) is not read for imports, and is
  not refused.
- **Packages.** A server that gives published nodes containers of their own
  (`RR_CUSTOM_NODE_RUNTIME`, without `--runtime=docker` or `k8s`) prepares the
  node's packages during the upload, which then answers after a few seconds or
  some minutes (7 at most). They are ready-made wheels for Linux x86-64 on
  Python 3.12 from PyPI, locked with their hashes: a package without such a
  wheel refuses the upload, and so does a version other than the one the node's
  container already holds (the message names both). The answer's `box` says how
  the node runs: `light`, in a container of its own beside the pipeline, or
  `whole`, in a container that runs its whole pipeline, with the `reasons`: an
  `IEndpoint`, storage or GPU work, a pipe of its own (`getPipe`, `putPipe`), a
  `writeTag` or `validateConfig` hook, `currentObject.response`,
  `self.instance.isRequestCancelled()`, the engine's own `self.instance.open`
  and the like, a model's token counter (`GetTokenCounter`), an import that
  fails there, compiled packages on a server that is not x86-64, or packages
  over 500 MB, 60,000 files or 150 packages. In a pipeline with one `whole` node its
  other published nodes run in that container too. After a server upgrade that
  changes the packages its containers hold, a `light` node with packages runs
  `whole` until it is uploaded again. A node with an `IEndpoint` is not
  prepared: the upload only checks its requirements against the versions the
  engine holds, and its packages install when its run starts. Any other server,
  one started with `--runtime=docker` or `k8s` included, skips all this and
  installs as described under **Run**, where a package that cannot be
  installed fails the run and not the upload.
- **In a container of its own.** A `light` node has what a node in the engine
  has, but for this:
  - Every package it imports is in its `requirements.txt`. The container holds
    the engine's baseline and the packages of `ai`, `ai.common` and `ai.web`,
    not what other nodes install (`torch`, `cv2`, `boto3`, `jinja2`, `scipy`).
    `nodes.core` is not there: a node that imports it at the top runs `whole`.
    Nor are the server's programs, `ffmpeg` among them: take one from a
    package, such as `imageio-ffmpeg`.
  - What crosses between the node and the pipeline is `None`, `bool`, `int`,
    `float`, `str`, `bytes`, `list`, `dict`, `tuple`, `set`, `date`, `time`,
    `Decimal`, the engine's own types and numpy values (as Python numbers and
    lists). A kind of `dict`, `list` or `tuple` (an `OrderedDict`, a named
    tuple) arrives as the plain one, and so does a kind of date or time (a
    pandas `Timestamp`; `NaT` as `None`), an enum that is also a `str` or an
    `int` as its value. A `UUID`, any other enum or a dataclass of the node's own,
    a `timedelta`, a `bytearray` or a `deque` is refused: send `str(value)`
    or its fields. One call carries one `bytes` value.
  - `self.IEndpoint.endpoint` has `jobConfig['nodeId']` and a `bag` that only
    this node fills, and nothing else. `self.logger()` sends its events while
    the request's call runs, not after it.
  - One request takes 32 MB out of the node, in one message or many, counted
    again from each object it opens. Past that the request fails and the node
    goes on. The server's operator may set another size.
  - `self.instance.currentObject.metadata` is not carried,
    `engLib.getVersion()` raises, and `engLib.isCancelled()` always answers
    `False`.
  - One request's calls on the engine go one after another: threads of the
    node that call tools at the same time get their answers in turn.
  - `endGlobal` has two minutes.
  - It can write to `/tmp`, `/var/tmp` and its home folder, and nowhere
    else. They are one folder, which is empty in each new container.
  - What the node prints reaches the run's log, 256 KB of it.
- **Publish.** `--deploy-to @me` or a team on the upload, or
  `rocketride deploy` later, points a rung at a version, as for a pipe.
  `@public` takes a version only once its review is approved (on a server
  without reviewers, any version that did not fail). No rung takes a seeded
  version whose files were not all stored (build `seeding` or `failed`), and
  a run passes over a rung left on one, so the next rung serves.
- **Catalogue.** The node catalogue and pipeline validation list a published
  node, at the version its rungs serve, only to the people it is published to;
  a node on `@public`, to everyone.
- **Run.** A pipeline names the node by its id (`acme.echo`). Each run
  resolves the version its caller's rungs serve, and refuses a node no rung
  serves them. Two versions of one node never share an engine, and while one
  runs, a run that needs another version of that node is refused. Before the
  node loads, the run solves its requirements against the server's pins
  (`uv pip compile -c`) and refuses, naming them, nodes that cannot be
  installed together. The run's environment holds exact names only.

## Converting a Custom Node from 1.x

A node written for a 1.x server does not load on 4.0 until it follows the
contract above. In order:

1. **Definition.** Rewrite `preconfig` / `fields` / `shape` as
   `propertyDefinitions` / `properties` by hand, following
   [the services schema](services-schema.md). Nothing converts a node
   definition: the `rocketride node convert` command is removed. Rewrite the
   configurations already saved against the old definition by hand as well:
   nothing converts a saved pipeline either, and a config that does not fit the
   new definition is refused at validate, start and publish, naming each
   setting it does not declare.
2. **Layout.** Move each class into its own file (`IGlobal.py`,
   `IInstance.py`, `IEndpoint.py`, `IValidator.py`) and leave `__init__.py`
   with the license header only.
3. **Configuration.** Replace `Config.getNodeConfig(...)` and
   `getMultiProviderConfig(...)` (both deleted) with `self.config` in
   `IGlobal` and `self.settings` in `IInstance`. Both are read-only properties
   on the base classes: remove any 1.x class attributes (`config = None`,
   `settings = None`) that would shadow them, and remove assignments such as
   `self.config = ...` or `self.config = None` in `beginGlobal`/`endGlobal`.
   A `param`-flagged key is read from `self.settings`; `self.config` refuses it.
4. **Validation.** Delete the `OPEN_MODE.CONFIG` guards and move semantic
   checks into an import-light `IValidator.py`. Heavy imports may move to the
   top of `IGlobal.py` and `IInstance.py`.
5. **Lifetime.** An `IInstance` lives for one request (one binding), not for
   the pipe: `beginInstance` and `endInstance` run per request. Move anything
   that must outlive a request into `self.state` or `self.files`, and keep
   only caches (never caller data) on `IGlobal`.
6. **Output.** Send what the caller should see with `self.instance.sendSSE`,
   or a `self.logger()` taken in the call when a worker thread sends it (see
   "Where a node's messages go" above).

---

## Prototyping a Node

Build the node in `nodes/src/nodes/<node>/` and run the engine from this repo.
Its `services.json` uses `"path": "nodes.<node>"`, the same as every node that
ships with the engine, and its `IGlobal` installs the node's own
`requirements.txt`.

A local node exists only on the engine that loads it. An app published to the
store can depend on a custom node once that node is published and public. On
RocketRide Cloud, RocketRide reviews it first; a self-hosted server has no
review step (see
[Custom Nodes in Apps for the Store](../../../CONTRIBUTING.md#custom-nodes-in-apps-for-the-store)).
A node of general use can also be contributed to the catalog (below).

```text
nodes/src/nodes/my_node/
├── __init__.py          # package marker only -- no re-exports (see "Adding a New Node")
├── services.json        # "path": "nodes.my_node"
├── IGlobal.py
├── IInstance.py
└── requirements.txt
```

A node developed this way is already in the right place to ship: follow the
[contributing guide](../../../CONTRIBUTING.md) and open a pull request.

Developing a node **outside** this repo is the point of the node rail, and the
local half of it is not built yet. Until it is, a node is developed here.

---

## License

MIT License, see [LICENSE](../../../LICENSE).
