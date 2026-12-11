# tool_filesystem

One node directory providing three RocketRide services — an agent file tool, a pipeline sink, and a pipeline source — all working in the node storage folder (`.node-storage`) of the RocketRide file store.

## What it does

All three services operate on RocketRide file storage — the store used by the
platform and its client SDK `fs_*` methods — inside one reserved folder of it,
`.node-storage`. All paths are plain and relative to that folder, and nothing outside
it is reachable: not your projects, not your agents, not the rest of your files. Whose
`.node-storage` it is the server decides for every request, from its own records,
never from anything the engine or the node says, so no account configuration is
needed on any of the three services:

- a call with a caller (an agent's tool call, a webhook, a chat) works in the
  `.node-storage` folder of the **caller's own files**, whichever rung answered it: two
  people calling one team deployment each have their own;
- a run with no caller (the File Store Source's scan) works in the `.node-storage`
  folder of the **rung it was started from**: your own for your run, the team's for a
  team deployment, the organization's for an org deployment.

The folder is shared by every node of every pipeline that reaches it, like one database
shared by many tables: the memory nodes keep a file there, `tool_gcs` its downloads, and
a node names what it writes after itself. Files written here are visible in the file
browser under `.node-storage` and vice versa.

Three services share this node's code:

| Service | Protocol | Role |
|---|---|---|
| **File System** | `tool_filesystem://` | agent tool — read/write/delete/list/mkdir/stat |
| **File Store** | `filestore://` | pipeline sink — persist lane data to the store |
| **File Store Source** | `filestore_source://` | pipeline source — stream stored files into a pipeline |

Choose **File System** when an agent must read or produce files that should remain
available in the node storage folder. Choose **File Store** when a pipeline needs to
persist lane data there, and **File Store Source** when stored files should feed a
pipeline — it is a finite source: the task completes once the configured path has been
fully scanned, not a long-running server.

## Lanes

File Store (`filestore://`), the pipeline sink:

| Lane in | Lane out | Description |
| --- | --- | --- |
| `documents` | `json` | Persist each document's `page_content` (parsed text, always `.txt`); emit one reference per document. |
| `text` | `json` | Persist as Markdown (`.md`); emit a reference. |
| `table` | `json` | Persist the table as Markdown (`.md`); emit a reference. |
| `image` | `json` | Stream chunks to the store, commit on end; emit a reference. |
| `audio` | `json` | Stream chunks to the store, commit on end; emit a reference. |
| `video` | `json` | Stream chunks to the store, commit on end; emit a reference. |

File Store Source (`filestore_source://`), the pipeline source:

| Lane in | Lane out | Description |
| --- | --- | --- |
| `_source` | `tags` | Read each scanned file in full and send it as a raw object for a downstream parser. |

## As a tool

The File System service exposes the node storage folder to an agent as a set of
callable tools, namespaced by the node id (an agent sees `tool_filesystem_1.read_file`).
The agent's paths are relative to the folder, so it also sees what other nodes keep
there (a `tool_gcs` download at `tool_gcs/...`); a **Path Whitelist** narrows what it
may touch. A call the server cannot tie to a control, or whose scope it refuses, is
refused when the tool runs: the agent gets the server's reason as the tool's error,
and the tool list itself is unchanged.

Every operation is gated by a per-operation allow toggle. Read, write, list, mkdir, and
stat are **on by default**; **delete is off by default**. Tools whose toggle is disabled
are hidden from the agent at discovery time (`tool.query`), not just blocked at
invocation, and the allow-flag is re-checked at invocation as defence-in-depth.

| Tool | Description |
|---|---|
| `read_file` | Read a file and return its contents as a decoded string. Required: `path`. Optional: `encoding` (default `utf-8`), `maxBytes` (default 256 KB, max 4 MB). Returns `{path, content, size}`; files larger than `maxBytes` are rejected. |
| `list_directory` | List the immediate children of a directory. Optional: `path` (defaults to the folder root). Returns `{entries: [{name, type, size?, modified?}], count}`. |
| `stat_file` | Get metadata for a file or directory. Required: `path`. Returns `{exists, type?, size?, modified?}`. |
| `write_file` | Create or overwrite a file with text content. Required: `path`, `content`. Optional: `encoding` (default `utf-8`). Returns `{path, bytesWritten}`. |
| `create_directory` | Create a directory; intermediate segments are created as needed. Required: `path`. Returns `{path, created: true}`. |
| `delete_file` | Delete a file. Only available when `allowDelete` is enabled. Required: `path`. Returns `{path, deleted: true}`. |

## Configuration

Every setting below is the node's configuration, read once when the node starts, never
a parameter of one call: each widens what a call may do in the caller's node storage
folder, so a pipeline cannot hand it to its callers. A call that sends one as a
parameter is refused: remove it from the call to complete it. A toggle is on only when it is `true`, and one the stored configuration leaves unset
takes its default: Read, Write, List, Mkdir and Stat are on, Delete is off. A value the
node refuses (a whitelist pattern that is not a valid regular expression, a conflict
policy outside its choices, a URL expiry outside 1 to 3600) fails the node's start
with a message that names the setting.

### File System (`tool_filesystem://`)

Leave the allow toggles at their defaults unless the pipeline calls for less: disable
write access for read-only analysis agents, and enable `allowDelete` only when the
agent is trusted to delete files in the node storage folder, which every node of the
caller shares.

**Path Whitelist** (`pathWhitelist`): if non-empty, the relative path of **every**
operation must match at least one pattern. Patterns use `re.search` semantics — a
partial match anywhere in the path is enough, so a pattern like `secret` also matches
`notsecret/file.txt`. Anchor with `^` and `$` for a full-path match (e.g. `^docs/.*$`).
An invalid regex fails the node's start (skipping it would leave a whitelist that
allows more than the one written); a blank row is ignored. An empty `path` on `list_directory`
means the folder root and bypasses the whitelist check (an empty string can't match a
non-trivial regex). To keep an agent away from the files other nodes keep in the
folder, give it a folder of its own, such as `^work/`.

**Read size cap**: `read_file` accepts `maxBytes` (default **256 KB**, hard ceiling
**4 MB**). Files larger than the cap are **rejected with an error**, not truncated —
use a smaller `maxBytes` for sampling, or split the file. The cap exists because the
underlying store defaults to 100 MB per read, which could blow the agent's context
window or OOM the engine subprocess long before the LLM ever sees the result.

### File Store (`filestore://`)

**Where it writes**: **Target directory** (`targetDir`, default `output/`) + the
object's original name stem, with the lane's extension rule applied — e.g.
`output/report.txt` (nameless inputs fall back to the object id). When one object
emits several documents they also carry an index (`report_0.txt`, `report_1.txt`, …).
Each lane owns its extension rule, keyed to what the lane actually carries:
`text`/`table` carry markdown, so they always store `.md`; `documents` carries parsed
text (`page_content`), so it always stores `.txt` — a parsed `report.pdf` stores as
`report.txt`, keeping the extension truthful about the bytes; media derive it from the
stream's mime type, then the source extension, then `.bin`.

**When the file already exists** (`onConflict`, default `unique`): with `unique` the
sink appends `_1`, `_2`, …, giving up with an error after 100 attempts rather than
probing indefinitely. With `skip` it leaves the existing file alone, logs a warning,
and emits no reference for it. With `overwrite` it replaces the file — and skips the
existence probe entirely, which also saves a store round-trip per stream.
**`overwrite` can lose data**: filenames derive from the source object's *basename*,
so two inputs at `a/1.jpg` and `b/1.jpg` both resolve to the same target in a flat
`targetDir` and the second silently replaces the first — `unique` stays the default
for exactly that reason. A streamed write that is cut off part-way never leaves a
partial file behind: under `unique` and `skip` the sink deletes what it wrote; under
`overwrite` the stream goes to a `.part-<objectId>` sibling and only replaces the
target once complete, so an interrupted run leaves the existing file exactly as it
was. `skip` compares against an existing **file** — a directory sharing the name does
not by itself cause a skip.

**What it emits**: on the `json` lane, one `{path, url?}` object per persisted file —
`path` is the store-relative path; `url` is a time-limited signed download URL, only
present when **Emit download URL** (`emitUrl`) is on. Plain JSON, no Doc/chunkId
metadata. The signed URL is minted server-side via the store's `get_url` (no agent
`task.store` permission needed); **URL expiry (seconds)** (`urlExpiresIn`, default
3600, max 3600) sets its TTL.

