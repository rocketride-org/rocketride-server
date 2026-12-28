---
description: "The agent reference for writing RocketRide .pipe files: format and field order, lane wiring, configuration, common patterns and pitfalls."
---

# RocketRide Pipeline Authoring Guide

The single reference for writing RocketRide `.pipe` files — format, wiring,
configuration, patterns, and pitfalls in one place.

The connected server's catalog lists every pipeline component. The client's `getServices()`
gives each one's name, classType, lanes, and invoke, and `getService(provider)` gives one
component's full detail, config schema included. A local checkout keeps everything you need
while authoring in the workspace:

```text
.rocketride/services-catalog.json   # ALL pipeline components: name, classType, lanes, invoke
.rocketride/schema/<provider>.json  # per-component detail: lanes, invoke, config schema
.rocketride/docs/                   # these documentation files
./pipelines/                        # conventional home for your .pipe files
.env                                # this machine's client settings (ROCKETRIDE_URI, ROCKETRIDE_APIKEY); never pipeline keys
```

**The catalog is the source of truth.** It is generated from the connected server and may list
pipeline components this document does not mention. Always confirm a provider name, its lanes,
and its `invoke` requirements in the catalog (`getServices()`, or `.rocketride/services-catalog.json`
locally) before wiring it. For
client SDK usage (`client.use()`, `client.chat()`, `client.send()`), read
ROCKETRIDE_python_API.md or ROCKETRIDE_typescript_API.md.
A pipeline bundled in a store app may use built-in nodes and custom nodes that
are public (on RocketRide Cloud, after a RocketRide review): see 'Custom nodes
in a store app' in `ROCKETRIDE_APPS.md`.

---

## The .pipe File Format

**Extension:** `.pipe` (required). Not `.json`. Conventional location: `./pipelines/`.

> **Pitfall 1 — wrong extension.** RocketRide tooling looks for `.pipe` files specifically;
> `my_pipeline.json` will not be picked up.

### Exact field order

`components` **must be the first field**. `project_id`, `viewport`, `schema` and `version` go at the
bottom. This is the canonical layout the editor tooling expects and every shipped example uses.

> **Pitfall 2 — `project_id` at the top.** Files with `project_id` or `source` before
> `components` can be mis-recognized by the editor, which may discard or overwrite the
> `project_id`. Always put `components` first.

### Minimal valid skeleton

```json
{
	"components": [
		{ "id": "webhook_1", "provider": "rocketride.webhook",
		  "config": { "hideForm": true, "mode": "Source", "type": "rocketride.webhook" } },
		{ "id": "response_1", "provider": "rocketride.response_text", "config": { "laneName": "text" },
		  "input": [{ "lane": "text", "from": "webhook_1" }] }
	],
	"project_id": "echo",
	"viewport": { "x": 0, "y": 0, "zoom": 1 },
	"schema": 2,
	"version": 1
}
```

### Top-level fields

| Field | Required | Position | Rules |
| --- | --- | --- | --- |
| `components` | yes | FIRST | Array of pipeline component objects; every `id` unique |
| `project_id` | yes | bottom | Literal short id, unique per file: one dot-free segment of letters, digits, `_` or `-`. Never a variable |
| `viewport` | yes | bottom | Editor pan/zoom state; default `{ "x": 0, "y": 0, "zoom": 1 }` |
| `schema` | yes | bottom | The pipeline format marker; write `2` |
| `version` | optional | bottom | Not read: the format is the `schema` marker. Shipped files carry `1`; leaving it out changes nothing |
| `source` | optional | — | ID of the entry-point component; see Source Nodes |
| `name`, `description` | optional | — | Display name (the registry's `pipelineName`; the file stem when absent) and store description |
| `store` | optional | — | The store listing block; a pipe deployed without one gets the default block (see below) |
| `roots` | optional | — | Team or org storage places the run's owner must be able to reach for the run to start (see below); a node's `self.files` never reaches them |

**`project_id`** is the permanent identity of the pipeline (runtime events and deploy history
key on it): a literal short id, unique per file, one dot-free segment of letters, digits, `_`
or `-`, which also names the file (`pipelines/<id>/<id>.pipe`; `rocketride pipe new <id>`
writes both). The deploying organization attaches its developer id. Never reuse one.

> **Pitfall 3 — placeholder in `project_id`.** `project_id` is written as a literal: tooling
> reads it straight from the file, and nothing fills a `${...}` placeholder anywhere in a pipeline.

**Wrapper note:** some existing files wrap the pipeline as `{ "pipeline": { ... } }`; the
client unwraps this on load. Author the flat form.

### Where a node's state and files live

A node keeps what must survive a call behind two doors the server answers,
`self.state` (small JSON values) and `self.files` (files). Neither is keyed by
the pipeline: whose data a door reaches is decided by the server for every
request, never across an organization.

- **A request with a caller** (a webhook, a chat, a tool call), on every rung
  (`@me`, a team, `@org`, `@public`, a pipeline you sent included): the default door is the
  **caller's own**; `@team` is the caller's default team; `@org` the caller's
  organization; `@<team name>` that team of the caller's organization, for a
  member only. Two people calling one team deployment never see each other's
  state or files, and a caller from another organization reaches that
  organization's data, never the publisher's.
- **A run with no caller** (a listener, a scan): the rung it was started from
  (a person's run that person, a team deployment the team, an org deployment
  the organization); `@team` and `@org` where the rung has them, `@me` only on
  a person's, never a team name.

A node chooses another scope with `self.state.team`, `self.files.org` or
`.scope(word)`, such as `self.state.scope('@Development')` (`at(word)` is the
same call on these two doors); a files path
may also begin with the word (`@team/reports/q3.txt`). The managed database
nodes reach their database through three more doors resolved the same way
(`self.database`, `self.vector`, `self.graph`); their `scope` setting is the
word they pass.

- **State** is one pool per scope: up to 64 keys shared by every node of
  every pipeline that reaches the scope, with no pipeline address and no node
  id in a key. A node names its keys `<provider>.<key>` (the node lint checks
  it); the write that would add a 65th key is refused, naming the key prefixes
  holding the most. Every value expires within 7 days of its last write.
- **Files** live in one reserved folder of the scope's file space,
  `.node-storage`, beside `.projects` and `.agents`. A node reaches anything
  inside it and nothing outside it; the folder is shared by every node that
  reaches the scope, so nodes name their files and folders after their
  provider (`tool_gcs/...`). To hand a node files (skills for `tool_skills`,
  documents for the File Store Source), put them in `.node-storage` of the
  right file space with the file browser or the SDK's `fs_*` methods. In a
  person's own file space the folder holds one folder an org, named by the
  org's id (`.node-storage/<org id>/...`): a member of two orgs has a set of
  node files in each. A team's and an org's `.node-storage` hold the files
  directly.

### The `roots` list

```json
"roots": ["@Development/kb", "@org/shared"]
```

`roots` names team or org storage places (`@<team>/...` by name,
`=team/<tid>/...` by id, `@org/...`) that the run's owner must be able to
reach: when the run's control starts, every entry is resolved through the
run's OWNER (a user reaches the teams where they hold `task.store` and the org
with `org.admin`; a team its own tree; the org the org tree), and an entry the
owner could not reach refuses the start, naming it. A pipeline that declares
roots cannot be published to `@public`. A node's `self.files` does not reach a
declared root: node files live in `.node-storage` only.

### The `store` block (store listing)

A pipeline's store listing is a root block `store` beside `project_id`, `name`,
`description` and `source` — never duplicating them. It mirrors an app's `appManifest`
listing fields and carries exactly these keys (an unknown key is an error naming it). The
listing's title is the pipe's `name` (at most 300 characters) and its description the pipe's
`description` (at most 1000); an app's `appManifest` `name`, `description` and `categories`
keep the same bounds. A deploy past a bound is refused naming the field:

| Key | Type | Meaning |
| --- | --- | --- |
| `version` | string | The pipeline's own version, `major.minor.patch` (optional pre-release tag), as an app's package version: what its tile shows. The registry's version number is counted by each deploy |
| `tagline` | string | One line for the store card, at most 300 characters |
| `categories` | string[] | Store categories: at most 20, each at most 64 characters |
| `tags` | string[] | Free tags: at most 20, each at most 64 characters |
| `icon` | relative path | The icon, relative to the pipe file's directory. Optional: a pipeline without an icon leaves it unset |
| `readme` | relative path | The store page (markdown), relative to the pipe file's directory |
| `links` | `{ label: url }` | Links the listing shows: at most 20, each label at most 300 characters and each URL at most 2048 |
| `mode` | `free` \| `subscription` \| `paywall` | Monetization mode |
| `billing` | `{ plans: BillingPlan[] }` | Pricing plans, the app's plan shape (`nickname`, `amountCents`, `currency`, `interval`, `metadata?`) |

`rocketride pipe new <id>` stamps the default block:

```json
"store": { "version": "1.0.0", "tagline": "", "categories": ["pipeline"], "tags": [],
           "readme": "./README.md", "links": {}, "mode": "free", "billing": { "plans": [] } }
```

The default block names no icon, and the scaffold writes no icon file. Declare `icon` only
when the file is beside the pipe: a declared icon must be in the pack.

**Every pipeline carries the block when it is deployed.** A version stored by an earlier release can lack it. A pipe without one still validates and runs.
When it is deployed, the packer (`rocketride deploy add`, `addPipe` / `add_pipe`, the DEPLOY
card) adds the default block, keeping `readme` only when `README.md` sits beside the pipe;
the file on disk is not rewritten. A pipeline dict sent to `deploy.add` without a block gets
the default block on the server, without `readme`. The engine never sees the block (the
server drops it from the task file).

**What a deploy packs** (`rocketride deploy add pipelines/<id>/<id>.pipe`,
`client.deploy.addPipe(pipePath)` / `add_pipe(pipe_path)`): the `.pipe` itself, the declared
`readme` and `icon`, and every file the README references through a markdown image
`![alt](path)`, a markdown link `[text](path)` or an HTML `<img src="path">`, resolved
relative to the README and laid out as the files sit relative to the pipe (a readme at
`docs/README.md` referencing `../images/a.png` packs `docs/README.md` and `images/a.png`).
`http(s)://`, `data:`, `mailto:`, `#anchor` and protocol-relative references are skipped.
Nothing unreferenced is packed; two pipes in one folder are two pipes and may share files.
A declared or referenced file that is missing, or whose real location is outside the pipe
file's directory tree, fails the pack with an error naming it; an undeclared readme is only
a warning, and an undeclared icon is not reported at all. The README must be UTF-8 text: one
in another encoding (Latin-1, UTF-16) or with a NUL character is refused by name before
anything is sent. Caps: readme 1 MiB, icon 256 KiB, each referenced file 10 MiB. The
server holds a packed file that is the readme or the icon under another spelling (another
letter case, `./`, `//`) to that file's cap: a store that folds names writes it as that
file.

---

## Component Fields

### `id` (string, required)

Unique within the pipeline, with no dot. Convention: the node's name without its namespace,
then `_<n>` (`chat_1`, `llm_openai_1`). Other
components reference it in their `input`/`control` arrays.

### `provider` (string, required)

The exact `name` of a pipeline component from the catalog (`getServices()`): the node's full
name, `<namespace>.<name>`. Every node RocketRide ships is `rocketride.<name>`
(`rocketride.webhook`, `rocketride.llm_openai`); a bare `webhook` is refused. A provider
not in the catalog does not exist — never guess provider names.

### `config` (object)

Write a `config` object on every component, even `{}`. A component without one, or with
`null`, is read as having an empty one; any other value that is not an object is rejected
with `missing 'config' object`. Common shapes:

- LLMs: `{ "connection": "<name>", "model": "<id>" }`; the node holds no key (see Connections). A local model (`llm_ollama`) too: its Ollama connection holds the server's address (`serverbase`), and the node holds none
- Profile-based (`embedding_transformer`, some vector/graph stores): `{ "profile": "<name>", "<name>": { ...overrides } }`
- Source nodes: `{ "hideForm": true, "mode": "Source", "type": "<provider>" }`
- Tool nodes: `{ "type": "<provider>" }`; `memory_internal`: `{}`

String values are written as they are; nothing fills a `${...}` placeholder (see Profiles & Config).

### `input` (array; required on non-source, non-invoked components)

Data-lane connections into this component:

```json
"input": [
	{ "lane": "text", "from": "parse_1" },
	{ "lane": "text", "from": "ocr_1" }
]
```

