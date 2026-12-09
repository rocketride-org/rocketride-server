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
| `protocol`            |    ✓     | Endpoint protocol, e.g. `llm_openai://`. The part before `://` is the node type: one services file per type, in any letter case. A second file naming a type stops the engine's start, naming both files. |
| `classType`           |    ✓     | What the node is — free-form tags that drive catalog grouping and behavior. In use: `agent`, `audio`, `crewai`, `data`, `database`, `deepagent`, `embedding`, `graph`, `image`, `infrastructure`, `llm`, `memory`, `other`, `preprocessor`, `rerank`, `search`, `source`, `store`, `target`, `text`, `tool`, `video`. May be `[]`. |
| `capabilities`        |    ✓     | Engine behavior flags, validated against a fixed set: `security`, `filesystem`, `substream`, `network`, `datanet`, `sync`, `internal`, `catalog`, `nomonitor`, `noinclude`, `invoke`, `gpu`, `nosaas`, `focus`, `noremote`, `deprecated`, `experimental`, `debug`. An unknown value is a load error. |
| `register`            |          | `filter`, `endpoint`, or omitted. Registers a factory of that type.      |
| `sourceKind`          |          | Sources only: how work reaches the source. `request` (every unit of work arrives as a caller's request: webhook, chat, dropper, tools, Pipeline Tool), `listener` (it listens on an outside channel for as long as it runs: Telegram, Discord) or `scan` (it reads a store on its own: S3, Azure, SharePoint, the file system). A source that declares none is a `scan`. Any other value is a load error. It reaches clients in the services catalog. |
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
| `legacy`              |          | Migration data for a node that existed before this format (see below). Never read by the engine, the resolver, the catalog or the UI; new nodes do not carry it. |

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
  `hidden`, `secret`, `readonly`, `required`. Standard constraints also apply:
  `minLength`/`maxLength` for strings, `minimum`/`maximum` and
  `exclusiveMinimum`/`exclusiveMaximum` for numbers, and `pattern` for strings.
- **`pattern` and `patternDescription`** — `pattern` is the form a string value
  must have, and it is enforced: the engine refuses a value its leaf's pattern
  refuses while the config resolves, and the node panel refuses it before the
  save. One text is read by two engines — Python here, ECMAScript with the `u`
  flag in the panel — so write it with neither inline flags nor `\s`, `\d` or
  `\w`, whose meanings differ between them (spell the characters out as a class
  instead), and anchor it with `^` and `$`: the check is a search, so an
  unanchored pattern also takes any value that merely contains an acceptable
  part. A test over every pattern every node ships holds all of this.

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
  an inline definition). `"type": "array"` is required.
- **`type: "constant"`** — a fixed, non-editable value baked into the schema
  (e.g. a discriminator field).
- **`type: "oauth2"`** — an OAuth login action; the UI drives the flow and
  supplies the resulting credentials. `"options"` may carry hints such as
  `scopes`.
- **`type: "upload"`** — a file upload; `"options": {"accept": "..."}`
  restricts the accepted file type.
- **`env`** — names the account variable that supplies the value, e.g.
  `"env": "ROCKETRIDE_OURA_TOKEN"`. Independent of `secret`: it is what lets
  an agent wire the node up without handling the value itself. Set it on the
  node's own definition (a shared one describes the field's shape, the
  variable is per-node): `{"base": "vector.apikey", "env": "ROCKETRIDE_QDRANT_APIKEY"}`.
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
so. A pin with no `store` (a key set from a `${ROCKETRIDE_*}` variable) takes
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

## `legacy`: converting pipelines written against the old format

A node that shipped before `propertyDefinitions`/`properties` carries one
`legacy` object so that a `.pipe` saved against the old `preconfig`/`fields`
format can be rewritten into the current storage shape. It is read by exactly
one consumer, the server-side pipeline converter (`ai.modules.task.task_convert`),
which runs at validate, start and publish and reads it through
`engLib.getServiceDefinition(type)` (the raw definition). The bulk catalog
payload (`getServiceDefinitions`, what clients receive) copies display members
only and does not carry it.

```json
"legacy": {
    "selector": "profile",                   // the stored selector key of the old format
    "default": "sentence",                   // the old preconfig.default
    "profiles": { "...": "verbatim" },       // the old preconfig.profiles, unchanged
    "dropped": ["provider", "mode"],         // old keys the new schema has no leaf for
    "renamed": { "store_mode": { "to": "mode", "values": { "true": "vstore", "false": "index" } } },
    "credential": { "userToken": "user.userAuth" },
    "profileMap": { "ci_tiny": "manual" },
    "selectedBy": { "max_context_tokens": "manual" },
    "keepEmpty": ["separator"]
}
```

