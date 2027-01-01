# test_doors

A RocketRide test node that exercises every door a node reads through and
reports what each one answered. It exists for the rung and boundary tests
(`nodes/test/test_doors`) and is never offered in the pipeline builder.

## What it does

The node accepts the `text` lane and returns a report on the `text` lane.
The text is a JSON script, `{"ops": [{"op": "<name>", ...}, ...]}`; the node
runs the operations in order and forwards
`{"results": [{"op", "ok", "value" | "error"}, ...]}`. A door that refuses an
operation is a result, not a failed call: `error` carries the exception's
type and message, so a test can tell a boundary refusal from a missing
precondition.

The operations cover the whole node contract: the caller, the identity
record and the configuration (`report`); `self.state` (`state.get`,
`state.put`, `state.delete`, `state.incr`, `state.lockedAppend`);
`self.files` (`files.write`, `files.read`, `files.putJson`, `files.getJson`,
`files.stream`, `files.list`, `files.stat`, `files.mkdir`, `files.rename`,
`files.delete`, `files.url`); the binding's logger (`sse`); sub-pipes of the
binding (`subpipe` runs a nested script and returns its report, `recurse`
nests until the engine's depth guard refuses); and the NAMES of the engine
process's environment variables, never their values (`processEnv`). Every
`state.*` and `files.*` operation may name a `scope` word, which it reaches
through `self.state.at(scope)` or `self.files.at(scope)` as a node chooses a
scope: `@team`, `@org`, `@<team name>`, or a word the test expects refused.
The rest step outside on purpose: a door kept past its call (`stash`, then
`stale.*`), a door built over a binding of the node's choosing, the empty
one of engine-level work included (`forge.*`), a forged caller on a sub-pipe
(`subpipe` with `caller`), and every write into the caller and the read-only
views (`mutate`). A script that names `reportTo` also leaves its report in
that file of the unscoped `self.files`, for a run with no caller (a scan)
that has nobody to return it to. The node decides nothing about what should
be refused; the tests own the expectations. This node is experimental and
internal, and refused on a hosted server (`nosaas`): it runs whatever a
script names on any door and scope word, with none of the guards the
managed database nodes put in front of theirs.

The three database doors have one operation per method:
`self.database` (`db.dialect`, `db.execute`, `db.read`, `db.explain`,
`db.schema`, `db.begin`, `db.commit`, `db.rollback`, `db.inTransaction`,
`db.close`), `self.vector` (`vector.ensure`, `vector.info`, `vector.count`,
`vector.upsert`, `vector.search`, `vector.keyword`, `vector.get`,
`vector.delete`, `vector.setDeleted`, `vector.list`, `vector.paths`,
`vector.render`, `vector.drop`, `vector.close`) and `self.graph`
(`graph.graphs`, `graph.ensure`, `graph.query`, `graph.explain`,
`graph.schema`, `graph.info`, `graph.close`). Each chooses its scope as a
node does: `scope` goes through `.scope(word)` (`''` is the door itself),
`accessor` (`team` or `org`) through `.team` or `.org`, and neither is the
door itself. Arguments use the method's names in camelCase (`maxRows`,
`rowMode`, `objectIds`, `minScore`). A refusal is reported as its class and
sentence (`DoorRefused: ...`, `DoorError: ...`), and a statement the
database refused carries its `kind` beside the error. `taskFile` reports
which database markers (a database URL, a database setting's name, the OSS
database folder) the engine's task file holds, never its text.

The callerless runs use the sibling source node `test_doors_source`
(`test_doors_scan` and `test_doors_listen`), which sends its configured
script to this node through a pipe with no caller.

## Lanes

| Lane in | Lane out | Description |
| --- | --- | --- |
| `text` | `text` | Run the JSON script in the text and return the JSON report. |

## Configuration

The three settings are one of each kind the doors tell apart.

### Label

**Label** is a value of the control. The IGlobal reads it once from
`self.config` in `beginGlobal`, and the report shows it as the control saw it.

### Greeting

**Greeting** is a per-call parameter. `self.settings` serves it with each
call's value; `self.config` refuses it with a `ConfigError` that says to read
it from `self.settings`, and the report shows that refusal from both the
IGlobal and the instance.

### Mode

**Mode** is a selector parameter with two branches, each carrying its own
parameter leaf: **Alpha value** under `alpha` and **Beta value** under
`beta`. A call that switches the mode re-resolves its settings, so it reads
the selected branch's leaf and the other one is not reachable.

## Limitations

This is a test node: it is never offered in the pipeline builder, and a hosted
server refuses it (`nosaas`). It runs whatever operation its script names, on
any door and any scope word, with none of the guards the managed database
nodes put in front of theirs, so run it only on a self-hosted or test server.

## Notes

### The stashed doors

`stash` keeps a call's `self.state` and `self.files` on the control's
IGlobal, which a real node never does: the IGlobal holds caches, never state.
The probe does it so a later call of the same control can show that a door
whose binding has ended reaches nothing.

<!-- ROCKETRIDE:GENERATED:PARAMS START -->
<!-- Generated by nodes:docs-generate. Do not edit by hand. -->

## Schema

| Field | Type | Description | Default |
|---|---|---|---|
| `label` | `string` | **Label**<br/>A value of the control, read once by the IGlobal and written in the setting | `"probe"` |
| `greeting` | `string` | **Greeting**<br/>A per-call value, served only by self.settings | `"hello"` |
| `mode` | `string (selector)` | **Mode**<br/>A selector parameter: the branch a call selects decides which value it reads<br/>One of: `alpha`, `beta` | `"alpha"` |
| `alpha.alphaValue` | `integer` | **Alpha value**<br/>The alpha mode's own per-call value | `1` |
| `beta.betaValue` | `string` | **Beta value**<br/>The beta mode's own per-call value | `"b"` |

## Source

[<svg viewBox="0 0 16 16" width="15" height="15" fill="currentColor" aria-hidden="true" style="vertical-align:-0.15em;margin-right:0.35em"><path d="M8 0C3.58 0 0 3.58 0 8c0 3.54 2.29 6.53 5.47 7.59.4.07.55-.17.55-.38 0-.19-.01-.82-.01-1.49-2.01.37-2.53-.49-2.69-.94-.09-.23-.48-.94-.82-1.13-.28-.15-.68-.52-.01-.53.63-.01 1.08.58 1.23.82.72 1.21 1.87.87 2.33.66.07-.52.28-.87.51-1.07-1.78-.2-3.64-.89-3.64-3.95 0-.87.31-1.59.82-2.15-.08-.2-.36-1.02.08-2.12 0 0 .67-.21 2.2.82.64-.18 1.32-.27 2-.27.68 0 1.36.09 2 .27 1.53-1.04 2.2-.82 2.2-.82.44 1.1.16 1.92.08 2.12.51.56.82 1.27.82 2.15 0 3.07-1.87 3.75-3.65 3.95.29.25.54.73.54 1.48 0 1.07-.01 1.93-.01 2.2 0 .21.15.46.55.38A8.013 8.013 0 0016 8c0-4.42-3.58-8-8-8z"/></svg> View source](https://github.com/rocketride-org/rocketride-server/tree/develop/nodes/src/nodes/test_doors)
<!-- ROCKETRIDE:GENERATED:PARAMS END -->