**Guards**: the sink writes through its own **Path Whitelist** (`pathWhitelist`),
checked the same way as the File System tool's `write_file`. Every candidate path is
whitelist-checked *before* it is probed, so a path the whitelist would reject never
reveals whether files exist in the store. Media chunks stream straight to the store,
so memory stays bounded regardless of file size; the file is created only once the
first non-empty chunk arrives — an empty stream writes nothing.

### File Store Source (`filestore_source://`)

**Path** (`path`, required): file or folder to process, relative to the
`.node-storage` folder. If it resolves to a file, only that file is streamed; a folder
streams every file directly inside it, and with **Recursive** (`recursive`, default
off) subfolders are descended too (breadth-first). A `path` that doesn't exist there
fails the task. Put the files to process in the folder first: with the file browser
or the SDK's `fs_*` methods at `.node-storage/<path>` in your files (the team's or the
organization's files for a team or org deployment), or with the File Store sink.

The scan is work with no caller, so it reads the `.node-storage` folder of the rung the
run was started from, and the server answers it only on an engine that exactly one
control holds; a scan on an engine several controls share is refused with the server's
reason. Each file the scan reports is then read by the rendering call, in the same
folder.

The scan reports each file to the engine (name + size), which queues it and calls back
into the node to render it: the file is read in full and sent downstream as a raw
object for a parser node to interpret (the parser sniffs the file type from the
extension in the entry name). Because delivery rides the engine's scan/render
contract, per-object completed/failed accounting and the task exit code are handled by
the engine — a successful run ends with exit code 0. A file that cannot be read
(including one over the store's default 100 MB per-read cap) is **marked failed with a
warning**; the scan continues with the remaining files, and the failure is reflected
in the task's failed-object count.

## Notes

### Storage location

Files land under the configured storage backend (defaults to `~/.rocketlib/store/`).
For the default filesystem backend the absolute path is the `.node-storage` folder of
the scope the server resolved, plus the relative path:

```text
<store>/users/<userId>/files/.node-storage/<path>   # a caller's own (every call with a caller)
<store>/teams/<teamId>/files/.node-storage/<path>   # a team deployment's run with no caller
<store>/orgs/<orgId>/files/.node-storage/<path>     # an org deployment's run with no caller
```

The server picks the folder for every request from its own records of the call's
control and caller; nothing the engine or the node sends names it, and no
configuration is needed. A path may begin with a scope word to reach another scope's
folder that the caller has: `@team/<path>` the caller's default team, `@org/<path>` the
caller's organization, `@<team name>/<path>` a team the caller is a member of. Every
other root, `..` and every escape is refused.

### Folder layout

The folder is shared by every node of the caller, so each keeps to its own names:

```text
.node-storage/
  output/                  File Store sink: its default target directory
  <agent paths>            File System tool: what the agent writes (narrow it with the whitelist)
  tool_gcs/                Google Cloud Storage tool: its downloads
  memory_persistent/       Persistent Memory: its Redis namespace
  tool_laserdata_memory/   LaserData Memory: its namespace prefix
  skills/                  Skills tool: a skills folder, by convention
```

### Running the tests

```bash
pytest nodes/test/tool_filesystem/ -v
```

---

<!-- ROCKETRIDE:GENERATED:PARAMS START -->
<!-- Generated by nodes:docs-generate. Do not edit by hand. -->

## Schema

### File Store Source (`services.source.json`)

<<<<<<< Updated upstream
=======
| Field | Type | Description | Default |
|---|---|---|---|
| `Pipe.source.parameters` |  |  |  |
| `filesystem.path` | `string` | **Path**<br/>File or folder to process, relative to the account file store root. A folder processes every file directly inside it. | `""` |
| `filesystem.recursive` | `boolean` | **Recursive**<br/>When the path is a folder, also process all files in its subfolders. | `false` |

### File Store (`services.store.json`)

| Field | Type | Description | Default |
|---|---|---|---|
| `filesystem.emitUrl` | `boolean` | **Emit download URL**<br/>Also include a time-limited signed download URL in the emitted JSON reference. | `false` |
| `filesystem.onConflict` | `string` | **When the file already exists**<br/>What the sink does when the target path is already taken. 'Replace' is destructive in a way that is easy to miss: names come from the source object's BASENAME, so two inputs from different folders that share a filename resolve to the same target and the second silently replaces the first. Leave it on 'Write under a new name' unless you are deliberately re-running into the same directory. | `"unique"` |
| `filesystem.pathWhitelist` | `array` | **Path Whitelist**<br/>Regex patterns applied to the relative path of every write using re.search semantics: a partial match anywhere in the path is enough, so a pattern like 'secret' will also match 'notsecret/file.txt'. Anchor with ^ and $ if you need a full-path match (e.g. '^docs/.*$'). If non-empty, a path must match at least one pattern. If empty, all paths under the task's storage anchor are allowed. |  |
| `filesystem.targetDir` | `string` | **Target directory**<br/>Base directory (relative to the account file store root) that lane-written files are placed under. | `"output/"` |
| `filesystem.urlExpiresIn` | `integer` | **URL expiry (seconds)**<br/>TTL for the signed URL when 'Emit download URL' is on. Max 3600. | `3600` |
| `filesystem.whitelistPattern` | `string` | **Path Pattern (regex)** | `""` |

### File System (`services.tool.json`)

>>>>>>> Stashed changes
| Field | Type | Description | Default |
|---|---|---|---|
| `Pipe.source.parameters` |  |  |  |
| `filesystem.path` | `string` | **Path**<br/>File or folder to process, relative to the .node-storage folder. A folder processes every file directly inside it. | `""` |
| `filesystem.recursive` | `boolean` | **Recursive**<br/>When the path is a folder, also process all files in its subfolders. | `false` |

### File Store (`services.store.json`)

| Field | Type | Description | Default |
|---|---|---|---|
| `filesystem.emitUrl` | `boolean` | **Emit download URL**<br/>Also include a time-limited signed download URL in the emitted JSON reference. | `false` |
| `filesystem.onConflict` | `string` | **When the file already exists**<br/>What the sink does when the target path is already taken. 'Replace' is destructive in a way that is easy to miss: names come from the source object's BASENAME, so two inputs from different folders that share a filename resolve to the same target and the second silently replaces the first. Leave it on 'Write under a new name' unless you are deliberately re-running into the same directory. | `"unique"` |
| `filesystem.pathWhitelist` | `array` | **Path Whitelist**<br/>Regex patterns applied to the relative path of every write using re.search semantics: a partial match anywhere in the path is enough, so a pattern like 'secret' will also match 'notsecret/file.txt'. Anchor with ^ and $ if you need a full-path match (e.g. '^docs/.*$'). If non-empty, a path must match at least one pattern. If empty, all paths inside the .node-storage folder are allowed. |  |
| `filesystem.targetDir` | `string` | **Target directory**<br/>Base directory (relative to the .node-storage folder) that lane-written files are placed under. | `"output/"` |
| `filesystem.urlExpiresIn` | `integer` | **URL expiry (seconds)**<br/>TTL for the signed URL when 'Emit download URL' is on. Max 3600. | `3600` |
| `filesystem.whitelistPattern` | `string` | **Path Pattern (regex)** | `""` |

### File System (`services.tool.json`)

| Field | Type | Description | Default |
|---|---|---|---|
| `filesystem.allowDelete` | `boolean` | **Delete files**<br/>Destructive: enable only when the agent is trusted to delete files in the .node-storage folder, which every node of the caller shares. | `false` |
| `filesystem.allowList` | `boolean` | **List directories** | `true` |
| `filesystem.allowMkdir` | `boolean` | **Create directories** | `true` |
| `filesystem.allowRead` | `boolean` | **Read files** | `true` |
| `filesystem.allowStat` | `boolean` | **Stat (metadata)** | `true` |
| `filesystem.allowWrite` | `boolean` | **Write files** | `true` |
<<<<<<< Updated upstream
| `filesystem.pathWhitelist` | `array` | **Path Whitelist**<br/>Regex patterns applied to the relative path of every operation using re.search semantics: a partial match anywhere in the path is enough, so a pattern like 'secret' will also match 'notsecret/file.txt'. Anchor with ^ and $ if you need a full-path match (e.g. '^docs/.*$'). If non-empty, a path must match at least one pattern. If empty, all paths inside the .node-storage folder (the caller's own, or for a run with no caller the rung's) are allowed. |  |
=======
| `filesystem.pathWhitelist` | `array` | **Path Whitelist**<br/>Regex patterns applied to the relative path of every operation using re.search semantics: a partial match anywhere in the path is enough, so a pattern like 'secret' will also match 'notsecret/file.txt'. Anchor with ^ and $ if you need a full-path match (e.g. '^docs/.*$'). If non-empty, a path must match at least one pattern. If empty, all paths under the task's storage anchor (the owning user's file tree for development runs, the task's team subtree for deployed runs) are allowed. |  |
>>>>>>> Stashed changes
| `filesystem.whitelistPattern` | `string` | **Path Pattern (regex)** | `""` |

## Source

[<svg viewBox="0 0 16 16" width="15" height="15" fill="currentColor" aria-hidden="true" style="vertical-align:-0.15em;margin-right:0.35em"><path d="M8 0C3.58 0 0 3.58 0 8c0 3.54 2.29 6.53 5.47 7.59.4.07.55-.17.55-.38 0-.19-.01-.82-.01-1.49-2.01.37-2.53-.49-2.69-.94-.09-.23-.48-.94-.82-1.13-.28-.15-.68-.52-.01-.53.63-.01 1.08.58 1.23.82.72 1.21 1.87.87 2.33.66.07-.52.28-.87.51-1.07-1.78-.2-3.64-.89-3.64-3.95 0-.87.31-1.59.82-2.15-.08-.2-.36-1.02.08-2.12 0 0 .67-.21 2.2.82.64-.18 1.32-.27 2-.27.68 0 1.36.09 2 .27 1.53-1.04 2.2-.82 2.2-.82.44 1.1.16 1.92.08 2.12.51.56.82 1.27.82 2.15 0 3.07-1.87 3.75-3.65 3.95.29.25.54.73.54 1.48 0 1.07-.01 1.93-.01 2.2 0 .21.15.46.55.38A8.013 8.013 0 0016 8c0-4.42-3.58-8-8-8z"/></svg> View source](https://github.com/rocketride-org/rocketride-server/tree/develop/nodes/src/nodes/tool_filesystem)
<!-- ROCKETRIDE:GENERATED:PARAMS END -->
