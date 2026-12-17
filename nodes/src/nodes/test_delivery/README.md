# test_delivery

A RocketRide test node that stands on an Agent source's delivery slots and
records what it is handed instead of sending it anywhere. It exists for the
tests that run a real engine close and watch it invoke a slot
(`nodes/test/test_delivery/`), with no outside credential, and is never offered
in the pipeline builder.

## What it does

The node declares both delivery slots among its classes
(`"classType": ["onComplete", "onError"]`) and implements the call of each
name, as a real delivery node such as Gmail does:

| Call | Receives | What happens |
|---|---|---|
| `onComplete` | `{params, results}` | Appends `{slot, envelope}` to `DELIVERED` in the process the node runs in |
| `onError` | `{params, error}` | The same |

A run whose public parameters carry `failDelivery` makes the call raise
instead, so a test can see a delivery that fails.

Neither call is a tool: each is reached only through its slot's connection.

## Lanes

None. The node is reached only through its delivery slots.

## Configuration

None.

## Limitations

- **Not on a hosted server.** The node is refused there (`nosaas`).
- **Not in the catalog.** It is `internal`: the pipeline builder never offers
  it. A pipeline that names it (`"provider": "test_delivery"`) still loads it.
- **Not shipped.** A folder named `test_*` is left out of every packaged build;
  the suites load it from `nodes/src/nodes` in a source tree.
- **It records in its own process.** What it receives is visible only to code
  running in the same process as the engine that invoked it.