`lane` must be a known lane name; `from` an existing component id. Multiple inputs are
allowed, and one component's output can feed many consumers (each lists its own `input` entry
— no fan-out syntax). Source components and invoked components (tools, controlled LLMs,
sub-agents) have **no** `input` array.

> **Pitfall 4 — disconnected components.** A non-source component with neither `input` nor
> `control` receives nothing. Every data component must be reachable from a source, and data
> flow must be acyclic — never wire two components into a loop.

### `control` (array, optional)

Control-plane (invoke) connections. Goes on the **controlled** node — see Control Connections
& Invoke.

### `ui` (object, optional)

Canvas layout: `"ui": { "position": { "x": 240, "y": 200 }, "measured": { "width": 150, "height": 66 } }`.
Optional for machine-run pipelines; when humans will open the file, set positions (nodes must
not pile up at 0,0): left-to-right, ~220px x-spacing from `x:20, y:200`; width 150; heights 66
standard / 86 agents / 40 tools / 135 vector DBs. Control-plane nodes sit ~160px **below**
their invoker; sub-agent tiers stack further down.

---

## Lanes

Lanes are typed data channels. A connection is valid ONLY when the output lane of the upstream
pipeline component matches an input lane the downstream one accepts. Both sides are in the
catalog's `lanes` field: each key is an input lane, its value array the output lanes produced
from it. An empty output array `[]` means the component consumes with no output — a valid
terminal node (stores, responses).

### Lane types

| Lane | Data |
| --- | --- |
| `tags` | File metadata / raw file info from sources |
| `text` | Plain text |
| `table` | Structured / tabular data |
| `documents` | Chunked, embeddable document records |
| `questions` | Query/prompt envelopes flowing toward a model |
| `answers` | Model/agent responses |
| `image`, `audio`, `video` | Media payloads (streamed) |
| `json` | JSON payloads (produced by `webhook`/`filestore`, consumed by `response_json`) |

### Typed matching and converters

If lane types don't match, insert a converter — consult the catalog for a node that accepts
your source lane and produces the target lane (e.g. `frame_grabber`: video → image;
`accessibility_describe`: image → text). Common transformations:

| Input | Component | Outputs |
| --- | --- | --- |
| `tags` | `parse` | `text`, `table`, `image`, `video`, `audio` |
| `text` | `preprocessor_langchain` | `documents` |
| `text` | `question` | `questions` |
| `documents` / `questions` | `embedding_transformer` | same lane, with vectors added |
| `documents` | `qdrant` (store mode) | — (stored, terminal) |
| `questions` | `qdrant` (search mode) | `documents`, `answers`, `questions` |
| `questions` | `llm_openai` | `answers` |
| `image` | `ocr` | `text`, `table` |
| `audio` | `audio_transcribe` | `text`, `documents` |
| `tags` | `llamaparse` / `landing_ai_parse` / `reducto` | `text`, `table` (Pattern 16) |
| `text`, `answers` | `audio_tts` / `tts_openai` / `tts_elevenlabs` | `audio` (Pattern 17) |
| `video` | `twelvelabs` | `text` (Pattern 19) |
| `image` | `image_vision_*` (openai/gemini/mistral/ollama) | `text` (Pattern 24) |
| `image` | `image_cleanup` / `background_removal` / `pose_estimation` / `depth_estimate` | `image` (+ `text` — Patterns 25/26) |
| most data/media lanes | `filestore` | `json` file reference (Pattern 18) |

> **Pitfall 5 — mismatched lane types.** Wiring `{ "lane": "tags", "from": "webhook_1" }` into
> a preprocessor fails: preprocessors accept `text` — put `parse` between them
> (`tags → parse → text`). A lane name that doesn't exist at all is rejected at validation
> with `input has unknown lane <lane>`.

### Hidden `_` lanes

Lane keys prefixed with `_` are **hidden internal lanes** — the canvas does not render them
and you never reference them in `input` arrays. The one you will meet is `_source`: the entry
lane of source nodes (and of `tool_pipe`). Its value array is what the node **produces** —
`chat` has `"_source": ["questions"]`, so downstream wires
`{ "lane": "questions", "from": "chat_1" }`.

### Media lanes are streamed

`image`, `audio`, and `video` stream in chunks rather than as single payloads, so arbitrarily
large media flows with bounded memory — and one object can produce **several streams on one
lane** (a frame grabber emits many `image` streams from one video). Wiring is unchanged; just
expect a media lane to deliver multiple items per input object.

### Discovering lanes

`getServices()` (local copy: `.rocketride/services-catalog.json`) has every component's `lanes`
map in one result; `getService(provider)` (local copy: `.rocketride/schema/<provider>.json`) adds
one component's description, invoke requirements, and config detail.

---

## Profiles & Config

### Config is a tree addressed by the schema's paths

A component's `config` stores ONLY the values you set, at the paths the node's schema
declares. A **selector** (an enum whose values carry their own property sets, e.g.
`strategy`, `model`, `authType`) is stored at its own path; the leaves of the chosen branch
live under the branch value; leaves shared by every branch sit at the root. Defaults are
never written: an absent key means "the node's default", so a better default shipped later
flows through.

```json
"config": {
	"model": "gpt-5.5",
	"temperature": 0.2
}
```

- Switching a selector writes ONE key. The other branch's block stays in the file (not
  validated, not read) so switching back finds its values intact.
- A key the schema does not declare is a HARD error at validate, start and publish, naming
  the key. The only tolerated extra is the editor's `name`.
- The resolver validates every reachable leaf (type, min, max, enum, required, minLength).
- Discover a component's schema with `get_service(provider)` / `getService(provider)`; the
  catalog summary carries no config schema.

### Pipelines written against the old format

Pipelines saved before this format stored a `profile` key, a block named after the profile
and flat keys, plus a per-node `"parameters": {}` stub, and carried no format marker.
Nothing converts them any more: a whole pipeline without `"schema": 2` at its root (a
number with an integer value of at least 2: write `2`; `2.0` is the same marker; a fraction,
a number below 2, a boolean, a string and `null` do not count) is
refused at validate, start and publish with `This pipeline was saved without its format
marker: add "schema": 2 to the pipeline` (a deployed version: `... and publish it again`).
The engine holds the same rule, in the same words, on the paths it owns alone (a hand-made
task file, a loader), and it reads only that marker: a `version` key is ignored.
Rewrite such a file in the current format: each setting at its schema path, the old
`profile` replaced by the node's own selector value, and no `parameters` stub. Then add the
marker. A setting the node no longer declares is refused by name, so the editor's node panel
points at each leftover.

### LLM model selection (`llm_openai`)

`model` selects the model, and each value already carries its token limits, so set
`modelTotalTokens` only under `custom`:

| `model` | Context (total/output tokens) |
| --- | --- |
| `gpt-6.3-astra`, `gpt-6.2-astra` | 1,050,000 / 128,000 |
| `gpt-6.2-sol` (default), `gpt-6.1-sol`, `gpt-6-sol` | 1,050,000 / 128,000 |
| `gpt-6.1-terra`, `gpt-6-luna`, `gpt-6-astra` | 1,050,000 / 128,000 |
| `gpt-5.6-sol`, `gpt-5.6-terra`, `gpt-5.6-luna` | 1,050,000 / 128,000 |
| `gpt-5.5`, `gpt-5.5-pro` | 1,050,000 / 128,000 |
| `gpt-5.4-mini` | 400,000 / 128,000 |
| `chat-latest` | 400,000 / 128,000 |
| `custom` | you supply `customModel` and `modelTotalTokens` under `custom` (see also `llm_openai_api` for OpenAI-compatible endpoints) |

The schema also lists deprecated models, which a pipeline that already names one keeps; check
`getService('rocketride.llm_openai')` when you need one.
Other LLM providers follow the same pattern — e.g. `llm_anthropic` defaults to
`claude-sonnet-5-5`. Every LLM provider node takes a connection and holds no key: its config
names the connection (`"connection": "OpenAI"`), and `model` must be one the connection allows
(see Connections).

### Embedding model selection (`embedding_transformer`)

Profiles: `miniLM` (fast), `miniAll` (balanced), `mpnet` (quality), `custom`. Server-side —
no API key: `"config": { "profile": "miniLM" }`.

**Ingestion and search must use the same embedding model** (same vectors, same dimensions),
and **every vector store needs an embedding component in front of it** — for `documents` being
stored and for `questions` being searched.

### No placeholders: where values go

Nothing fills a `${ROCKETRIDE_<NAME>}` placeholder, or a `${...}` of any other name. In a
pipeline it is ordinary text: neither the server, the engine nor a client fills it, and its
setting takes it as it takes any other text (a setting that must be a number refuses it). A node that reads
it as a key or a URL gets those characters, not a value. The engine's `$ENV[...]` macro is
refused at validate and every start, naming the node and the field, its sentence ending "Put
the value in the node's settings or its connection." Stored org, team and user environment
variables have been removed: nothing reads them, and the account calls that read or wrote them
are refused.

Every value goes in one of three places:

1. **A secret (API key, token, password, sign-in grant) is a field of the node's connection.**
   A node never holds a secret in its settings. A node that needs one takes a connection, and the
   pipeline file names it: `"config": { "connection": "OpenAI", ... }`. The person who runs it
   (or their team, or the workspace) holds a connection of the node's type by that name in
   Settings > Agent Connections; over MCP, `describe_component` gives the setup steps. See
   "Connections" below.
2. **Any other value is written in the node's setting:** model name, URL, collection, ids, paths
   and prompts (`"instructions": ["Answer questions about our refund policy."]`). A setting the
   connection narrows (the `model` of an LLM node, the `database` of a database node) is written
   here too, and must be one the connection allows.
3. **A value that should vary per request is a pipeline parameter:** a field the node marks
   `"param": true`, mapped in the pipeline's `parameters` and passed per call with
   `submit`/`pipe`/`send` params. Only a param field can be one, never a secret, and never
   `connection`. A setting the connection narrows may be a parameter: the node refuses a value
   its connection does not allow.
   Each entry of the map points a public name at one setting, `"<public name>": "<nodeId>.<setting>"`.
   When more than one setting of the node carries the short name (a setting each choice of a
   selector has, such as `windowSize` under `iqr`, `rolling_avg` and `z_score`), write the
   specific path: `"window": "det.iqr.windowSize"`. Validate, publish and start refuse the short
   form (`det.windowSize`) with `is ambiguous: name one of ...`, listing each path it could mean.

Two fields are always written in: `project_id` (Pitfall 3) and a node's `connection`.

Keys do not go in `.env` or any other file: a node that needs a key names its connection
(point 1), and validate's `credentials[]` says, per node, whether that connection is `bound`,
`unbound`, `insufficient` or `unchecked`.

> **Pitfall 6 — a placeholder for a prompt.** `"instructions": ["${ROCKETRIDE_SUPPORT_PROMPT}"]`
> is not filled: the agent gets those characters as its prompt. Write the prompt itself in
> `instructions`.

---

## Connections

A **connection** holds what a node needs to reach an outside service: an API key, a database
login, a token, a sign-in. It is kept in the server's keyring, never in a pipeline file. A
connection has:

- a **type**, the kind of service (`openai`, `anthropic`, `qdrant`, `postgres`);
- a **name**, 1 to 64 characters: letters A to Z in either case, digits, space, `-`, `_` and `.`.
  Names compare without regard to case, and one owner cannot have two connections of one type
  whose names differ only by case;
- an **owner**: a person, a team, or the workspace (the organization);
- its **fields**: plain fields (a host, a region) and secret fields (a key, a password);
- **what it allows** (`scopes`): which values of the node's own settings it may be used for, such
  as which models.

Three places hold JSON about connections. Each example below says which one it is:

- a node's **`services.json`**, written by the node's author and shipped with the node;
- a **connection**, stored in the keyring and created on the connection screen (Settings > Agent
  Connections) or with `client.credentials.create`;
- the **pipeline file** (`.pipe`), written by whoever builds the pipeline.

### A node names its connection

A node that takes a connection names it at the root of its `config`, as the first key by
convention. Pipeline file:

```json
{
	"id": "llm_1",
	"provider": "rocketride.llm_openai",
	"config": { "connection": "OpenAI", "model": "gpt-5.5" },
	"input": [{ "lane": "questions", "from": "chat_1" }]
}
```

