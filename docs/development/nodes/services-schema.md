---
description: "The services*.json schema that registers a RocketRide node with the engine, declares its UI and defines its lanes and settings."
---

# Node Service Definitions (`services.json`)

A node lives in `nodes/src/nodes/<node>/` and is defined by one or more
**`services*.json`** files. That one file pulls triple duty:

1. **Registers** the node with the engine (protocol, class, executable).
2. **Declares how it connects** to other nodes (`lanes`).
3. **Describes its configuration UI** via `propertyDefinitions` and
   `properties`.

A directory may contain several definitions (`services.chat.json`,
`services.manager.json`, …); each registers a separate service/variant. A file
with **no `protocol`** registers no service at all — it is a library of shared
`propertyDefinitions` (see below). The files are **JSONC**: `//` comments and
trailing commas are allowed, so they cannot be read with a strict JSON parser.

> For how nodes wire together and how to add one, see
> [Pipeline Nodes](index.md). For testing, see [Node Testing](testing.md).

---

## Top-level keys

| Key                   | Required | Purpose                                                                 |
| --------------------- | :------: | ----------------------------------------------------------------------- |
| `title`               |    ✓     | Display name shown on the canvas tile.                                   |
| `protocol`            |    ✓     | Endpoint protocol, e.g. `rocketride.llm_openai://`. The part before `://` is the node type: one services file per type, in any letter case. A second file naming a type stops the engine's start, naming both files. |
| `classType`           |    ✓     | What the node is — free-form tags that drive catalog grouping and behavior. In use: `agent`, `audio`, `crewai`, `data`, `database`, `deepagent`, `embedding`, `graph`, `image`, `infrastructure`, `llm`, `memory`, `other`, `preprocessor`, `rerank`, `search`, `source`, `store`, `target`, `text`, `tool`, `video`. May be `[]`. |
| `capabilities`        |    ✓     | Engine behavior flags, validated against a fixed set: `security`, `filesystem`, `substream`, `network`, `datanet`, `sync`, `internal`, `catalog`, `nomonitor`, `noinclude`, `invoke`, `gpu`, `nosaas`, `focus`, `noremote`, `deprecated`, `experimental`, `debug`. An unknown value is a load error. |
| `register`            |          | `filter`, `endpoint`, or omitted. Registers a factory of that type.      |
| `sourceKind`          |          | Sources only: how work reaches the source. `request` (every unit of work arrives as a caller's request: webhook, chat, dropper, tools), `listener` (it listens on an outside channel for as long as it runs: Telegram, Discord) or `scan` (it reads a store on its own: S3, Azure, SharePoint, the file system). A source that declares none is a `scan`. The Pipeline Tool declares no kind and cannot be a pipeline's top-level source: validate, publish, start and a schedule refuse it (it is an inline tool filter). A node that declares neither this, nor the class `source`, nor a `_source` lane is no source: a schedule or a run-now of it is refused (a node with a `mode` setting may also be marked `"mode": "Source"` in the pipeline). Any other value is a load error. It reaches clients in the services catalog. |
| `permission`          |          | The most the node can do with any settings, any mode and any tool it offers an agent: `read` (it changes nothing outside the run; calling a model or reading a store is read), `write` (it adds or changes data outside the run, or sends something out, and never deletes) or `destructive` (it can delete or drop data, or runs code, statements or requests it does not bound). It describes the node, not a user's rights. A pipeline takes the most permissive of its nodes', and `interfaces()` answers it. A node that declares none, and a node a user published, count as `destructive`. Any other value is a load error, so the node's seed or upload is refused. It reaches clients in the services catalog. Every node shipped with the engine declares one (`nodes/test/test_permission.py`). |
| `path`                |          | Module path of the implementation, e.g. `nodes.llm_openai`.             |
| `prefix`              |          | Path segment, `source`-mode nodes only. |
| `description`         |          | A string, or an array of strings concatenated as-is (embed `\n` where a line break is wanted). |
| `documentation`       |          | External documentation URL for the node.                                |
| `icon`                |          | SVG filename next to the definition (auto-discovered, auto-themed).     |
| `lanes`               |          | **Data-flow ports** (see below). Absent for `tool` nodes.              |
| `invoke`              |          | Control-plane slots an agent node accepts, name → `{description, min, max}` (e.g. `llm`, `tool`, `memory`). |
| `actions`             |          | UI actions the node supports: `delete`, `export`, `download`. Like `capabilities`, an unknown value is a load error. |
| `propertyDefinitions` |          | Named property definitions, global and/or local (see below).           |
| `properties`          |    ✓     | Ordered list of properties shown in the node's config panel (see below). May be `[]` for a node with no configuration. |
| `test`                |          | Automated test cases (see [Node Testing](testing.md)).                 |
| `fulltest`            |          | Extended cases run only by the full test sweep (see [Node Testing](testing.md)). |
| `stateKeyRule`        |          | Store nodes only: how the endpoint key that names the node's stored scan state is made from its settings, and which store it belongs to (see below). Read by the server only; new nodes do not carry it. |
| `legacy`              |          | Data of an earlier pipeline format, no longer used to convert a pipeline (see below); being removed. New nodes do not carry it. |

---

## `lanes`: how the node connects (data flow)

`lanes` maps each **input** lane to the list of **output** lanes it produces:

```jsonc
"lanes": {
  "image": ["text"]   // consumes `image`, produces `text`
}
```

Two nodes are wire-compatible when an upstream **output** type matches a
downstream **input** type. Nodes with **no `lanes`** (most `tool` nodes) do not
flow data, they **bind to an agent's tool channel** instead. The full lane-type
ontology and the wire-vs-bind rule live in
[Pipeline Nodes → How nodes connect](index.md#how-nodes-connect).

---

## `propertyDefinitions`: named property definitions

`propertyDefinitions` is a map of name → property definition. The name is the
map key; it is never repeated inside the definition itself.

- **Global** definitions live in `nodes/src/nodes/core/services.common*.json`
  and are available to every node.
- **Local** definitions live in the node's own `services*.json`, under its own
  `propertyDefinitions`, and are only visible to that node.

On a name collision, the **local** definition wins.

An entry may itself be written as `{"base": "name", ...overrides}` to alias
another definition under a locally unique name, e.g.:

```jsonc
"propertyDefinitions": {
  "qdrant.cloud.host": { "base": "vector.host", "description": "Enter the server IP address e.g. <your-instance-name>.<region>.qdrant.io" }
}
```

The final property name is always the **last dot-separated component** of
whatever reference produced it (`vector.host` → `host`, `qdrant.cloud.host` →
`host`) — the dotted prefix exists only to keep keys globally unique, and is
dropped for the name shown in the final schema. Names must be unique among
siblings within the same `properties` list (or the same group/branch — see
below).

A definition may be a plain field, or one of the structural forms described
under [Property notations](#property-notations) below.

---

## `properties`: the config panel

`properties` is the ordered list of what's shown in the node's config panel.
Each entry is one of:

- **a bare string** — a reference to a `propertyDefinitions` entry by name.
- **`{"base": "name", ...overrides}`** — same, with the listed members merged
  on top of the referenced definition (overrides win).
- **an inline object carrying its own `"name"`** — a fully authored property,
  not resolved via lookup.

---

## Property notations

- **Plain field** — `type`, `title`, `description`, `default`, plus the flags
  `hidden`, `secret`, `readonly`, `required`, `deprecated`. `secret` marks a
  field of a connection's form (a property a `credentials` block lists); a
  node's own settings hold no secret (see
  [`credentials`](#credentials-the-nodes-connection-type-and-every-place-a-type-is-pinned)).
  `advanced` marks a setting few people change (a timeout, a limit, a tuning
  number): the node panel draws it under one closed "More options" line below
  the other settings, a selector with its chosen branch and a group with its
  children. The line opens by itself when a setting under it holds a value or
  shows a problem. The flag changes only where the field is drawn: the value,
  its default and its validation are unchanged, and the engine passes the flag
  through as it does the others. Keep it off a setting that decides what an
  agent may do (read-only, allow delete, allowed methods) and off a
  connection's fields; a flagged setting that is required with no default is
  drawn with the others regardless. Do not add a switch of the node's own
  that shows or hides settings ("Advanced mode", "Show advanced settings"):
  flag the settings instead.
  Standard constraints also apply:
  `minLength`/`maxLength` for strings, `minimum`/`maximum` and
  `exclusiveMinimum`/`exclusiveMaximum` for numbers, and `pattern` for strings.
  As in JSON Schema, an `integer` setting takes a number with no fraction
  however it is written (`5`, `5.0`, `1e1`), and the node reads it as an int.
  The pipeline file keeps the number as written: the engine converts it only
  for the node, and the node panel writes `5` the next time it saves the node.
- **Empty text** — the `default` stands in for a field left out, outside a list
  only, and never for empty text. A field stored under a branch that is not
  selected is not checked and does not reach the node (in a row of a list, storing
  such a branch is an error, but `null` in its place counts as not stored and the
  row is left as it is). Elsewhere empty text is an error in:
  - a `required` field, unless its type is one the engine does not check, such as
    `upload`;
  - a selector outside a list: its value must name a branch;
  - a `string` field outside a list, with no `enum`, whose `default` is not empty
    and whose `minLength` or `pattern` refuses empty text.

  In any other field it reaches the node as written, even past a `minLength`. A
  `constant` outside a list always holds its `default`. A group of fields is
  not a field: outside a list, any text in its place is a type error.
- **`pattern` and `patternDescription`** — `pattern` is the form a string value
  must have, and it is enforced: the engine refuses a value its leaf's pattern
  refuses while the config resolves, and the node panel refuses it before the
  save. One text is read by two engines — Python here, ECMAScript with the `u`
  flag in the panel — so write it with neither inline flags nor `\s`, `\d` or
  `\w`, whose meanings differ between them (spell the characters out as a class
  instead), and anchor it with `^` and `$`: the check is a search, so an
  unanchored pattern also takes any value that merely contains an acceptable
  part. `$` is the end of the value in both engines, as in JSON Schema: the
  engine does not read it as Python's "end, or before a final newline". A test
  over every pattern every node ships holds all of this.

  `patternDescription` says the same form in words, and it is what the person
  reads when the value is refused; without it the refusal prints the pattern
  itself. **A pattern longer than 80 characters must have one** — the database
  nodes' scope pattern is 737 characters, and a wall of regex is a worse answer
  than none — and `nodes/test/test_schema_patterns.py` fails a leaf that breaks
  this rule. Write it to follow the field's name, as the message is built that
  way: `"patternDescription": "must be @org (the default), @team, ..."` is read
  as `"scope" must be @org (the default), @team, ...`.

  The value is also bounded before it is searched, because a search costs time
  in the length of the value: a leaf's own `maxLength` where it has one, else
  1,024 characters, past which the value is refused on its length and never
  searched.

  **`maxLength` bounds the value as stored, so do not use it to express a limit
  that is really about a trimmed or normalised form of the value.** The database
  nodes' `scope` learned this: its names are limited to 64 characters of the
  trimmed, composed name, a `maxLength` of 65 was added to say so, and it then
  refused `@` followed by twenty spaces and a 64-character name — 86 characters
  as stored, and a perfectly valid name. The leaf carries no length now; the
  limit lives where the trimming happens, and the 1,024-character cap is left to
  do what it is for, which is bounding the search.

  A `pattern` is part of the shape the schema asks for, so a validator asked for
  the shape only (`validateConfig(syntaxOnly=True)`) still holds a value to it,
  as it holds the value to its type and its bounds. What shape-only mode leaves
  out is a node's own judgements, not the schema's.
- **`exclusiveMaximumOf`** — a number that must be less than another setting's
  value, the one rule that reads two settings: `"exclusiveMaximumOf":
  "chunk_size"` on the chunker's overlap. It names the other setting by its
  short name (the last part of its path), found among the settings the config
  reaches, so a leaf inside a selector branch is bounded by its own branch's
  setting of that name. The engine checks it while the config resolves
  (validate, publish, start, and a call's parameters) and the node panel before
  the save, naming both settings and never a value: `"sentence.chunk_overlap"
  must be < the value of "sentence.chunk_size"`. A value that is not a number
  is left to its own checks, and a rule naming no setting the config reaches
  checks nothing, so `nodes/test/test_bound_of.py` fails a rule that names no
  number beside it. Keep a node's own check of the same rule where it has one:
  a single node's save runs it too.
- **`reserved`** — the values a string field may not take, and the sentence
  that says so:
  ```jsonc
  "reserved": {
      "values": ["result_types", "name", "metadata"],
      "message": "Result key {keys} is reserved: the result already holds {reserved}. Choose another key."
  }
  ```
  `{keys}` names the forbidden values the config uses, quoted and sorted;
  `{reserved}` names the whole list. Fields that carry the same declaration (a
  top-level field and the same field inside an array's items) are answered in
  one sentence. Unlike `pattern`, this is not checked while a config resolves,
  so it does not refuse a save on every component: validate and publish check
  it only for the nodes the pipeline's source reaches (the engine's own walk:
  its data consumers, the nodes it invokes and theirs), and a node checks it in
  its own validator and at each call, all through `rocketlib.reserved_problems`.
  So one list and one sentence serve all three. Whole-pipeline validate with no
  source checks it on no node and says so; publish checks the nodes every
  source of the pipeline reaches.
- **Enum** — `"enum": [["value", "Label"], ...]`.
- **Enum with property sets** — when different values expose different
  sub-properties, `"enum"` is an object keyed by value instead of an array:
  ```jsonc
  "enum": {
    "cloud": { "title": "Cloud", "properties": ["vector.host", "vector.port"] },
    "local": { "title": "Local", "properties": ["vector.host"] }
  }
  ```
- **Grouped subsection** — `{"name": "...", "properties": [...]}`, groups
  related fields together.
- **Array** — `{"name": "...", "type": "array", "item": <property specifier>}`,
  a repeatable list of a single field (the item can itself be a reference or
  an inline definition). `"type": "array"` is required. Write `item`, not
  JSON Schema's `items`: the engine resolves the property names of an item
  only under `item`, so under `items` they stay names and no element is
  checked. The forms lint (`items-unresolved`) refuses such an item; an
  inline single field (`"items": {"type": "string"}`) names nothing and is
  read the same either way.
- **`type: "constant"`** — a fixed, non-editable value baked into the schema
  (e.g. a discriminator field). For a setting, the node always reads the
  constant. A pipeline may leave it out, store `null` or `""` (both read as
  nothing stored), or store the constant itself; any other stored value is
  refused at validate, start and publish, naming the key and the constant,
  since the node would never read it. A key under a selector branch that is
  not selected is not checked: it is kept as it is. The root `type` is the
  exception: it is the engine's key, judged by the checks of a source.
  Inside a list (a list of constants, or a field of a list's rows) a stored
  value is held to the constant the same way, but a missing one is not
  filled in: the node reads the row as stored.
- **`type: "oauth2"`** — a sign-in grant. It is a field of a sign-in
  connection's form only (the `google` and `microsoft` types, in
  `core/services.common.google.json` and `core/services.common.microsoft.json`),
  never a node setting: the person signs in on the connection screen, the grant
  is stored as the connection's secret field, and the server refreshes it. A
  connection is a sign-in when its credential mode holds such a field (see
  [`credentialMode`](#credentialmode-a-connection-that-signs-in-more-than-one-way)).
  Name the field `grant`, so the node reads `creds.fields['grant']` whichever
  form it is in.
- **`type: "upload"`** — a file upload; `"options": {"accept": "..."}`
  restricts the accepted file type.
- **`env`** — never declared: no field names a variable its value would be
  filled from (nothing fills a `${...}` placeholder), and the forms lint's
  `env-variable` rule refuses one. A secret is a field of the node's
  connection (its `credentials` block); any other value is written in the
  setting.
- **`deprecated`** — `"deprecated": true` on a field, a group, a selector
  branch (`"claude-opus-4-1": { "title": "Claude Opus 4.1", "deprecated": true, ... }`),
  or a list choice as a third member (`["echo", "Echo", { "deprecated": true }]`).
  What is deprecated keeps working where a pipeline already uses it, and is
  not offered: the settings form hides a deprecated field unless a value
  is stored for it, and then marks it "(deprecated)"; a dropdown or checkbox
  list leaves out a deprecated choice; a connection's allowed part shows a
  deprecated choice only while the connection allows it, in its place and
  marked "(deprecated)", so it can be unticked. It is never a default: a
  deprecated declared default gives way to the first choice that is not
  deprecated (the engine orders a selector's branches alphabetically). A
  deprecated field is never required. Validation gives a warning, never an
  error (`<Title> is deprecated`, `<Title>: "<choice title>" is deprecated`);
  Save, Play, a run and a request accept it. The flag reaches the client on
  the served schema (`ServiceProperty.deprecated` in the TypeScript SDK,
  `SERVICE_PROPERTY` in Python), and `rocketlib.config.default_of` is the one
  default rule.
- **`param`** — `"param": true` makes the property a per-call parameter: a
  pipeline may expose it in its `parameters` map, and each call may then send
  its own value, which the node reads from `self.settings` (never
  `self.config`, which refuses it). It is legal on any leaf, a leaf inside a
  selector branch, a selector itself (the call's value picks the branch its
  settings resolve under) and a whole array (the caller sends the whole list;
  each element is checked against the array's `item`). It is a load error on
  a grouped subsection, inside an array item, and on a `constant`, `oauth2`,
  `upload`, `secret` or `env` property. Whether a key should be a parameter
  is a cost question: keep it configuration only when the node's `IGlobal`
  builds something expensive from it (weights in memory, a connection pool, a
  token that costs a network round trip, a subprocess, a listener); anything
  cheap is a parameter. An alias inherits the flag from the definition it
  names. The engine strips the flag and lists each parameter, with its
  `path`, in the resolved schema's `params`.
- **`tool`** — whether an LLM may set a parameter through a tool's input
  schema. It defaults to the value of `param`, so `"tool": false` beside
  `"param": true` is the only value ever written: callers may set the value,
  an agent may not (safety switches, write or delete gates, whitelists,
  budgets). `"tool": true` without `"param": true` is a load error.
  `interfaces()` tells each exposed parameter's `tool` flag.

---

## `stateKeyRule`: the identity of a store node's stored scan state

A store node (S3 and S3-compatible stores, Azure Blob Storage) keys its delta
state, and the authority of every object URL it makes, by an endpoint key. A
node that keeps an endpoint key from before it keyed by its connection holds it
as a pin in its hidden `stateKey` setting, `{"key": template, "store":
[patterns]}`: with it the node neither scans its store in full again nor makes
new object URLs. The services file says how such a key is made, in its
top-level `stateKeyRule` (Azure Blob Storage's, and the S3 one's
`storeWhenEmpty`):

```jsonc
"stateKeyRule": {
    "requires": ["parameters.accountName"],                                   // optional: no key without these
    "key": "{parameters.accountName}/{parameters.endpointSuffix|blob.core.windows.net}",
    "store": "{parameters.accountName}.{parameters.endpointSuffix|blob.core.windows.net}"
}
// S3: "storeWhenEmpty": [".amazonaws.com", ".amazonaws.com.cn"], the store when "store" fills to nothing
```

In a template, `{path}` and `{path|default}` read the node's settings at
`path` (the default when the setting is absent), and `{=field}` names a plain
(not `"secret": true`) field of the node's connection type, which the server
fills at a run; S3's `accessKeyId` is the only one allowed. The key then holds
the run's connection's value, so an S3 pin keeps the old key only while the
connection holds the access key ID the old key was made with; another ID gives
another key, and one full scan. At each run the
server takes a pin only when it is exactly one the rule makes: the pin's key
is read back through `key`, and the rule over the values read must give that
very key and those very store patterns, so a pin of an author's own making
(another store's key, wider store patterns) gives no key, and a log line says
so. A pin with no `store` takes
the store the rule makes from its key, only when every way the key reads back
through `key` makes the same store and the search ends within its bound; a key
that reads back two ways (an Azure suffix ending in `/`) takes none, and gives
no key. The pin then holds only while the run's
connection is for the pin's store: its host, a port other than 80 or 443, and a
base path; a `.suffix` pattern holds for a host under that domain, and on AWS's
own domains only for an S3 service endpoint. Otherwise the node keys by its
connection and scans its store in full once.

The engine never reads the rule; the server reads it through
`engLib.getServiceDefinition(type)` (`ai.modules.task.state_key`), and the bulk
catalog payload does not carry it. A node that declares the `sync` capability
may not carry one: the engine opens the key store every caller shares for sync
endpoints, and a pin names an entry of it. The CI check (`test_state_key`'s
`_state_key_rule_problems`) refuses a malformed rule, and
`testdata/contracts/state_key_pins.json` holds the shipped stores' pins with the
store and key each gives. Do not add a rule to a new node: a new node keys by
its connection from the start.

## `legacy`: no longer read

A node that shipped before `propertyDefinitions`/`properties` may still carry a
`legacy` object: the data a server once used to rewrite a `.pipe` saved against
the old `preconfig`/`fields` format. The server no longer converts with it.
One thing still reads part of it until the blocks are gone: the engine's
definition loader normalizes the `when` conditions of its `dropped` entries
when it loads a node (`services.cpp`). The model sync tool
(`tools/sync_models`) no longer reads one at all. A pipeline now
names its format in its root `schema` member (`"schema": 2`), and the server
refuses one without it at validate, start and publish, so no old-format
pipeline is rewritten. The blocks are being removed from the services files; do
not add one to a node, and do not edit one.

## `credentials`: the node's connection type, and every place a type is pinned

A node's own settings never hold a secret: no API key, token, password,
private key, passphrase, webhook URL that is itself the secret, sign-in grant,
or connection string with a login in it. A node that needs one declares a
connection type in its `credentials` block, and the secret (with the fields
that go with it: a host, a port, a user) is a field of that type's form:

```jsonc
"credentials": {
	"type": "anthropic",
	"label": "Anthropic",
	"description": "The Anthropic API, with an API key.",
	"properties": ["llm_anthropic.apikey"],
	"scopes": [{ "field": "model" }]
}
```

- **`type`** names the connection type; **`properties`** are its fields, as
  any service's properties are written; **`label`** is what people see, and the
  type's **standard name** is made from it (characters other than letters,
  digits, space, `-`, `_` and `.` become spaces: `SharePoint (app)` gives
  `SharePoint app`). Optional: **`description`**, **`credentialModes`**
  ([below](#credentialmode-a-connection-that-signs-in-more-than-one-way)),
  **`when`** ([below](#credentialswhen-one-auth-mode-on-a-connection)) and
  **`scopes`** ([below](#credentialsscopes-what-a-connection-may-narrow)). Any
  other member is refused when the service loads.
- **A form's fields** are its top-level fields and, when the connection can sign
  in more than one way, the fields of each credential mode under its one
  `credentialMode` selector
  ([below](#credentialmode-a-connection-that-signs-in-more-than-one-way)). A
  form holds no group, and no other selector whose branches hold fields: the
  node and the server read a connection's fields in those two places only.
- **The pipeline names the connection.** A node that takes a connection holds
  its name at the root of its config, `"connection": "<name>"`, by convention
  first. `connection` is no property of the node: a services file that declares
  a root setting or group named `connection`, or a root selector choice named
  `connection` that has properties, is refused when it loads. No parameter can
  target it. A `connection` key on a node that takes none (no block, or a `when`
  that does not hold) is refused as an unknown key at validate and start.
- **The node reads the connection in code.** In `beginGlobal`, call
  `self.server.credentials('<type>')` and build the client from what it
  returns; the server has already found the connection by the name the
  pipeline gives, for whoever runs it:

  ```python
  creds = self.server.credentials('anthropic')
  self.client = Anthropic(api_key=creds.fields['apikey'])
  ```

  The returned `Credential` (`rocketlib.credentials`) is read-only: `fields`
  (by short name), `type`, `scopes` (what the connection allows, by setting),
  `name` (the connection's name) and `level` (`user`, `team` or `org`).
  `allows(setting, value)`, `require(setting, value)` and `only(setting)`
  check a use (below). A refused fetch raises `CredentialRefused` with the
  server's sentence and a `code`. Unit tests use
  `rocketlib.testing.credentials.StandInServer(grants, scopes=None, names=None)`.
- **A node whose other mode needs no secret at all** (a database with
  authentication off, a request with no auth) keeps a selector with that mode
  and a connection mode, and its block's `when` names the connection mode. A
  connection with two ways in that both need a secret (a personal token or an
  app's key) states which in its form's `credentialMode` selector, and the node
  reads the mode the connection holds
  ([below](#credentialmode-a-connection-that-signs-in-more-than-one-way)).
- A pipeline that stores a value in a setting the node does not declare (a
  key field, for instance) is refused at validate, start and publish, naming
  the setting.

The node declares the type's form itself, in the same block. Every node that
names the same type declares the same form: the same fields, defined the same
and listed in the same order, the same credential modes with the same fields in
each, and the same label and description. Put a definition several nodes share
in a `core/services.common.*.json` file. Which modes a node takes
(`credentialModes`) is the node's own, like its `scopes`, and is not compared.
Nothing is merged: the engine refuses two forms of one type that
differ in any of these, naming both nodes and how they differ. Write the label
and description out in each form: a form without a label takes its node's
title, which differs between nodes. Two such forms among the folders the
engine walks stop the engine's start, and with it the server's: the message
names both folders. An operator removes or corrects the folder the message
names (an unmarked folder left in `nodes/` by an install included). A node the
server does not carry (one it knows from the node rail) is held to the form of
the server's own nodes of its type: one whose form differs is refused, and only
that node is unavailable. A field's short name is what the node reads from the
fields it is handed. The type is pinned in several tests, and a change that
misses one fails the gate. Change a type, or convert a node onto a new one, in
one pass over:

1. The node's own `"credentials"` block, and every other node's block that names
   the same type. A type exists only while some node declares its form.
2. `packages/ai/tests/ai/credentials/credential_types.json`: the engine-resolved
   snapshot (sorted keys, fields expanded; a type still in the shared file that
   lists regions gets an engine-added `region` field after its own fields);
   `packages/ai/tests/rocketlib/test_credential_types.py` compares it with the
   engine.
3. `packages/ai/tests/ai/credentials/test_credential_types.py`: the forms as the
   server reads them: fields, secret and required fields, credential modes and
   each mode's fields, the trim, and whether the type has scopes.
4. `packages/server/engine-lib/test/store/tests/services.cpp`: the engine's
   credential-type sections (a type answers its form's members only, merged
   forms and their credential modes, a form's own rules, a shared type's
   regions, a call's custom service). This is C++: the gate rebuilds
   compile-tests for it.
5. `tools/sync_models/src/sync_models.config.json` and
   `tools/sync_models/test/test_new_providers.py`: a node on a connection takes
   no `apikey` or endpoint from `extra_profile_fields`.
6. The node's own side: its `services.json` (`credentials`, `test.connection`,
   `legacy`, no `env` on any field), `nodes/test/framework/pipeline.py`
   (its mock key goes), `nodes/test/test_c26_*_params.py` (no stored key),
   `examples/*.pipe` and `docs/agents/context/ROCKETRIDE_PIPELINES.md` (no key
   or endpoint in a shown config). A test that borrows a shipped node for the
   secret it holds (`grep -rn '"provider": "<node>"'` over the engine's and
   `packages/ai`'s tests) needs another holder once the node converts: the
   engine's `pipeline_config.cpp` uses a fixture service of its own for this.
7. A node whose `credentials` carries a [`when`](#credentialswhen-one-auth-mode-on-a-connection):
   its `services.json` pins each key the `when` names (a root setting, an enum
   listing every text), and its tests cover a pipe in each mode (the
   connection mode asks for a connection, every other mode runs with none);
   `services.cpp` (item 4) holds the engine's shape check of `when`
   (`checkWhen`); and
   `packages/ai/tests/ai/modules/mcp/test_credentials_real_definitions.py`
   walks every shipped services file and fails on a `when` the server would
   refuse.

A field that holds the connection's own CA (the PEM certificate its server's
chain ends in, such as `caCertificate` or `sslrootcert`) carries
`"role": "ca"` beside its `"format": "textarea"`. The server finds a
type's CA fields by that marker, not by name: when a connection is saved it
refuses a CA field over 64 KB, or one that is not PEM that loads, naming the
field; the connection helpers in `ai.common.utils.outbound` refuse one over
64 KB again when a client is built from a row saved before the check. A
provider's public bundle (Amazon RDS's global one is about 170 KB) is the
operator's `RR_OUTBOUND_CA_FILE`, not a connection's field. The forms lint's
`ca-role` rule fails a `caCertificate` or `sslrootcert` field without the
marker, a marker on anything but a plain text field, and any other role.

**`"sending": false`: a field that does not decide where the key goes.** Every
plain (not `"secret": true`) field of a connection's form is a _sending field_
unless it says otherwise: the node reads every field beside the key, so any of
them may decide where the key is sent (a URL, a host, a region, an account).
An update that changes a sending field of a connection that holds a key must
carry the key again, so a connection's key goes only where it was entered for;
one that does not is refused, and the form asks for the key. A connection that
holds no key (a keyless Qdrant or Ollama server) has none to move, and its
sending fields change freely. A field that decides nothing of that
declares `"sending": false`, and changing it needs no key:

```jsonc
"postgres.mayWrite": { "type": "boolean", "title": "May write", "default": true, "sending": false }
```

- Only the literal `false` is read (`credential_types.sending_fields`). The
  member has no effect on a secret field, which is the key itself, or on the
  `credentialMode` selector, which is never a sending field: a change of mode
  compares the connection in its old mode with the new fields in theirs.
- Declare it only for a field that cannot move the key or weaken how it
  travels: a flag the node reads (`mayWrite`), a header name or a user name
  sent to the same server, a project the same key works in. A URL, a host, a
  port, a region, a TLS switch or a CA is always a sending field, an `http` or
  `https` scheme included: changing `https://` to `http://` on a URL field
  asks for the key again.
- A field of another credential mode than the connection's, its default
  included, is no place its key goes and is not compared.
- All of this is for an enabled connection. The server opens no secret of a
  connection that is not active, so it cannot tell what key it holds: an update
  of its fields alone is refused whatever field it changes, a `"sending":
  false` one included, until the connection is enabled. An update that carries
  the key (`secretFields`, with `destination`) is taken as on an enabled one.

## `credentialMode`: a connection that signs in more than one way

A connection that can sign in more than one way (a personal access token, or a
GitHub App's ID and private key) states which in one selector among its form's
fields, named `credentialMode`. Its value is the connection's credential mode,
which the connection stores; nothing infers it from which fields are filled.
Each branch of the selector holds the fields of that mode alone, and the fields
every mode shares stay at the top level beside it:

```jsonc
"propertyDefinitions": {
	"github.credentialMode": {
		"name": "credentialMode", "type": "string", "title": "Sign in with", "default": "pat",
		"enum": {
			"pat": { "title": "Personal access token", "properties": ["github.pat"] },
			"app": { "title": "GitHub App", "properties": ["github.appId", "github.privateKey", "github.installationId"] }
		}
	}
},
"credentials": {
	"type": "github",
	"label": "GitHub",
	"description": "The GitHub API, with a personal access token or a GitHub App.",
	"properties": ["github.apiUrl", "github.credentialMode"]
}
```

The selector is written as any [enum with property sets](#property-notations).
When the service loads, the engine refuses:

- a selector whose branches hold fields that is not named `credentialMode`, and
  a field named `credentialMode` that is not such a selector, so a form has one
  at most;
- a group anywhere in the form, and inside a mode anything but plain fields (an
  array field is a plain field; a group, or a selector whose branches hold
  fields, is not);
- a mode's own field with the short name of a top-level field, and a mode with
  the name of one: the node reads them all by short name.

A property listed identically in every branch is resolved once beside the
selector and is a top-level field. Write such a field at the top level instead.
`oneOf`, which named groups of fields a connection held one of, no longer
exists: the engine refuses it as an unknown member of the block.

**Stored keys.** A top-level field is stored under its name (`apiUrl`), a
mode's own field under `<mode>.<field>` (`app.privateKey`), and the mode under
`credentialMode`. A connection created through the server or the shell holds
them so. The server refuses a save that states no mode, lacks a field its mode
requires, or holds a field of another mode; `"required": true` on a mode's
field means required in that mode only.

**What the node reads.** `self.server.credentials('<type>')` hands the node
flat fields by short name: `credentialMode`, the top-level fields and the
chosen mode's own fields (`creds.fields['privateKey']`), never another mode's.
There is no other call: the node reads the mode and branches on it.

```python
creds = self.server.credentials('github')
if creds.fields.get('credentialMode') == 'app':
    client = github_app(creds.fields['appId'], creds.fields['privateKey'])
else:
    client = github_token(creds.fields['pat'])
```

**Sign-in.** A connection is a sign-in when its credential mode holds a field of
`"type": "oauth2"`. Name that field `grant`, so the node reads
`creds.fields['grant']`. For Google and Microsoft it lives in the `user` mode
(stored as `user.grant`); a connection of the same type in another mode (a
service account's key) is no sign-in.

**`credentialModes`: the modes a node takes.** A node that takes only some of
its type's modes lists them in its `credentials` block, beside `scopes`,
`matches`, `when` and `needs`:

```jsonc
"credentials": { "type": "google", ..., "credentialModes": ["user", "serviceAccount"] }
```

It is a non-empty list of the type's mode names, each once; left out, the node
takes every mode. It is the node's own member, not part of the form, so nodes
of one type may list different modes while they declare the identical form.
The engine checks its shape when the service loads; the server checks that
each name is a mode of the type, and refuses a connection in a mode the node
does not list at validate, at start and when the node fetches the credential.
A connection that states none of its type's modes (one saved before the type
had modes) is refused for every node of the type, whether or not the node lists
`credentialModes`: its owner saves it again with one.

The forms lint (`scripts/lint-node-forms.py`) holds every form to these rules
before a build does: `credential-mode`, `group`, `mode-field`, `mode-shadow`
and `credential-modes`, and a `oneOf` under `block-member`. Its `secret` and
`ca-role` rules read a mode's fields as they read the top-level ones.

## `credentials.when`: one auth mode on a connection

A node's `credentials` block may carry `when`, which makes the declaration
apply only to a node whose **resolved** config (its defaults with the
`.pipe`'s values) holds, for every listed key, one of that key's values. It
converts one auth mode of a node onto a connection while its other modes
keep working with none:

```jsonc
"credentials": {
  "type": "http",
  "label": "HTTP API",
  "properties": ["http_request.apiUrl", "http_request.credentialMode", "http_request.apiHeaders"],
  "when": { "authType": ["connection"] }
}
```

(`tool_http_request`, shortened: with `authType` `none` the caller supplies
auth per request and the node takes no connection.)

- **Keys** are ROOT settings of the node (a leaf at the top of its
  `properties`, not in a group or a selector's branch), and never a
  parameter (`"param": true`): the decision is made at validate and start
  from the node's config, and a call's value would switch modes after the
  connection was decided. **Values** are compared for equality, nothing
  else: no expressions, no nesting.
- **`null`** in a list means the key is absent or empty once resolved:
  missing, `null`, `""`, whitespace only, `[]` or `{}`. Whitespace counts as
  empty because the resolver keeps a string as stored (only a credential
  type's secret is trimmed) and a node reads whitespace as no value. It may
  sit beside texts: `["x", null]` holds for `"x"` or for an empty key.
- **A written value** is what the server decides on: nothing fills a
  `${...}` placeholder.
- **A config that does not resolve** (a pipe being edited) is read as
  stored: each key's root value, else the schema default; a key the schema
  declares with no default and the config does not set is empty, as the
  resolver reads it. Only a key no schema declares and the config does not
  hold cannot be determined, and such a key never rules the node out: the
  declaration applies unless another key's known value does, so a node that
  may need a connection is asked for one (fail closed).

Well formed: `when` is a non-empty object; each key a non-empty name of a
root setting that is no parameter; each value a non-empty list of distinct entries, each a
non-empty text or `null`; for a setting with an `enum`, every text is one of
its values; a setting that never holds text (a boolean, number, integer,
array or object) and a secret setting list only `null`. The engine checks the
shape at load (`services.cpp`, `checkWhen`); the server checks the keys and
values against the node's schema (`task_credentials.read_when`) when the
catalog and the node store load (each bad declaration logged), and refuses a
bad one where any bad `credentials` block is refused.

When the declaration does not apply, the node is exactly a node whose service
declares no credential: it takes no connection and names none (a
`connection` key is refused), validation lists no entry for it, nothing is
refused at start, it is not in the version's record of what it uses, and its
`self.server.credentials(type)` call is refused (`credential.get:
not_declared: the node does not declare this credential type`). One function
decides (`task_credentials.node_credential`). The service answer a client
reads (`getService`, the services list, the catalog) carries the block's
`when`, so the canvas decides the same way without a round trip.

A node that uses `when` is pinned with the rest of its type: item 7 of the
[checklist](#credentials-the-nodes-connection-type-and-every-place-a-type-is-pinned).

## `credentials.scopes`: what a connection may narrow

A node's author says which of the node's own root settings a connection may
narrow. `services.json`:

```jsonc
"scopes": [{ "field": "model" }]
```

Each entry is `{ "field": "<root setting>" }`, with two optional members:
`"segment": true` (the value goes into a URL as one path segment) and
`"title"`, the name the connection screen gives the setting. A title is for a
type that serves several products, whose settings would otherwise all read the
same (`"title": "Gmail access"` beside `"Google Drive access"`, where each
node's own form says "Access level"); without one the setting's own title is
used. A title must hold text that is not all whitespace: to use the setting's
own title, leave `title` out (`""` or `" "` is refused, not read as absent). A
string entry (`"write"`), any other member (`perCall`, `map`), a `title` that
is not text or is blank, a field that is no setting of the node, or a field
named twice is refused when the service loads. The setting
may be a parameter: a caller may pass a value with each request. The block
holds no allowed values. They are held in the connection, by setting name. A
connection in the keyring:

```json
{ "scopes": { "model": ["claude-haiku-5-5", "claude-sonnet-5-5"] } }
```

How the node declares the setting decides what a connection stores for it:

| The setting is | Kind | The connection stores |
|---|---|---|
| an enum, a selector, or an array of enum | `choice` | `"*"` (every choice, including ones added later) or a list of the choices' values |
| a number with `minimum` and `maximum` | `number` | `{ "min": n, "max": m }` inside the declared range |
| text, or an array of text | `text` | a list of values; one holding `*`, `?`, `[` or `]` is a pattern (`logs-*`) |

A setting absent from the connection's map allows nothing. A new connection
starts allowing everything: `"*"` for each choice setting, the whole declared
range for a number, and `["*"]` for each text setting (every value the
setting's text rule keeps; on a `"segment": true` setting, every name without
`/`). Where one type serves several services (an OpenAI key serves chat,
embedding, vision and speech nodes), `types()` answers each choice setting
with the union of the choices every service declares, each tagged with its
service. The connection screen draws the allowed part from this declaration,
and the node screen offers only what the selected connection allows.

**The node checks every use.** The server checks the value the pipeline stores
at start and in validation, but a caller may pass another one with a request,
so the node checks each value it is about to use, through the one shared
comparison (`ai.common.scopes.allows`):

```python
creds = self.server.credentials('anthropic')
creds.require('model', model)  # raises CredentialRefused, code 'not_allowed'
```

`require` refuses with `<connection name> (<whose>) does not allow <value>`;
`allows(setting, value)` answers without raising; a list value (an array
setting) is allowed when every member is. A node that stores no value for a
narrowed setting, and has no declared default for it, uses
`creds.only(setting)`: the one value the connection allows when it allows
exactly one exact value, else `None`. The start refuses such a node
`not_allowed` only when the connection allows nothing for the setting; when it
allows several, the start passes and validation warns that each call must name
a value, so the node must check the value a call names (`require`) and refuse a
call that names none before it uses the setting. A setting with a declared
default and no stored value is not checked at start: the node checks the value
it actually uses, on each use. Only a stored value is judged at start. The model nodes check in their shared base class,
`ai.common.chat.ChatBase`. The node test framework starts every node that
declares a scoped setting on a connection that allows one value, asks for
another, and fails the node if it is not refused.

**May write.** Whether a database connection may be used to write is no
scope. The PostgreSQL, MySQL and MariaDB forms carry a plain boolean field
`mayWrite` ("May write", true for a new connection: one that must only read
sets it to false). A connection that holds a
read-only login (`readUser`, `readPassword`) hands it always, and its main
login (`user`, `password`) only when `mayWrite` is true. A connection with no
read-only login hands its main login whatever `mayWrite` says, to read with:
the node checks `mayWrite` before every write.

## Full example

`nodes/src/nodes/tool_oura/services.json` is a small complete example:
metadata + a local `propertyDefinitions` block holding only its connection's
field (the access token, `"secret": true`, which only the `credentials` block
lists) + a `properties` list with no setting of its own + the `credentials`
block of its Oura connection.

`nodes/src/nodes/store_qdrant/services.json` is the larger one: `lanes` +
local `propertyDefinitions` that alias global `vector.*` properties under
node-specific names + a `properties` list built around an
enum-with-property-sets profile selector.
