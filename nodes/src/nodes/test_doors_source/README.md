# test_doors_source

The doors probe's callerless sources: `test_doors_scan` and
`test_doors_listen`. They exist for the doors leak tests
(`nodes/test/test_doors`, R7 §7.8), are never offered in the pipeline
builder, and are refused on a hosted server (`nosaas`), as the probe is.

## What it does

Each sends the script in its **Script** setting to the pipeline once, as one
text message through a pipe of the engine's own. That pipe has no caller, so
the doors of the probe (`test_doors`) downstream resolve through the rung the
run was started from: a person's run that person, a team deployment the
team, an org deployment (or an `@public` run-now) the org. The probe runs the
script and leaves its report in the file the script's `reportTo` names.

- **Test Doors Scan** (`sourceKind: scan`): the run ends once the message is
  handled. It takes a Play, a run-now and a schedule.
- **Test Doors Listener** (`sourceKind: listener`): after the message it
  waits for more, as a bot does, until the run is stopped. A run-now runs
  until it is stopped; a schedule needs a run window.

Nothing outside the engine is reached: no account, no network, no file.

## Lanes

| Lane in | Lane out | Description |
| --- | --- | --- |
| `_source` | `text` | The script, once. |

## Configuration

### Script

**Script** is the doors probe's JSON script, `{"ops": [...], "reportTo":
"<path>"}`. It is sent unchanged.

## Limitations

Both sources are test nodes: they are never offered in the pipeline builder,
and a hosted server refuses them (`nosaas`), as it refuses the probe they feed.
They run only on a self-hosted or test server.

<!-- ROCKETRIDE:GENERATED:PARAMS START -->
<!-- ROCKETRIDE:GENERATED:PARAMS END -->