- The value is a name, never a key. The pipeline holds no secret.
- `connection` is never a parameter: no caller can choose it per request.
- **Standard name.** Each type has one: its `label` from the node's `services.json`, with every
  character outside `A-Z a-z 0-9 space - _ .` turned into a space, ends trimmed and runs of spaces
  made one. `Anthropic` gives `Anthropic`; `SharePoint (app)` gives `SharePoint app`.
  `client.credentials.types()` answers it as `standardName`. Write the standard name unless the
  person keeps their connection under another name. The canvas writes it into a dropped node
  when a connection of that name is available. A run never assumes it: a node that names
  nothing is refused.
- **Which nodes take one.** A node takes a connection when its `services.json` has a
  `credentials` block. A block with a `when` applies only while the node's own settings match it:
  `"when": { "authType": ["connection"] }` means the node takes a connection only when its root
  setting `authType` is `connection` (`tool_http_request`, `tool_git`). The services list and
  `getService` carry the block, `when` included, as `credentials`. Validation answers per node,
  in `credentials[]`, exactly the nodes that take one with the config given.
- A `connection` key on a node that takes none is refused: `Node "<id>": unknown config key
  "connection": the node takes no connection here`.
- A node that takes one and names none is refused at a run (`no_connection_name`), and at publish
  and deploy: `Node "<id>" takes a <Label> connection and names none: set the name of the
  connection it runs on`.

Standard names you will write often: `OpenAI`, `Anthropic`, `Mistral AI`,
`Qdrant`, `Pinecone`, `PostgreSQL`, `MySQL`, `Telegram bot`, `Slack bot`, `n8n`, `HTTP API`,
`MCP server`, `Landing.ai`, `Cognee`, `Google`, `Microsoft 365`. For any other node, read its
`credentials.label` in `getService(provider)` and apply the rule.

### How the name is found

- **A person's run** looks the name up for the node's type as the person's own connection, then
  their home team's, then the workspace's. The first one found is used. This holds for every
  pipeline they run, whoever published it: a person from another organization who runs a public
  pipeline uses their own organization's connections, never the publisher's.
- **A run with no person** (a schedule, a webhook, run-now) starts at the level the pipeline was
  published on: a team publication reads the team, then the workspace; a workspace or public
  publication reads the workspace; a personal publication reads its publisher's own three
  levels. A personal publication's unattended run is refused once its publisher has left the
  organization (`TASK_AUTH_REQUIRED` with `reason: "publisher_left"`).
- **Nothing falls through.** When the name finds a connection that is disabled, needs signing in
  again, or does not allow what the node asks for, the run is refused, even when a level further
  up holds a usable one.
- A connection added or overridden is found at the next start. An edit to a connection a run is
  using reaches that run's next request; work already running keeps the old secret until it ends,
  and a source that drives itself (a listener, a scan) keeps it for its whole run, so restart such
  a run to use the edit. Disabling or deleting the connection ends the runs using it. A person
  removed from the team or organization that owns a connection (or who leaves it) has their own
  runs that found it ended, with reason `connection no longer reachable`; other people's runs on
  it go on. This holds on the server process that takes the change and on every process its
  message reaches; a run on a process the message does not reach continues until it ends, and
  the failure is logged.

### What a connection allows

A node's author says which of the node's own settings a connection may narrow. The node's
`services.json`, in its `credentials` block:

```json
"scopes": [{ "field": "model" }]
```

The allowed values are held in the connection, by setting name. A connection in the keyring:

```json
{ "scopes": { "model": ["claude-haiku-5-5", "claude-sonnet-5-5"] } }
```

`{ "model": "*" }` allows every choice, including ones added later; `{ "database": ["sales",
"inventory"] }` lists text values; `{ "tenant": ["acme"], "database": ["sales"] }` narrows two
settings. A setting absent from the map allows nothing. How the node declares the setting decides
what the connection stores for it:

| The node's setting is | The connection stores |
|---|---|
| an enum, a selector, or an array of enum (a choice) | `"*"`, or a list of the choices' values |
| a number with `minimum` and `maximum` | `{ "min": n, "max": m }` inside the declared range |
| text, or an array of text | a list of values; a value holding `*`, `?`, `[` or `]` is a pattern, such as `logs-*` |

- A new connection starts allowing everything: `"*"` for each choice setting, the whole range for a number, and `["*"]` (every value) for each text setting. An owner narrows it from there; an empty list allows nothing.
- The pipeline file holds only the connection's name and the node's own choice
  (`"model": "claude-haiku-5-5"`).
- The canvas offers only what the connection allows. A model id typed by hand (the Custom choice)
  is accepted when the connection allows every choice (`"*"`) or lists that id among its choices; a
  choice list holds only declared choices, never patterns. A value of a text setting is accepted when
  the connection lists it or a pattern admits it. With exactly one allowed value the
  field is not shown, and the node uses that value.
- The server checks the stored value at start and in validation. The node checks every use, so a
  narrowed setting may be a pipeline parameter: a caller can pass a model with a request, and the
  node refuses one its connection does not allow (`<name> (<whose>) does not allow <value>`).
- A start judges only a stored value. A node that stores no value for a narrowed setting is not
  checked at start against the setting's declared default: the node checks the value it actually
  uses, on each use, and refuses one its connection does not allow. Such a node is refused
  `not_allowed` at start only when its connection allows nothing for the setting. With no
  default, it uses the one value when its connection allows exactly one; when the connection
  allows several, the start passes and validation warns that each call must name one the
  connection allows.