`selector`, `default`, `profiles` and `dropped` are not generated by anything:
the blocks a node ships are the blocks it has. `renamed`,
`credential`, `profileMap`, `selectedBy` and `keepEmpty` were hand-verified
(six, ten, two, one and one nodes respectively). `selectedBy` names, for an old key
the old node read under every profile, the one branch of the primary selector
that reads it now: an old pipe that set its own value for the key (one other
than its profile's) converts to that branch, so the value still takes effect
rather than being filed under a branch the pipe does not select. The CI check
(`test_task_convert`'s `_selected_by_rule_problems`) refuses an entry whose
branch is not the only place the schema reads the key. `keepEmpty` names the
settings (by short name) on which an empty string the old node received is
kept as `''` after conversion, in a branch that takes effect, rather than
omitted: the old merge kept a stored empty string over the default, so the
old node ran on it, and where the new default is not empty, omitting it would
run that default instead (the LangChain splitter's `separator`, whose empty
value means LangChain's own). Anywhere else an empty string is omitted. The CI
check (`_keep_empty_rule_problems`) refuses an entry that is not a setting of
the schema, or one that takes no empty string over its default (not a
free-text string with a non-empty default and no choices, pattern, minimum
length or requirement). Do not add a `legacy` block to a new node, and do not
edit `profiles`: it describes the old world, which does not change. The block
and the converter are removed together once no old-format pipeline remains.

A converted node's `legacy` block also says what happens to a pipe saved with
its old key and endpoint: `dropped` drops the key (with the usual warning on a
current-shaped config; an old profile-shaped config converts whole and its
dropped keys go silently), `warn` names a stored endpoint or region so the
person picks a connection for it, and `refuse` turns away a pipe saved against an endpoint the node no longer
reaches (`in`, `notIn`, or `hostNotUnder` for a provider whose deployments each
have a host of their own). A refuse rule's `absent` names what the old node ran
on when the key was not stored (its default, never written): a pipe that shows
it was saved before the conversion (an old shape, or a dropped key still held)
and stores no value is judged as holding that one. To tell a profile-shaped pipe
that its key was dropped, give the key a warn rule marked `"secret": true`: its
fixed message (no `{value}`, which a secret rule may not name) is given once to
any config, current or old, whose key holds a value, and names nothing of it.
Like every warn rule it reads only the blocks that take effect: a key held in a
profile the pipe does not select is removed with the converter's own warning,
which names the keys it removed from such blocks, not with this notice.

A `dropped` entry is a key, dropped always, or an object that drops its key
only where a condition holds:

```jsonc
"dropped": ["serverbase", { "key": "token", "when": { "credentialMap": [null] } }]
```

The `when` has the grammar of [`credentials.when`](#credentialswhen-one-auth-mode-on-a-connection)
(root settings that are no parameter, a list of texts or `null` each) and is
decided by the same function. A current pipe is judged on its config as
stored; an old pipe on its config as the old node read it (the profile's
values overlaid by the profile block and the top-level keys), since an old
pipe holds its values in a profile block, not at the root; a `when` on the
legacy selector key reads the profile the old pipe selects. Where the `when`
holds, the key goes at the root and from the blocks that take effect (the
selected profile's or branch's, a root selector's default branch a current
config does not store), never from the block of a mode the config does not
select, which keeps its settings for a switch back; and a `warn` rule on it
gives its notice. A `secureParameters` block is
never read: the conversion removes one, unopened, before anything reads the
config. Where the `when` is false, the key is a
setting like any other: it is placed and kept, it is no sign of the old
format, and no notice names it. So
the key must still be a setting of the schema (a plain entry's key usually is
not); the CI check (`test_task_convert`'s `_dropped_entry_problems`) refuses
a conditional entry whose key the schema does not take, or whose `when` is
malformed. Example, tool_github: a PAT pipe with a credential map keeps its
token as before; one without a map loses it, with its secret notice.

## `credentials`: the node's connection type, and every place a type is pinned

`"credentials": { "type": "<type>" }` makes the node hold no key in its
config: in `beginGlobal` it reads the fields of the connection the caller's
levels chose with the credential call (`self.server.credentials(type)`) and
builds its own client. The node declares the type's form itself, in the same
block: `"properties"` (the fields its connection holds, as any service's
properties are written), and optionally `"label"`, `"description"` and
`"oneOf"`. Every node that names the same type declares the same form: the
same fields, defined the same and listed in the same order, and the same
label, description and `"oneOf"` groups. Nothing is merged: the engine refuses
two forms of one type that differ in any of these, naming both nodes and how
they differ. Write the label and description out in each form: a form without
a label takes its node's title, which differs between nodes. Two such forms
among the folders the engine walks stop the engine's start, and with it the
server's: the message names both folders. This is wider than before: a folder
on disk declaring a shipped type with no label, with one more field, or with
its fields in another order used to be merged into the type, and now stops the
start. An operator removes or corrects the folder the message names (an
unmarked folder an earlier install left in `nodes/` included). A node the server
does not carry (one the node index serves) is held to the form of the server's
own nodes of its type: one whose form differs is refused, and only that node
is unavailable. A
field's short name is what the node reads from the fields it is handed. The
type is pinned in several tests, and a change that misses one fails the gate.
Change a type, or convert a node onto a new one, in one pass over:

1. The node's own `"credentials"` block, and every other node's block that names
   the same type. A type exists only while some node declares its form.
2. `packages/ai/tests/ai/egress/credential_types.json`: the engine-resolved
   snapshot (sorted keys, fields expanded; a type still in the shared file that
   lists regions gets an engine-added `region` field after its own fields);
   `packages/ai/tests/rocketlib/test_credential_types.py` compares it with the
   engine.
3. `packages/ai/tests/ai/egress/test_credential_types.py`: the forms as the
   server reads them: fields, secret and required fields, `oneOf` groups, the
   trim, and whether the type has scopes.
4. `packages/server/engine-lib/test/store/tests/services.cpp`: the engine's
   credential-type sections (a type answers its form's members only, merged
   forms and their `oneOf` groups, a form's own rules, a shared type's regions,
   a call's custom service). This is C++: the gate rebuilds compile-tests for
   it.
5. `tools/sync_models/src/sync_models.config.json` and
   `tools/sync_models/test/test_new_providers.py`: a node on a connection takes
   no `apikey` or endpoint from `extra_profile_fields`.
6. The node's own side: its `services.json` (`credentials`, `test.connection`,
   `legacy`, no `env` on a moved field), `nodes/test/framework/pipeline.py`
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

## `credentials.when`: one auth mode on a connection

A node's `credentials` block may carry `when`, which makes the declaration
apply only to a node whose **resolved** config (its defaults with the
`.pipe`'s values) holds, for every listed key, one of that key's values. It
converts one auth mode of a node onto a connection while its other modes
keep working with none:

```jsonc
"credentials": {
  "type": "github",
  "when": { "authType": ["pat"], "credentialMap": [null] }
}
```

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
- **A `${ROCKETRIDE_X}` reference** is kept unexpanded when the server
  decides, and it is a set value like any other, compared as its text: it is
  never empty, so `null` does not hold for it, and no enum value is it. A
  Slack pipe whose `webhookUrl` is `${ROCKETRIDE_SLACK_WEBHOOK_URL}` is in
  webhook mode, so `{"webhookUrl": [null]}` does not apply to it.
- **A secret setting** (`"secret": true`): a `when` lists only `[null]` for
  it (whether it is set); its text is never compared. It is set only by a
  value in the config's tree. A `secureParameters` block an earlier version
  sealed is never read: the conversion removes it unopened, so a
  setting that lived only in it is empty, and a node whose mode it chose (a
  Slack pipe saved with its webhook URL) needs its connection until the
  setting is entered again.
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
declares no credential: no connection is asked, nothing is refused at
validate or start, it is not in the run's requirements or in Settings ›
Agent Connections, and its `self.server.credentials(type)` call is refused
(`credential.get: not_declared: the node does not declare this credential
type`). One
function decides (`task_credentials.node_credential`); the shell asks the
server, never the services file.

A node that uses `when` is pinned with the rest of its type: item 9 of the
[checklist](#credentials-the-nodes-connection-type-and-every-place-a-type-is-pinned).

## Full example

`nodes/src/nodes/tool_oura/services.json` is a small complete example:
metadata + a local `propertyDefinitions` block + a flat `properties` list,
including a `secret` field wired to an account variable through `env`.

`nodes/src/nodes/store_qdrant/services.json` is the larger one: `lanes` +
local `propertyDefinitions` that alias global `vector.*` properties under
node-specific names + a `properties` list built around an
enum-with-property-sets profile selector.