- **May write.** PostgreSQL, MySQL and MariaDB connections have a plain field `mayWrite` ("May
  write", on for a new connection: one that must only read sets it to false). A connection with a read-only login hands the node that login always
  and its main login only when May write is on. A connection with no read-only login hands its
  main login to read with, and the node writes only when May write is on.

### Sharing and overriding

- A person adds, edits and deletes their own connections. A team's takes an admin of that team;
  the workspace's takes a workspace admin.
- A connection provided for a team or the workspace is shared with every member of that level,
  in any pipeline they run, within what it allows. Only the name decides which connection a node
  gets: a connection meant for fewer people is provided to a smaller team.
- Adding one of the same type and name as a team's or the workspace's is an **override**: yours is
  used wherever you run that name. Deleting yours puts you back on the one above. A team admin
  can override a workspace connection for the team the same way.
- A connection may be renamed. A pipeline that names the old name does not find it after the
  rename.

### Consent

Some runs ask the connection's owner before a node is handed the connection:

- an agent or app published by another organization, before its first run (an app is asked for
  once, as a whole);
- any run in which a node that takes a connection is not a platform node (a node outside the
  `rocketride` namespace receives the key itself), even inside your own organization;
- a pipeline sent by an installed app or by the AI assistant.

Nothing is asked for a pipeline you build and run with your own key, one published inside your
organization, or one published by RocketRide, while every node that takes a connection is a
platform node. The open-source server never asks. A run with no person behind it (a schedule, a
webhook, run-now) is not asked either: it needs the same consents, already given by each
connection's owner for the pipeline, and is refused with `admin_consent_needed` until then.

The question lists each connection the run will use and what for. The answers are **allow this
agent**, **trust this publisher** (never covers a node that is not a platform node), or cancel.
You answer for your own connections; only an admin of a team or the workspace answers for that
level's. A member who is not an admin can send the request to the admins, where it waits, or
override with a connection of their own. Consent is asked again when a later version uses another
connection or asks for more, or when the name finds a different connection than the one allowed.
Grants and waiting requests are listed in Settings, where a grant can be revoked; revoking ends
the runs that rest on it, and their next start asks again. A revoke ends the runs on the server
process that takes it and on every process its message reaches; a run on a process the message
does not reach continues until it ends, and the failure is logged. Until consent is given the start is refused with `TASK_AUTH_REQUIRED`, reasons
`consent_needed` or `admin_consent_needed`.

### What an agent uses

When a pipeline is published or an app is deployed, the server reads the pipeline (every pipeline
in an app's bundle) and records, in the version's metadata under `uses`, one entry per node that
takes a connection: `{ node, title, provider, type, label, name, settings, platformNode }`, plus
`pipe` (the file in the bundle) for an app. The author does not declare it and cannot change it.
A version without `uses` was made before the record existed: "not recorded", never "uses nothing".

- The page that shows an app's or pipeline's README ends with "What this agent uses", drawn from
  that record, and tells the reader which of those connections they already have.
- The consent question and its "asks for more" check read the same record.
- Publishing checks each name in the record against the level being published to and answers
  `unavailable`: the uses no active connection provides there or above (a team publication: the
  team and the workspace; workspace or public: the workspace; personal: the publisher's own
  levels). It warns; it does not block.

### Sign-in connections

A Google (`google`, standard name `Google`) or Microsoft 365 (`microsoft`, standard name
`Microsoft 365`) connection in its `user` credential mode is a sign-in connection. Its owner
signs in on the connection screen; the grant is a secret field of the connection, and the
accesses it covers are what the connection allows (the node's `gmailAccess`, `driveAccess`,
`excelAccess`, ...). The grant is never in a pipeline file or a node setting. The server
refreshes it; when the provider refuses it, the connection needs signing in again and runs
naming it are refused `sign_in_needed`. Each signs in in its `user` credential mode (the grant is `user.grant`); a Microsoft 365 connection's other mode,
`app`, is an app registration (`tenantId`, `clientId`, `clientSecret` and the one user it acts
for, `userPrincipalName`): OneDrive, Outlook Mail, Outlook Calendar and Word take either mode,
Excel `user` alone. SharePoint's app registration stays its own type: `sharepoint` (`SharePoint app`).

One kind of key is one type, whichever nodes use it, so a key is entered once. `google` is one
type with three credential modes, which the connection states (`credentialMode`): `user` (a
person's sign-in, above), `serviceAccount` (a service account's JSON key, optionally the Google
Cloud project, `projectId`, which left empty is the key's own, and optionally the Google
Workspace user it acts for through its domain-wide delegation, `actAsUser`, each a field of the
connection) and `apiKey` (a Gemini API key). Each node takes the modes its block lists
(`credentialModes`): Gmail, Google Drive, Docs, Calendar and Sheets take `user` and
`serviceAccount` (one node per service, for runs with or without a person behind them);
Firestore, Google Cloud Storage and Vertex AI Vector Search take `serviceAccount` (their project
is the connection's: its `projectId`, else the key's); the Gemini nodes take `apiKey`. A node
that takes exactly one mode, other than the type's default mode, names its connection, by default, the standard name then that mode's title (`Google API key` for the Gemini
nodes, `Google Service account` for Firestore, Cloud Storage and Vertex AI Vector Search); every
other node names the bare standard name. `aws` (standard name `AWS`: `accessKeyId`,
`secretAccessKey`, optional `sessionToken`, and the `region`) serves Amazon Bedrock. The C++ S3 sources (`aws`, `objstore`) keep their own `s3` type.

### When a run is refused

A start refused for connections throws `TASK_AUTH_REQUIRED`. Its `missing` lists one entry per
node: `{ node, type, label, name?, reason, level?, credentialId?, scopes?, text }`. `text` is a
short sentence; `<whose>` in it is `yours`, `your team's` or `the organization's`.

| `reason` | `text` | Fix |
|---|---|---|
| `no_connection_name` | `has no connection yet: pick one in its settings, or add one` | Add `"connection": "<name>"` to the node's config. |
| `name_not_found` | `no <Label> connection called "<name>" is available to you` | Add a connection of that type and name, or name one the person has. |
| `connection_disabled` | `<name> (<whose>) is disabled` | Its owner enables it, or the person adds their own of that name. |
| `sign_in_needed` | `<name> (<whose>) needs signing in again` | Its owner signs in again on the connection screen. |
| `not_allowed` | `<name> (<whose>) does not allow <what>` | Use a value the connection allows, or its owner allows the value. |
| `connection_mismatch` | `<name> (<whose>) is for the <field> "<wanted>", not "<held>"` | Name a connection for that value, or set the node to the connection's. |
| `no_keyring` | `no keyring on this server` | The server cannot read connections; ask its operator. |
| `unavailable` | `the node has no connection of this type in this run` | The run is another person's; its owner fixes it. |
| `consent_needed` | `<name> (<whose>) has not been allowed for this agent` | Answer the consent question. |
| `admin_consent_needed` | `<name> (<whose>) needs an admin's approval for this agent` | Send the request to the admins, or override with your own connection. |

Validate before you run: `client.validate(...)` answers `credentials[]`, one entry per node that
takes a connection, with `status` `bound` (found, active, allowed), `unbound`, `insufficient`
(`not_allowed`, `connection_mismatch`) or `unchecked` (`no_keyring`), and the same `reason` and
sentence. Validation writes nothing and never reports consent.

### For node authors

A node that needs a secret declares a connection type in its `services.json`, and its settings
hold no secret:

```json
"credentials": {
	"type": "anthropic",
	"label": "Anthropic",
	"description": "The Anthropic API, with an API key.",
	"properties": ["llm_anthropic.apikey"],
	"scopes": [{ "field": "model" }]
}
```

- `properties` are the connection's fields, secret ones included; they are never node settings.
  A secret setting outside the connection is refused.
- `scopes` names the node's own root settings a connection may narrow. Nothing else goes in an
  entry.
- A node whose other mode needs no secret at all (a database with authentication off, a request
  with no auth) keeps a selector with that mode and a connection mode, and adds a `when` naming
  the connection mode. A root setting, group, or selector choice with properties named
  `connection` is refused when the service loads.
- In code, ask for the connection in `beginGlobal` and check each use of a narrowed setting:

```python
creds = self.server.credentials('anthropic')
client = Anthropic(api_key=creds.fields['apikey'])
creds.require('model', model)  # raises CredentialRefused, code 'not_allowed'
```

`creds.allows(setting, value)` answers without raising; `creds.only(setting)` is the one value
the connection allows, or `None`; `creds.name` and `creds.level` say which connection it is.
The model nodes check in their shared base class. The full format is in
`docs/development/nodes/services-schema.md`.

**`deprecated`.** In a node's `services.json`, a field, a group, a selector branch, or a list
choice may carry `"deprecated": true` (a list choice as a third member: `["echo", "Echo",
{ "deprecated": true }]`). It keeps working where it is already used and is not offered: a
form hides a deprecated field unless a value is stored for it, a dropdown leaves out a deprecated
choice, it is never a default and never required, and validation gives a warning (`<Title> is
deprecated`), never an error.

---

## Source Nodes

Source nodes (classType `source`) are pipeline entry points: no `input` array, they produce
data. The complete set in the current catalog:

| Provider | Produces | Purpose / client method |
| --- | --- | --- |
| `rocketride.chat` | `questions` | ALL conversational interfaces — `client.chat()` |
| `rocketride.webhook` | `tags`, `text`, `json`, `audio`, `video`, `image`, `questions` | HTTP intake of uploads/data — `client.send()`, `client.send_files()` |
| `rocketride.dropper` | `tags` | Web drag-and-drop uploads — `client.send_files()` |
| `rocketride.filestore_source` | `tags` | Reads from a RocketRide file store |
| `rocketride.filesys` | `tags` | Reads from the local file system |
| `rocketride.telegram` | `text`, `image`, `audio`, `video`, `tags` | Telegram Bot messages, routed per message type |
| `rocketride.scraper_beautifulsoup_source` | `answers`, `text` | Run-once web scraping of configured JSON APIs, RSS/Atom feeds and HTML pages (no input; schedulable). `answers` carries one JSON row list per source — wire it to a SQL node's `answers` lane to load a table |
| `rocketride.tools` | — (nothing) | Transfers no data; exists to **host tool nodes** via invoke |

(`remote` is NOT a source — it is an infrastructure transport for distributed pipelines.)

Match the source to the client method: `chat` sources take `client.chat()` Question objects;
`webhook`/`dropper` take `client.send()` / `client.send_files()`. Sending the wrong data type
to the wrong source is a common integration failure — see the SDK docs.

### The non-empty source config rule

Source node `config` must include all three fields, with `type` set to the provider name:

```json
"config": { "hideForm": true, "mode": "Source", "type": "rocketride.chat" }
```

Why it matters mechanically: when a pipeline has **no top-level `source` field**, the server
finds the entry point by scanning for exactly one component with `"mode": "Source"` (exact
case). The visual editor also keys off these fields to render the node correctly. A source
whose schema declares no `mode` (`telegram`, `filestore_source`) refuses `hideForm` and
`mode` as unknown keys: name it in the top-level `source` field instead.

> **Pitfall 7 — empty source config.** `{ "id": "chat_1", "provider": "rocketride.chat", "config": {} }`
> can fail source resolution and renders incorrectly on the canvas. Always write the full
> three-field source config.

### The `source` field and multiple starts

- Single source: `source` may be omitted (implied from the unique `"mode": "Source"`
  component; the editor manages the field automatically).
- A pipeline MAY contain more than one start (e.g. a `webhook` ingestion flow and a `chat`
  query flow in one file). Then specify the entry point — top-level `"source": "<id>"`, or the
  `source` argument to `client.use()` (which overrides the file) — or the server rejects with
  `Pipeline has multiple source components, please specify one explicitly`. A present `source`
  must exactly match a component `id`.
- Alternative to a multi-start file: two `.pipe` files sharing the same vector-store
  collection name.

---

## Response Nodes and Result Keys

Response components (classType `infrastructure`) return data to the calling client. They are
lane-specific — `response_answers`, `response_text`, `response_documents`,
`response_questions`, `response_table`, `response_json`, `response_image`, `response_audio`,
`response_video` — use the one matching your output lane.

```json
{ "id": "response_answers_1", "provider": "rocketride.response_answers", "config": { "laneName": "answers" }, "input": [{ "lane": "answers", "from": "llm_openai_1" }] }
```

- `laneName` sets the **key in the JSON response**. Default config `{}` yields the standard
  keys (`answers`, `text`, ...). If you customize it, client code must read that key — every
  response carries a `result_types` map (response key → lane type) for robust key discovery.
  When in doubt, don't customize; do customize to label multiple results of the same lane
  (e.g. two LLMs for comparison).
- **Ingestion pipelines need no response node** — the store is the terminal node.
- **Multi-agent fan-out uses ONE response node** with multiple inputs (Pattern 8).

---

## Control Connections & Invoke

Some pipeline components need control-plane connections — an LLM to think with, tools to
call, memory to use. The catalog's `invoke` field declares each component's requirements,
keyed by classType with `min`/`max` constraints, e.g.
`"invoke": { "llm": { "min": 1 }, "tool": { "min": 0 }, "memory": { "min": 1, "max": 1 } }`.

**CRITICAL: the `control` array goes on the CONTROLLED node, NOT on the invoker.** The
LLM/tool/memory node declares which component invokes it — `from` points at the invoker,
`classType` names the invoke channel. The invoking component itself has NO `control` array.

```json
// The AGENT has no control array — only input lanes:
{ "id": "agent_rocketride_1", "provider": "rocketride.agent_rocketride",
  "config": { "instructions": [], "max_waves": 10 },
  "input": [{ "lane": "questions", "from": "chat_1" }] },
// The LLM declares it is controlled BY the agent:
{ "id": "llm_openai_1", "provider": "rocketride.llm_openai",
  "config": { "connection": "OpenAI", "model": "gpt-6.2-sol" },
  "control": [{ "classType": "llm", "from": "agent_rocketride_1" }] },
// So do the tool and the memory (classType "tool" / "memory"):
{ "id": "tool_http_request_1", "provider": "rocketride.tool_http_request",
  "config": { "type": "rocketride.tool_http_request" },
  "control": [{ "classType": "tool", "from": "agent_rocketride_1" }] }
```

- One controlled node can serve **multiple invokers**: one `control` entry per invoker.
- Tool components (classType `tool`) have empty `lanes` (`{}`): never wired via data lanes,
  only via `control`.
- Invoke is not agent-only: `summarization`, `extract_data`, `extract_facts`, `dictionary`,
  `preprocessor_llm`, `tool_chartjs`, `aparavi_aql` and the graph stores all REQUIRE an
  `llm` control connection.
- The SQL nodes (`db_postgres`, `db_supabase`, `db_mysql`, `db_clickhouse`, `db_hotdata`,
  `rocketride_sql`) use an `llm` connection only to turn natural-language questions into
  SQL. Raw SQL through their `execute` tool (`client.database.query`) needs no LLM, so a
  pipeline that only stores or reads data with SQL should wire no LLM and no agent. Storing
  through an agent ties every save to that agent's LLM provider and key: a missing key stops
  the save.

### Invoke requirements by agent type

| Agent | `llm` | `memory` | `tool` | Sub-agent channel |
| --- | --- | --- | --- | --- |
| `agent_rocketride` | required (exactly 1) | **required (exactly 1)** | optional | — |
| `agent_crewai`, `agent_langchain`, `agent_llamaindex` | required (min 1) | not supported | optional | — |
| `agent_deepagent` | required (min 1) | not supported | optional | `deepagent` (optional) |
| `agent_crewai_manager` | required (min 1) | not supported | optional (min 0) | `crewai` (min 1 required) |
| `agent_deepagent_subagent`, `agent_crewai_subagent` | required (min 1) | not supported | optional | — (they ARE sub-agents) |

Only `agent_rocketride` takes a `memory` connection (exactly one `memory_internal`). Do not
wire memory to the other agents — they have no memory port. `max_waves` applies to
`agent_rocketride` only; the others use `instructions` plus their own fields (see Patterns).

### Agents as tools (hierarchical delegation)

An agent can invoke another agent as a tool: the sub-agent declares
`"control": [{ "classType": "tool", "from": "<parent agent id>" }]` and has **no** `input`
lanes. The sub-agent's own LLM/memory/tools declare `control` pointing at the sub-agent, not
the parent. Agent nodes whose classType includes `tool` (`agent_rocketride`, `agent_crewai`,
`agent_crewai_manager`, `agent_langchain`, `agent_llamaindex`, `agent_deepagent`) expose
themselves to a parent as a `<nodeId>.run_agent` tool.

---

## Sub-Pipelines & Lifecycle Ownership

### Lifecycle guarantee (open / flush / close)

Each pipeline component runs its lifecycle exactly once per object, in dependency order:

- A component is **opened before any upstream component may emit to it** (including data
  emitted during an upstream's own open).
- A component is **flushed (`flush`; the engine's `closing` lane) only after ALL of its upstream inputs have flushed**,
  and closed after they close.

This matters for a **merging (join)** component that buffers its inputs and emits on flush
(for example an embedder or chunker that accumulates and writes on `flush`): it is
guaranteed to receive every upstream branch's flush-time output before it flushes itself, so
no branch is dropped regardless of the order components were added on the canvas.

The same guarantee applies **inside a control node's sub-pipeline**, to any depth. A control
node (for example `tool_pipe`) that drives an inline sub-pipeline flushes and closes that
sub-pipeline in dependency order on each invocation — a join in the sub-pipeline receives
every branch's flush-time output before it flushes, exactly as at the top level. The flush
completes before the tool reads its result, so a diamond sub-pipeline returns the merged
output of all branches, not just the first. Nesting works the same way: a sub-pipeline may
itself contain an agent that invokes another `tool_pipe`, and each level flushes its own
sub-pipeline in order.

### Ownership: three wirings rejected at open

For this guarantee to hold, each sub-pipeline node has exactly one lifecycle owner. Three
wirings break that and are **rejected when the pipeline opens** (`client.use()` fails
immediately — validation time, before any data flows):

1. **A node that drives a sub-pipeline must not also be data-fed.** Do not wire a data input
   into an invoke node (e.g. `tool_pipe`) that also has output lanes connected to a
   sub-pipeline — its owning region and its per-invocation run would both drive that
   sub-pipeline. (An invoke node with *no* sub-pipeline may be data-fed; there is nothing to
   double-drive.)
2. **A sub-pipeline node must not be shared between two control nodes.** A node reachable
   from two different invoke nodes has ambiguous ownership and is rejected. Give each invoke
   node its own sub-pipeline.
3. **A sub-pipeline must not merge into the main pipeline (or a second start).** Every node a
   control node's sub-pipeline reaches must belong to that sub-pipeline only. If a
   sub-pipeline node is also reachable from the source — because the main flow (or another
   start) feeds into it, or the sub-pipeline flows back into a main-flow node — the main flow
   owns it and flushes it at end-of-object, not during the invocation, so the tool would read
   an incomplete result. Keep the sub-pipeline self-contained; end each branch in its own
   response node.

The engine names nodes in these errors by service title plus your component id, so the
message points straight at the wiring to fix:

| Broken wiring | Engine error contains (verbatim) |
| --- | --- |
| Sub-pipeline shared with the main flow or a second start | `Control node "Pipeline Tool" (pipe_tool_1) reaches node "Prompt" (sub_a) that the main flow owns; a control node's sub-pipeline must not be shared with the main pipeline or another start` |
| One sub-pipeline node reached by two control nodes | `is reachable from two control roots ( ... and ... ) - a node has exactly one lifecycle owner` |
| An invoke node that drives a sub-pipeline and is itself data-fed | `drives a sub-pipeline and is also data-fed` (for `tool_pipe` specifically, `validate()` reports it first as `which tool_pipe does not take; it takes no lanes`, since `tool_pipe` accepts no data input at all) |

**Valid:** invoking the *same* tool from two agents — one sub-pipeline, one owner. Only
*sharing nodes between* sub-pipelines (or with the main flow) is rejected.

> **Pitfall 8 — feeding a sub-pipeline from the main flow.** A `prompt` node with
> `{ "lane": "text", "from": "pipe_tool_1" }` must not ALSO take
> `{ "lane": "questions", "from": "chat_1" }`. Remove the second input; the tool alone feeds
> its sub-pipeline, and each branch ends in its own response node.

### `tool_pipe` specifics

`tool_pipe` turns an inline sub-pipeline into an agent tool:

```json
{ "id": "pipe_tool_1", "provider": "rocketride.tool_pipe",
  "config": {
      "tool_description": "Runs the input through the sub-pipeline and returns the merged answer.",
      "return_type": "answers" },
  "control": [{ "classType": "tool", "from": "agent_1" }] }
```

`tool_description` is what the agent reads to decide when to call the tool; `return_type`
selects which response lane value returns to it — `text` (default), `answers`, `documents`,
or `table`. Sub-pipeline heads take `input` **from** `pipe_tool_1` on `text`, `questions`,
`documents`, `table`, or `answers`. `tool_pipe` is invoke-only: it never takes a data input.

---

## Patterns

`→` is a data lane; `[controlled by X: ...]` lists nodes whose `control` points at X.

### Pattern 1: Chat/Q&A with RAG

```text
chat → embedding_transformer → qdrant → llm_openai → response_answers
```

Any conversational interface — `client.chat()`; use `chat` for ALL Q&A pipelines, not just
web UIs. Optionally insert a `prompt` node between store and LLM to merge retrieved
`documents` with the `questions` and add instructions (see Starter 2).

### Pattern 2: Simple chat (no RAG)

```text
chat → llm_openai → response_answers
```

### Pattern 3: Document processing / ingestion

```text
webhook → parse → preprocessor_langchain → embedding_transformer → qdrant
```

`client.send()` / `client.send_files()`. No response node — the store is terminal.

### Pattern 4: Simple document extraction

```text
webhook → parse → response_text
```

### Pattern 5: OCR pipeline

```text
webhook → parse → ocr → preprocessor_langchain → embedding_transformer → qdrant
```

(`parse` emits `image` to `ocr`; `ocr` emits `text` onward.)

### Pattern 6: Direct LLM analysis of uploads

```text
webhook → parse → question → llm_openai → response_answers
```

(`question` converts `text` to `questions`; LLMs consume `questions`, not raw text.)

### Pattern 7: Multi-modal processing

```text
                 → ocr (image) →
webhook → parse →                             → join node (multiple text inputs) → ...
                 → audio_transcribe (audio) →
```

A downstream node merges branches by listing multiple `input` entries; the lifecycle
guarantee ensures every branch flushes into the join before the join flushes.

### Pattern 8: Multi-agent fan-out (parallel agents)

```text
        → agent_a →
chat →  → agent_b →  → response_answers   (ONE node, one `input` entry per agent)
        → agent_c →
```

> **Pitfall 9 — one response node per agent.** Do NOT create a response node per agent. Use a
> single `response_answers` with one `input` entry per agent; all answers return together
> under one key as a list. To label results separately instead, give each agent its own
> response node with a distinct `laneName` — the comparison variant, a deliberate choice.

### Pattern 9: Advanced RAG with summaries

```text
                → [preprocessor_langchain → embedding_transformer → qdrant (content)]
webhook → parse →
                → [summarization → embedding_transformer → qdrant (summaries)]
    [controlled by summarization: llm]
```

Two-tier retrieval indexing. `summarization` requires an `llm` control connection.

### Pattern 10: Deep Agent with sub-agents

```text
chat → agent_deepagent → response_answers
	[controlled by agent: llm (required), tools (optional), subagents (optional, channel "deepagent")]
	[controlled by each subagent: its own llm (required), its own tools (optional)]
```

```json
{ "id": "agent_deepagent_1", "provider": "rocketride.agent_deepagent",
  "config": { "instructions": ["Plan, delegate to sub-agents when useful, synthesize."], "agent_description": "Orchestrator" },
  "input": [{ "lane": "questions", "from": "chat_1" }] },
{ "id": "agent_deepagent_subagent_1", "provider": "rocketride.agent_deepagent_subagent",
  "config": { "description": "Researches topics on the web and reports findings.", "instructions": [] },
  "control": [{ "classType": "deepagent", "from": "agent_deepagent_1" }] }
```

Both the orchestrator and each subagent get their own LLM via
`"control": [{ "classType": "llm", "from": "<that node's id>" }]`. The subagent has **no
lanes** and cannot be invoked directly or called as a tool; its `description` is the ONLY
signal the orchestrator uses to pick it — keep it specific and action-oriented. With no
subagents, `agent_deepagent` is a standard single agent.

### Pattern 11: CrewAI Manager with a crew

```text
chat → agent_crewai_manager → response_answers
	[controlled by manager: llm (required), agent_crewai_subagent nodes (min 1, channel "crewai")]
	[controlled by each subagent: its own llm (required), its own tools (optional)]
```

```json
{ "id": "agent_crewai_manager_1", "provider": "rocketride.agent_crewai_manager",
  "config": { "instructions": ["Delegate to the right specialist and synthesize one answer."] },
  "input": [{ "lane": "questions", "from": "chat_1" }] },
{ "id": "agent_crewai_subagent_1", "provider": "rocketride.agent_crewai_subagent",
  "config": { "role": "Financial Analyst", "instructions": [] },
  "control": [{ "classType": "crewai", "from": "agent_crewai_manager_1" }] }
```

The manager has **no `tool` channel** — tools go on the subagents. Subagents are delegated
to by their `role` name, have no lanes, and cannot be invoked directly. A regular
`agent_crewai` cannot serve as a subagent, and managers cannot nest under managers on the
`crewai` channel — compose managers through the `run_agent` tool instead. One subagent MAY
serve multiple managers.

### Pattern 12: LlamaIndex agent

```text
chat → agent_llamaindex → response_answers
	[controlled by agent: llm (required), tools (optional)]
```

Config fields: `agent_description`, `instructions` (no `max_waves`, no memory).
Wiring is identical to `agent_crewai`/`agent_langchain` — LLM and tools declare `control`
pointing at `agent_llamaindex_1`.

### Pattern 13: MCP tools via `mcp_client`

```json
{ "id": "mcp_client_1", "provider": "rocketride.mcp_client",
  "config": { "connection": "MCP server", "serverName": "mcp" },
  "control": [{ "classType": "tool", "from": "agent_rocketride_1" }] }
```

Connects to an external MCP server and exposes its tools to the controlling agent. A plain
`tool` node: control wiring only, no lanes. The node always names an MCP server connection
(type `mcp`, standard name `MCP server`) in `connection`, and the connection holds everything
about the server: its transport is the connection's credential mode, `streamableHttp` (the
default: the endpoint URL, a bearer token, headers, a CA certificate), `sse` (legacy: the SSE
URL and the same three) or `stdio` (the command line, default the bundled RocketRide MCP
server, and the environment variables the process reads). A server that asks for no secret
takes a connection with an empty token. The node's own config holds only `serverName`,
`allowedTools` and `sessionKeepMinutes`; `transport`, `endpoint`, `sse_endpoint`, `headers`,
`commandLine`, `env` and `authMode` are not node settings.

`allowedTools` exposes only the listed tools; the agent never sees the others and a call to
one is refused before it reaches the server. Leave it empty to expose every tool.
`allowedTools` is a parameter of the call: a pipeline can expose it in its `parameters` map so
each caller narrows the tools differently; an agent cannot set it. Stdio servers do not run on
RocketRide Cloud: there, use a connection whose transport is `streamableHttp` or `sse`.

```json
{ "id": "mcp_client_1", "provider": "rocketride.mcp_client",
  "config": { "connection": "Filesystem MCP", "serverName": "files",
    "allowedTools": [{ "toolName": "list_directory" }, { "toolName": "read_file" }] },
  "control": [{ "classType": "tool", "from": "agent_rocketride_1" }] }
```

(Here the `Filesystem MCP` connection's transport is `stdio`, its command line
`npx -y @modelcontextprotocol/server-filesystem /data`.)

### Pattern 14: Graph store Q&A (`graph_neo4j`, `graph_falkordb`, `rocketride_graph`)

```text
chat → graph_falkordb → response_answers
                      → response_table
	[controlled by graph store: llm (required — writes the Cypher)]
```

All three share the shape: `questions` in; `table`, `text`, `answers` out; an `llm` control
connection is REQUIRED (it crafts Cypher from the question). The database server's address
and login are the node's connection's (`"connection": "FalkorDB"`, `"connection": "Neo4j"`):
`graph_falkordb` takes `graph` and a `db_description`
(describe the schema so the LLM writes good Cypher); `graph_neo4j` takes a `database` with
no default, one the connection allows (left empty, the one database the connection allows);
`rocketride_graph` takes no connection, only a `scope`
naming whose managed database it queries (ROCKETRIDE_COMPONENT_REFERENCE.md, "RocketRide Cloud
Database Nodes"). It needs PostgreSQL with Apache AGE: RocketRide Cloud, or a self-hosted
server with `RR_DB_BROKER_URL` and `RR_DB_BROKER_TOKEN` set; without them every call is
refused. Their classType also includes `tool`, so
an agent can control a graph store as a tool instead.

**Writing to a graph store** goes through its `execute` tool (node config
`allow_execute: true`) or `client.database.query` — raw Cypher, no LLM. A write whose result
passes `max_execute_rows` (25,000 rows by default) fails with nothing saved on `rocketride_graph` and `graph_neo4j`
(except Neo4j's batched `CALL { ... } IN TRANSACTIONS`, whose earlier batches stay saved);
`graph_falkordb` cannot roll back, so it saves the write and returns the first rows with
`truncated: true`; it does the same when the reply reaches the server's `RESULTSET_SIZE`
(10,000 in the official image), because the server cuts replies there. On `rocketride_graph`
the rules follow the Apache AGE version the database reports (`pg_extension.extversion`):
1.5.0 and 1.6.0 have their own rules, and any other version gets the strict 1.5.0 rules. A
database whose AGE library is already 1.6.0 reports 1.5.0 until `ALTER EXTENSION age UPDATE`
runs, so it keeps the 1.5.0 rules until then.

- Bind values as named `params` (`{ "rows": [...] }` for `$rows`) — never paste them into the
  Cypher text: no escaping, and bound values do not count toward the 10,000-character query
  limit. `graph_neo4j` and `graph_falkordb` accept `params` too.
- On AGE 1.5.0 a bulk upsert is TWO calls. AGE 1.5.0 applies SET / REMOVE / DELETE only to the
  first node or edge a MERGE creates in a statement, so `UNWIND ... MERGE ... SET` in one call is
  rejected:

  ```text
  call 1:  UNWIND $rows AS row MERGE (:Item {id: row.id})
  call 2:  UNWIND $rows AS row MATCH (n:Item {id: row.id}) SET n.name = row.name
  ```

  On AGE 1.6.0 the one-call form `UNWIND $rows AS row MERGE (n:Item {id: row.id}) SET n.name =
  row.name` works. It is still rejected when a MATCH / UNWIND / CALL after the MERGE would write
  the same node once per row, or when the written node's key does not change with every MATCH /
  UNWIND before the MERGE (a fixed key such as `{name: 'acme'}`, or a value from an earlier
  UNWIND in a cross product). The two-call form works on both versions.
- Keep keys unique within `$rows`: when two rows reach the same node or edge, AGE keeps only one of
  their writes (both versions), and on AGE 1.5.0 `UNWIND ... MERGE` also creates one node per row
  for a repeated key.

### Pattern 15: Memory options

Three distinct mechanisms — choose deliberately:

| Provider | Kind | Wiring |
| --- | --- | --- |
| `rocketride.memory_internal` | Run-scoped agent scratchpad | `control: [{ "classType": "memory", "from": "<agent_rocketride id>" }]`; config `{}`. Required (exactly 1) by `agent_rocketride` only |
| `rocketride.memory_persistent` | Experimental; does not carry chat history yet | **Data lanes, not control**: pass-through on `questions → questions` and `answers → answers`. It keys sessions by a `session_id` in question metadata, but `Question` has no metadata field, so it stores nothing today. `backend`: `memory` (in-process, default), `redis`. Do not use it for conversation memory |
| `rocketride.tool_mem0` | Long-term shared memory as agent tools | `control: [{ "classType": "tool", "from": "<agent id>" }]`; config `{ "connection": "Mem0", "type": "rocketride.tool_mem0" }` plus `user_id`; the key is the Mem0 connection's (type `mem0`). Exposes `<nodeId>.remember` / `<nodeId>.recall`. Complements — does not replace — the agent's required `memory` node |

Conversation memory: `memory_internal` lasts for one question and the engine keeps nothing
between messages. To continue a conversation, send the earlier messages with each question
(`Question.addHistory(...)`); the chat page sends the current question and up to five
earlier messages. Across separate chats there is no built-in store yet: keep the history in
the application. Do not wire one `memory_persistent` node on both sides of an LLM or agent:
the engine refuses the pipeline with "Cycle detected in the pipeline connections".

> **Pitfall 10 — treating every "memory" as the same port.** `memory_internal` is
> control-wired and only `agent_rocketride` accepts it; `memory_persistent` is lane-wired (it
> has NO invoke capability); `tool_mem0` is an ordinary tool. Wiring `memory_persistent` via
> `control`, or `memory_internal` to a CrewAI/LangChain/LlamaIndex/Deep agent, does not work.

### Pattern 16: Alternative document parsers

```text
webhook → llamaparse | landing_ai_parse | reducto → (text/table) → ...
```

Three cloud parsers are drop-in alternatives to the built-in `parse` for the `tags →
text/table` step. None of them holds a key: each one's key (and region) is its connection's,
and the node's config names the connection (`"connection": "LlamaParse"`, `"Landing.ai"`,
`"Reducto"`). An `api_key` setting is refused at validate, start and publish, naming it:

| Provider | Strengths | Key config |
| --- | --- | --- |
| `rocketride.llamaparse` | Complex layouts via LVM/agentic modes, markdown output | `parse_mode` (default `parse_page_with_lvm`), `lvm_model`; the key is a `llamaparse` connection (region North America or EU, or a Custom endpoint for a self-hosted LlamaCloud) |
| `rocketride.landing_ai_parse` | Landing.ai ADE (DPT-2): clean Markdown + tables | `model` (default `dpt-2-latest`); the key is a `landing_ai` connection (region US (production) or EU (eu-west-1)) |
| `rocketride.reducto` | Handwriting (agentic OCR), multilingual, figure summaries | `Contains_Handwritten_Text`, `Contains_Non_English_Text`, `Summarize_Text`; the key is a connection |

`landing_ai_extract` extends the pair into schema-driven extraction: it consumes the parser's
`text` and emits `answers`/`documents` shaped by a JSON Schema you supply (`schema_file` — in a
`.pipe` file a `data:application/json;base64,...` URI; `strict: true` fails instead of
returning partial results). It reaches Landing.ai on a `landing_ai` connection, named in its
config as for the parser, and holds no key:

```json
{ "id": "landing_ai_extract_1", "provider": "rocketride.landing_ai_extract",
  "config": { "connection": "Landing.ai", "schema_file": "data:application/json;base64,...", "strict": false },
  "input": [{ "lane": "text", "from": "landing_ai_parse_1" }] }
```

Prefer the built-in `parse` when documents must stay on your infrastructure; a cloud parser
when layout fidelity on hard PDFs matters more.

> **Pitfall 12 — alternative parsers emit only `text` and `table`.** Unlike `parse`, they have
> no media output lanes — the OCR branch of Pattern 5 and the fan-out of Pattern 7 do not
> apply. Keep `parse` when you need to route embedded images or media.

### Pattern 17: Text-to-speech — generate and return spoken audio

```text
chat → llm_openai → tts_openai → response_audio
```

All three TTS nodes accept `text`, `documents`, `questions`, or `answers` and emit `audio`:

| Provider | Output | Key config |
| --- | --- | --- |
| `rocketride.audio_tts` (Kokoro-82M, on-server, no key) | WAV | `kokoro_voice` (default `af_heart`) |
| `rocketride.tts_openai` | MP3 | `model` `gpt-4o-mini-tts` (default; `tts-1` and `tts-1-hd` are deprecated, and OpenAI shuts all three down on January 6, 2027); `voice` (default `alloy`); the key is the node's OpenAI connection |
| `rocketride.tts_elevenlabs` | MP3 | `model` `eleven_multilingual_v2` (default), `eleven_flash_v2_5`, `eleven_v3` (`eleven_turbo_v2_5` is deprecated); `voice` (a voice_id); the key is the node's ElevenLabs connection |

The two cloud nodes take no `apikey`: each one's key is its connection, which the config names.
Config is flat — `{ "connection": "ElevenLabs", "model": "eleven_multilingual_v2" }` — with input `{ "lane": "answers", "from": "llm_openai_1" }`; `response_audio` then takes
`{ "lane": "audio", "from": "tts_1" }` with config `{ "laneName": "audio" }`.

**Returning the artifact:** `response_audio` returns the audio inline — under the response
key each entry is `{ "mime_type": ..., "audio": "<base64>" }`. For long audio, or when the
caller wants a link instead of a payload, persist and return a reference instead:
`... → tts_1 → filestore (emitUrl on) → response_json` — the response then carries
`{ "path": ..., "url": ... }` per file: `url` is a signed download link (TTL `urlExpiresIn`,
max 3600s), `path` (`.node-storage/output/...`) stays fetchable later via the SDK's `fs_*` methods (Pattern 18).

### Pattern 18: Drop-zone uploads and fetching files after the run

```text
dropper → parse → ...processing... → filestore → response_json
```

`dropper` is a drag-and-drop upload source: its front end is the Playground, `rocketride.playground`
(the **Open in Playground** button on the node in the Builder; a signed-in deep link
`?appid=rocketride.playground&pipe=<address>` once published — no credential rides a URL); it also
accepts `client.send()` / `client.send_files()`. Uploads flow through the pipeline as raw objects on
`tags` — **the dropper does not save them anywhere**. Anything you want to keep must be
written explicitly, and the sink for that is `filestore`, config
`{ "targetDir": "output/", "emitUrl": true }`:

- `filestore` accepts `documents`/`text`/`table`/`image`/`audio`/`video` — not `tags`, so it
  persists processed lane data, not the raw upload (media lanes do carry the original bytes;
  parsed text stores as `.txt`/`.md`).
- Files land in the `.node-storage` folder of the caller's file store under `targetDir`
  (default `output/`), named from the source file's stem; `onConflict` = `unique` (default,
  `_1`/`_2` suffixes) / `overwrite` / `skip`. One `{ "path": ..., "url"? }` reference per file
  goes out on `json`; `path` is the file's path in the caller's files
  (`.node-storage/output/report.md`), which `fs_read` takes as-is.
- **Fetching afterwards:** the same store is the one the client SDK reaches — `fs_list_dir()`,
  `fs_read()` / `fs_read_string()`, `fs_get_url()` (signed browser URL) — or re-ingest with
  `filestore_source` (config `path` relative to `.node-storage`, so `output/report.md`;
  optional `recursive`). Runs of a pipeline you sent anchor
  to your user file tree, deployed runs to the task's team subtree; relative paths behave identically.

### Pattern 19: Video understanding (`twelvelabs`)

```text
webhook → twelvelabs → response_text
```

`twelvelabs` sends each incoming `video` stream to the TwelveLabs Pegasus model and emits the
generated analysis as `text`. Config is `instructions` — an array used as the analysis
prompt, default `Describe this video.` — and no `apikey`: the key is a TwelveLabs connection,
which the config names:
`"config": { "connection": "TwelveLabs", "instructions": ["List the key scenes and summarize the narrative."] }`.

Know what it is: **per-video analysis, not a search index.** Each video is uploaded to a
temporary index that is deleted after the answer returns — nothing accumulates or stays
searchable; indexing restarts per video (polled up to 15 minutes before timing out) and the
video is buffered fully in memory first. Accepted containers: MP4, MOV, AVI, WebM, MKV, MPG.
To make video findable instead, index frame descriptions:
`frame_grabber → image_vision_* → preprocessor → embedding → store` (Patterns 24 and 1).

### Pattern 20: Guardrails on LLM input and output

```text
chat → guardrails (input) → llm_openai → guardrails (output) → response_answers
```

`guardrails` is a pass-through filter on `questions`, `answers`, and `documents` —
deterministic regex/heuristic checks, no model calls, no added latency. Input side:
prompt-injection detection, blocked/allowed topic keywords (`blocked_topics` /
`allowed_topics`), length/token caps. Output side: PII detection, content safety, format
validation (`expected_format`: `json`, `markdown`, lists), and a hallucination check grounding
answers against whatever `documents` you also wire in (e.g. from the RAG store):

```json
{ "id": "guard_out_1", "provider": "rocketride.guardrails",
  "config": { "profile": "strict", "strict": { "policy_mode": "block" } },
  "input": [
    { "lane": "answers", "from": "llm_openai_1" },
    { "lane": "documents", "from": "qdrant_1" } ] }
```

Profiles: `basic` (injection + PII, `warn`), `strict` (all checks, `block`), `custom`
(individual `enable_*` flags). `policy_mode` sets the reaction: `block` drops the offending
item entirely (the run goes on; nothing downstream receives it), `warn` logs a warning and
forwards, `log` forwards with no warning.

> **Pitfall 13 — one guardrails node for both directions.** Feeding the LLM's `answers` back
> into the node that fed it `questions` creates a cycle (Pitfall 4) — use two nodes, one per
> side. And the default profile only **warns**: nothing is blocked until you select `strict`
> or set `policy_mode: "block"`.

### Pattern 21: Web research synthesized by an LLM

```text
chat → agent_rocketride → response_answers
    [controlled by agent: llm, memory_internal, tool_tavily (search), tool_firecrawl (read pages)]
```

Research needs two capabilities: finding sources and reading them; the agent's LLM does the
synthesis. Search tools (pick one): `tool_tavily` (`maxResults`, `searchDepth`
`basic`/`advanced`, `topic` `general`/`news`/`finance`) or `tool_exa_search` (`numResults`,
`searchType` `auto`/`neural`/`keyword`, `useAutoprompt`, `includeText`); neither takes an
`apikey`: each one's key is a Tavily or Exa connection, which the config names. Page
reader: `tool_firecrawl` (exposes `<nodeId>.scrape_url` and `<nodeId>.map_url`; its key is a
Firecrawl connection, named the same way), or the
key-free `scraper_beautifulsoup` (`fetch_page`, `extract`, `fetch_feed`, `fetch_json`; no JavaScript rendering).
Tool configs are flat — `{ "connection": "Tavily", "type": "rocketride.tool_tavily", "maxResults": 5 }` —
and each tool declares `"control": [{ "classType": "tool", "from": "agent_rocketride_1" }]`
exactly as in Pattern 13.

No-agent variant: `search_exa` is a **data-lane** search node — `chat → search_exa →
response_answers` returns the raw Exa result JSON (`questions` in, `answers`/`text` out;
settings `type`, `numResults`, `includeHighlights` (no `profile` selector); its key is an Exa
connection, `"connection": "Exa"`). One search per question, no LLM, no
synthesis — deterministic lookups; use the agent form for research.

### Pattern 22: GraphRAG shared memory with Cognee (`tool_cognee`)

```text
chat → agent_rocketride → response_answers
    [controlled by agent: llm, memory_internal, tool_cognee]
```

`tool_cognee` connects to a running Cognee server (self-hosted, default
`http://localhost:8000`, or Cognee Cloud). The node sends its requests from its engine,
so `localhost` is the engine's host: today every engine is a subprocess of the server, so that
is the RocketRide server's machine. The node gives the agent graph-backed semantic memory as
tools: `<nodeId>.remember` (store text — turned into a knowledge graph + embeddings),
`<nodeId>.recall` (natural-language query, default strategy
`GRAPH_COMPLETION_DECOMPOSITION`), and `<nodeId>.memory_status` (poll processing state). The
server's URL and its optional key are the node's Cognee connection's, which the config names,
never its config. Config is flat (other fields: `search_type`, `top_k`,
`request_timeout`, `allow_dataset_override`):

```json
{ "id": "tool_cognee_1", "provider": "rocketride.tool_cognee",
  "config": { "connection": "Cognee", "type": "rocketride.tool_cognee", "dataset": "shared-research" },
  "control": [{ "classType": "tool", "from": "agent_rocketride_1" }] }
```

- ONE Cognee node can serve several agents (one `control` entry per agent) — that is how they
  share memory; keep `allow_dataset_override` off so every call stays in the operator's dataset.
- `remember` can run in the background; have the agent poll `memory_status` until `completed`
  before relying on `recall`. There is no destructive clear tool.
- It complements — not replaces — `agent_rocketride`'s required `memory_internal`; and unlike
  Pattern 14's graph stores (which query an EXISTING graph), Cognee builds the graph from text.

### Pattern 23: Agent running Python safely (`tool_python`)

```json
{ "id": "tool_python_1", "provider": "rocketride.tool_python", "config": { "type": "rocketride.tool_python" },
  "control": [{ "classType": "tool", "from": "agent_rocketride_1" }] }
```

Exposes one tool, `execute` (the agent calls it as `<nodeId>.execute`, here `tool_python_1.execute`): the agent submits a script and gets back
`{ stdout, stderr, exit_code, timed_out, result }` (assign a variable named `result` to return
a structured value). The sandbox is RestrictedPython: safe builtins, guarded attribute access,
and an import allowlist of pure-computation stdlib modules (`math`, `json`, `re`, `datetime`,
`collections`, ...) — **no network, filesystem, or subprocess access by default**. Optional
config: `timeout` (seconds, default 20, max 1200) and `allowedModules` (extra imports;
missing ones are pip-installed on first use). Output truncates at 50 KB per stream. Grant
file access separately (and deliberately) via `tool_filesystem` if results must persist.

### Pattern 24: Vision Q&A on images (`image_vision_*`)

```text
webhook → image_vision_openai → response_text
```

`image_vision_openai` / `image_vision_gemini` / `image_vision_mistral` / `image_vision_ollama`
are **data-lane** nodes, not chat LLMs: they consume the `image` lane (emitting the model's
answer as `text`) or image `documents` (each `Image` document becomes a `Text` document,
metadata preserved), with the question **fixed in config** — `prompt` and `systemPrompt` sit
beside the `model` (default prompt: `Describe this image in detail.`). The cloud ones hold no
key: each one's key is its connection, which the config names, and `model` must be one the
connection allows. Pipeline file, `image_vision_openai`:

```json
"config": { "connection": "OpenAI", "model": "gpt-6.1-terra", "prompt": "Extract every visible serial number and label." }
```

How they differ from `llm_*`: `llm_openai` and friends consume `questions` and answer
per-question (or serve agents via `control`); `image_vision_*` cannot be invoked by an agent
and take no `questions` — they apply one configured prompt to every image that flows past.
Use them for batch annotation/OCR/description; use a vision-capable `llm_*` behind `chat` for
free-form questions. Default models: OpenAI `gpt-6.1-terra`, Gemini `models/gemini-helium`,
Mistral `mistral-large-4-0`, Ollama `gemma4:12b` (local; its Ollama connection names
its server). The `documents` route feeds indexing: vision text → `preprocessor_langchain` →
embedding → store makes video frames or image sets searchable.

### Pattern 25: Image operations in batch

```text
filestore_source → parse → image_cleanup → ocr → ...                      (better OCR)
webhook → parse → background_removal → filestore → response_json          (cutouts, persisted)
parse → thumbnail → image_vision_* (documents)                            (cheaper vision)
```

- `image_cleanup` (`image → image`, no config): OCR pre-processing — grayscale, contrast
  (CLAHE), deskew, despeckle; always outputs PNG. Drop it between `parse` and `ocr`.
- `thumbnail` (`image → image`/`documents`, no config): fixed 128×128 PNG center-crop; emits
  an `Image` document per stream on `documents` — feed a vision node to cut token cost.
- `background_removal` (`image → image` + `text`): BiRefNet cutout — straight-alpha RGBA PNG
  on `image`, JSON alpha stats on `text`. Profiles `birefnet-default` (1K) / `birefnet-hr`
  (2K, finer hair/edge detail); `maxEdge` caps inference resolution.

For folder-scale batches, source from the account file store (`filestore_source`, folder
`path`, `recursive: true`) and sink with `filestore` — the run is finite, ending when the
folder is fully processed (Pattern 18 covers fetching the outputs).

### Pattern 26: Pose and depth estimation

```text
webhook → parse → pose_estimation → filestore     (or response_image / response_text)
```

Both are `image → image` + `text` nodes, one result pair per frame:

| Provider | `image` out | `text` out | Config |
| --- | --- | --- | --- |
| `rocketride.pose_estimation` | Frame annotated with skeleton + keypoints | JSON array of persons (box + 17 COCO keypoints) | `model` `rtmpose-tiny`/`-medium` (default)/`-large`; `threshold` (default 0.3); `max_persons` (default 20) |
| `rocketride.depth_estimate` | Colorized depth map (red = near, blue = far) | JSON stats `{min, max, mean}` | profile `v2-small` (Depth Anything V2); `maxEdge` (default 1024) |

Each output lane is produced only when something downstream listens on it — wire `text` to a
response/store node for the machine-readable result. For video, put `frame_grabber` in front
(`video → image`, one stream per frame).

### Pattern 27: Structured extraction with validation

```text
webhook → parse → extract_data → schema_validate → response_answers
    [controlled by extract_data: llm]
```

`extract_data` (requires an `llm` control connection) pulls a configured column set out of
`text`/`table`/`documents`. Chunks merge progressively; ONE consolidated JSON result is
emitted per object at close — on `answers` as a single answer, and/or on `documents` as one
document per extracted row (feed that to embedding → store to index rows):

```json
{ "id": "extract_data_1", "provider": "rocketride.extract_data",
  "config": { "fields": [
      { "column": "invoice_number", "type": "text", "defval": "" },
      { "column": "total", "type": "decimal", "defval": "" } ] },
  "input": [{ "lane": "text", "from": "parse_1" }] }
```

(Wire the controlled LLM with `"control": [{ "classType": "llm", "from": "extract_data_1" }]`.)
Field `type`s include `text`, `decimal`, `int`, `date`, `datetime`, `json`, `url`, `email`,
`phone`, `uuid` (1-32 fields). `schema_validate` (`answers → answers`) is the validation
guard — but know what it validates: **structured financial fact records**, not arbitrary
JSON. It deterministically flags missing/non-numeric amounts, missing currency,
metric/category mismatches (a cost row declared as revenue), sign violations, and missing
provenance, adding a `validation` block per fact; it never fixes, drops, or reorders records,
and calls no LLM. For validation against a general JSON Schema, use `landing_ai_extract`
(Pattern 16) with `strict: true` instead.

> **Pitfall 14 — expecting `response_json` to return LLM output.** The `json` lane is produced
> only by `webhook` and `filestore`. Structured results from `extract_data`,
> `landing_ai_extract`, or an `expectJson` LLM leave on **`answers`** — terminate with
> `response_answers` (JSON answers arrive to the client already parsed). `response_json` is for
> `filestore` file references and webhook JSON pass-through.

### Pattern 28: pgvector — `postgres` vs `db_postgres`

Two Postgres providers, two different jobs; mixing them up fails validation:

| | `postgres` (pgvector) | `db_postgres` (relational) |
| --- | --- | --- |
| Role | Vector store INSIDE your Postgres (pgvector extension) | Text-to-SQL over existing tables |
| Lanes | `documents` in (terminal); `questions` in → `documents`/`answers`/`questions` | `questions` in → `table`/`text`/`answers` |
| LLM | No `llm` port — never wire `control` to it | `llm` control connection only for natural-language questions (writes the SQL; `max_attempts` retries via EXPLAIN); raw SQL through `execute` needs none (`allow_execute` off by default) |
| Config | `database`, `collection` (table name), `similarity` (`cosine`/`l2`/`inner_product`); needs `embedding_transformer` in front of BOTH lanes | `database`, `table`, `db_description` (describe the schema — better SQL) |
| Login | a `postgres` connection, named in the config (`"connection": "PostgreSQL"`) | the same |

Neither node holds a host, user or password: each logs in with the `postgres` connection its
config names, which holds the server's address and logins and allows the node's `database`
(see "Connections"). Its "May write" field (`mayWrite`) decides whether the node may write.
A node that writes no `database` uses the one database its connection allows, when it
allows exactly one. A run whose name finds no `postgres` connection (yours, your home team's or
the workspace's) is refused (`TASK_AUTH_REQUIRED`, `name_not_found`), and a
pipeline that still writes the old `host`/`port`/`user`/`password` is refused at validate, start
and publish, naming each as a setting the node does not declare.

Wiring is identical to `qdrant` (Starter 2 / Pattern 3) — only the config block changes:
`{ "connection": "PostgreSQL", "database": "rocketride", "collection": "documents", "similarity": "cosine" }`. Both can also
serve an agent as a tool (`postgres` exposes `search`/`upsert`/`delete`). Use `postgres` to
avoid running a separate vector database when you already operate Postgres.

> **Pitfall 15 — vector store wired like a SQL node (or vice versa).** `db_postgres` without
> an `llm` control connection cannot answer natural-language questions (raw SQL through
> `execute` still works); `postgres` without an embedding node in front stores nothing
> searchable (and search must use the SAME embedding model as ingestion).

### Pattern 29: Choosing a store — relational vs vector vs graph

| You need | Family | Providers | Wiring shape |
| --- | --- | --- | --- |
| 'Find content like this' — semantic similarity over chunks | Vector | `qdrant`, `postgres` (pgvector), `pinecone`, `milvus`, `chroma`, `weaviate`, `rocketride_vector` (built-in) | `documents` in via embedding (ingest); `questions` in via embedding (search). No LLM port |
| Exact answers over structured tables — filters, joins, aggregates | Relational | `db_postgres`, `db_mysql`, `db_clickhouse`, `db_supabase`, `rocketride_sql` (built-in) | `questions` → `table`/`text`/`answers`; `llm` control for natural-language questions (crafts SQL), not needed for raw SQL via `execute`. No ingestion lanes — data already lives in the DB |
| 'How is A connected to B' — relationship traversal | Graph | `graph_neo4j`, `graph_falkordb`, `rocketride_graph` (built-in) | `questions` → `table`/`text`/`answers`; `llm` control REQUIRED (crafts Cypher). Queries an EXISTING graph (Pattern 14) |

Rules of thumb: unstructured documents you must search → vector (Patterns 1/3). Numbers,
inventories, transactions → relational (give the LLM a good `db_description`). Entity
relationships → graph — noting the graph nodes only QUERY a graph; to build one from text,
use `tool_cognee` (Pattern 22). The families compose: an agent can control any of these as
tools, so RAG plus a `db_postgres` tool on one agent is a common shape. The built-in
`rocketride_sql`, `rocketride_vector` and `rocketride_graph` variants take no database
connection settings in the pipeline, only a `scope` (default `@org`) naming whose managed
database they use; the server picks the database and runs every statement, and no
connection string reaches the task (ROCKETRIDE_COMPONENT_REFERENCE.md, "RocketRide Cloud
Database Nodes"). On RocketRide Cloud they use PostgreSQL. A self-hosted server without a
database broker serves `rocketride_sql` and `rocketride_vector` from a SQLite file per scope
and refuses `rocketride_graph`. For your own database,
use `db_postgres` for SQL, PostgreSQL (pgvector), provider `rocketride.postgres`, for vectors, or
`graph_neo4j` / `graph_falkordb` for graphs.

### Pattern 30: Custom skills for an agent (`tool_skills`)

```json
{ "id": "tool_skills_1", "provider": "rocketride.tool_skills",
  "config": { "folder": "skills", "skills": [
    { "skillName": "release-notes",
      "skillDescription": "Write release notes from merged changes. Use when asked for release notes or a changelog.",
      "skillInstructions": "Group the changes into Added, Fixed and Changed. One short sentence per change." } ] },
  "control": [{ "classType": "tool", "from": "agent_rocketride_1" }] }
```

Gives the agent skills in the `SKILL.md` format: rows in `skills` (paste a whole `SKILL.md`,
frontmatter included, into `skillInstructions` and leave the name and description empty), or
a `folder` in the RocketRide file store with one subfolder per skill, each holding a
`SKILL.md` and any reference files. The agent gets `load_skill`, whose description lists every
skill, and `read_skill_file` for a folder skill's bundled files. Skills are read on each call,
from the caller's file store, so a changed folder needs no restart; `skills` and `folder` are
parameters of the call, which a pipeline can expose in its `parameters` map. Works with every
agent node; a plain `tool` node with control wiring only.

---

## Starter Pipelines

Two complete, verified pipelines. Copy, then regenerate `project_id`. (`ui` blocks omitted —
add positions per the `ui` section if humans will open these on the canvas.)

### Starter 1: File processing (upload → parse → OCR → NER → anonymize → text out)

Drive with `client.send_files()`. `parse` sends `text` straight to `ner` and routes `image`
through `ocr`, whose text merges into the same `ner` node.

```json
{
	"components": [
		{ "id": "webhook_1", "provider": "rocketride.webhook",
		  "config": { "hideForm": true, "mode": "Source", "type": "rocketride.webhook" } },
		{ "id": "parse_1", "provider": "rocketride.parse", "config": {},
		  "input": [{ "lane": "tags", "from": "webhook_1" }] },
		{ "id": "ocr_1", "provider": "rocketride.ocr", "config": {},
		  "input": [{ "lane": "image", "from": "parse_1" }] },
		{ "id": "ner_1", "provider": "rocketride.ner", "config": {},
		  "input": [
			{ "lane": "text", "from": "parse_1" },
			{ "lane": "text", "from": "ocr_1" }
		  ] },
		{ "id": "anonymize_text_1", "provider": "rocketride.anonymize_text", "config": {},
		  "input": [{ "lane": "text", "from": "ner_1" }] },
		{ "id": "response_text_1", "provider": "rocketride.response_text", "config": { "laneName": "text" },
		  "input": [{ "lane": "text", "from": "anonymize_text_1" }] }
	],
	"project_id": "6744c740-0cdb-4667-b471-6c31d17d92d2",
	"viewport": { "x": 0, "y": 0, "zoom": 1 },
	"schema": 2,
	"version": 1
}
```

### Starter 2: Chat + LLM with RAG retrieval

Drive with `client.chat()`. The `prompt` node merges retrieved `documents` with the question
before the LLM. Ingest documents separately (Pattern 3) into the same collection.

```json
{
	"components": [
		{ "id": "chat_1", "provider": "rocketride.chat",
		  "config": { "hideForm": true, "mode": "Source", "type": "rocketride.chat" } },
		{ "id": "embedding_transformer_1", "provider": "rocketride.embedding_transformer",
		  "config": { "profile": "miniLM" },
		  "input": [{ "lane": "questions", "from": "chat_1" }] },
		{ "id": "qdrant_1", "provider": "rocketride.qdrant",
		  "config": { "connection": "Qdrant", "collection": "documents" },
		  "input": [{ "lane": "questions", "from": "embedding_transformer_1" }] },
		{ "id": "prompt_1", "provider": "rocketride.prompt",
		  "config": { "instructions": ["Use the provided context to answer the question. If the context is not relevant, say so."] },
		  "input": [
			{ "lane": "documents", "from": "qdrant_1" },
			{ "lane": "questions", "from": "qdrant_1" }
		  ] },
		{ "id": "llm_openai_1", "provider": "rocketride.llm_openai",
		  "config": { "connection": "OpenAI", "model": "gpt-6.2-sol" },
		  "input": [{ "lane": "questions", "from": "prompt_1" }] },
		{ "id": "response_answers_1", "provider": "rocketride.response_answers", "config": { "laneName": "answers" },
		  "input": [{ "lane": "answers", "from": "llm_openai_1" }] }
	],
	"project_id": "1327e7c0-8479-4ab7-a319-c4dc944daeb5",
	"viewport": { "x": 0, "y": 0, "zoom": 1 },
	"schema": 2,
	"version": 1
}
```

The Qdrant server and its key are not in the file, and neither is the OpenAI key. The file names
two connections, `Qdrant` and `OpenAI`. Set them up in two steps:

1. In Settings > Agent Connections, add a Qdrant connection named `Qdrant` that allows the
   collection `documents`, and an OpenAI connection named `OpenAI` that allows `gpt-6.2-sol` (a new
   one allows every model). A team admin or workspace admin may add them for a team or the
   workspace instead; a run finds yours first, then your home team's, then the workspace's.
2. Validate the pipeline: each entry of `credentials[]` must be `bound`.

A call may pass another collection the connection allows, through the pipeline's `parameters`
map; the node refuses one the connection does not allow. A run whose name finds no connection
of a node's type does not start, and the refusal names the node.

For a no-RAG chat, drop `embedding_transformer_1`, `qdrant_1`, and `prompt_1` and wire
`{ "lane": "questions", "from": "chat_1" }` straight into the LLM (Pattern 2).

### Driving pipelines from code (pointers)

- Start once with `client.use(filepath='...')` and reuse the returned token (the CONTROL ID:
  transient, valid for the life of the control, never persisted; the address rides beside it
  as `address`). The same spec reuses your live control; `use_existing=True` validates and
  resolves the submitted pipeline, then attaches to the control live for that `(project_id, source)`
  whatever its configuration. A control is keyed by owner +
  `project_id` + resolved configuration, so to run the same pipe more than once at a time give
  each `use()` its own `token=` segment (it becomes that instance's `project_id`). `project_id`
  is required on every spec.
- One ENGINE serves every control of one shape: your spec runs share your own engine per
  shape (a `threads`/`args` value off the server's policy gets an engine of its own), and a
  published pipe's callers share one engine per shape, each with their own configuration
  (ROCKETRIDE_CONCEPTS.md, "Engines are shared by shape"). A listener or poller source keeps
  an engine per owner on every rung; a RocketRide cloud database node does not.
- **Never block the async event loop** (`input()`, `readFileSync()`, `time.sleep()`): a
  blocked loop starves the websocket keepalive and the connection dies after ~60s idle with
  `Connection closed` / `Connection timeout`. Use the async I/O patterns in
  ROCKETRIDE_python_API.md / ROCKETRIDE_typescript_API.md (critical section).
- Read response keys via `result_types` rather than assuming defaults (see Response Nodes).

> **Pitfall 11 — extending the engine: raw Pydantic models into `dictToJson`.** In custom
> node or filter-callback code, never pass a Pydantic model (`Question`, `Answer`,
> `IInvokeLLM`, `IInvokeTool`, ...) directly to the engine's JSON utilities — it crashes the
> C++ side. Call `.model_dump()` first: `dictToJson(question.model_dump())`.

---

## Validation Checklist

- [ ] File named with `.pipe` extension
- [ ] `components` is the FIRST field; `project_id`, `viewport`, `schema: 2`, `version` at the bottom
- [ ] `project_id` is a fresh literal short id, one dot-free segment (never a variable, never reused)
- [ ] Every component `id` unique; every `provider` exists in the catalog (`getServices()`)
- [ ] Every component has a `config` object (even `{}`)
- [ ] Source config: a source whose schema has `mode` has all of `hideForm`, `mode: "Source"`, `type` (a marked source wins). A source whose schema has no `mode` (`telegram`, `filestore_source`) has only `type`: its schema refuses `hideForm` and `mode`. With none marked, a single such source is implied; two or more, or a modeless source beside other starts, need top-level `source`
- [ ] More than one start? Top-level `source` names the entry component
- [ ] Lane types match on every connection (upstream output = downstream input, per catalog)
- [ ] Non-source, non-invoked components all have `input`; no cycles, no orphans
- [ ] `control` arrays sit on the CONTROLLED nodes; every `invoke` minimum satisfied
      (`agent_rocketride`: exactly 1 llm + exactly 1 memory; managers: their sub-agent channels)
- [ ] Sub-pipelines self-contained: no data input into `tool_pipe`, no node shared between two
      control roots, no merge back into the main flow; each branch ends in its own response node
- [ ] Every config key is one the node's schema declares: no `"parameters": {}` stub, no
      `apikey`, token or password in any node; `memory_internal` config is `{}`
- [ ] Every node that takes a connection names one first in its config
      (`"connection": "<standard name>"`), and no other node names one; validate's
      `credentials[]` reports each `bound`; no `${...}` placeholder anywhere (nothing fills one)
- [ ] Ingestion-only pipelines end in a store; response nodes only where results return to the client
- [ ] Media-lane smoke tests use CONTENT-BEARING fixtures — an image with
      visible text, audio with speech. A blank/1×1 file proves the branch
      runs without error, never that it extracts anything

## Error Messages

Validation errors (pipeline rejected before running):

| Error contains | Cause / fix |
| --- | --- |
| `'pipeline.components' must be an array` | Missing/malformed `components` — provide the array, first |
| `Component 'id' must be a non-empty string` / `Duplicate component` / `'provider' must be a non-empty string` | Every component needs a unique string id and a catalog provider name |
| `missing 'config' object` | The component's `config` is a text, a list or a number — make it an object (at minimum `{}`) |
| `config 'profile' must be a non-empty string` / `config missing profile object '<name>'` | `profile` must be a string; a same-named section, if present, must be an object |
| `input has unknown lane <lane>` | Use a lane name from the catalog |
| `input references unknown component id:` / `control references unknown component id:` | `from` must name an existing component |
| `'pipeline.source' references unknown component id:` | Point `source` at a real component id |
| `'pipeline.source' must be a non-empty string` | `source` is a number, `true` or a non-empty list or object — write one component's id (an empty list or object, like `false`, counts as no `source`) |
| `"<id>" is not a source: its node ... cannot start a pipeline` | `source` names a component whose node is no source — name a source component |
| `"roots" must be a list of storage paths` / `roots: '<path>' names no team or org tree` | Write `roots` as a list of `@<team>/...` or `@org/...` paths, or leave it out |
| `Pipeline has multiple source components, please specify one explicitly` | Two+ `mode: "Source"` components, or no marked source and two+ source nodes without `mode` — add top-level `source` (or pass `source` to `client.use()`) |
| `...must not be shared with the main pipeline or another start` | Sub-pipeline node also reachable from a start — make the sub-pipeline self-contained (ownership rule 3) |
| `...is reachable from two control roots...a node has exactly one lifecycle owner` | Node shared between two invoke nodes' sub-pipelines — one sub-pipeline per invoke node (rule 2) |
| `...drives a sub-pipeline and is also data-fed...` | Remove the data input from the invoke node (rule 1) |

Wiring errors. `validate()` checks the pipeline against the services it names. A run does
not, so a pipeline with these errors can still start and then fail or lose data:

| Error contains | Cause / fix |
| --- | --- |
| `which is not a service on this engine` | Unknown or misspelled provider; use one from the service catalog |
| `which is not a class of <provider>` | A `control` entry on the wrong node; put it on the node being called, with `from` naming the node that calls it |
| `which <provider> does not produce` | The upstream node never writes that lane; wire it from a node that does |
| `which <provider> does not take` | The node never reads that lane, such as a data input into invoke-only `tool_pipe`; remove the input or use a lane the node takes |

Runtime errors:

| Error | Likely cause / fix |
| --- | --- |
| `Connection closed` / `Connection timeout` | **Blocked async event loop** — async I/O only; see the SDK docs |
| `KeyError: 'answers'` | Custom `laneName` changed the response key — read keys via `result_types` |
| `Pipeline is already running` | `use()` while running — `use_existing=True`, `terminate()` first, or a distinct `token=` segment per instance |
| `Component not found` / `Lane not supported` | Provider or lane not in the catalog — check spelling and `lanes` |
| `Connection refused` / `Invalid API key` | External service down, or wrong values — check the values written in the node's settings, and the fields of the connection its config names (Agent Connections); a wrong key shows on the node's first call |
| `TASK_AUTH_REQUIRED` / `The pipeline needs a credential for "<node>" (<type>: <sentence>)` | A node's connection cannot serve it — read each `missing` entry's `reason` and `text`, and fix it as the table in "Connections > When a run is refused" says |

---

**Remember:** every `.pipe` file is a complete, self-contained pipeline definition. When in
doubt: check `getServices()` for what exists and `getService(provider)` for how to
configure it (local copies under `.rocketride/`), start minimal
(source → response), and add one pipeline component at a time.
