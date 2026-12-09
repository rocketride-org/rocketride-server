# test_credentials

A RocketRide test node that fetches its connection and then writes the
connection's secret out, on purpose, everywhere a node can write text. It exists
for the test that proves the server masks what a node was handed
(`packages/ai/tests/ai/modules/task/test_credential_masking_live.py`). It lives
in the test tree (`nodes/test/test_nodes`), never among the shipped nodes: the
test copies it into the node root of the server it starts, for that run only,
and removes it afterwards. It is never offered in the pipeline builder, and a
hosted server refuses it.

## What it does

The node takes an Exa connection (any key: it never calls Exa) and fetches it
when its IGlobal is built, printing the key once to stdout and once to stderr.
It accepts the `text` lane, and the text says what to do with the key:

| Text | What happens |
|---|---|
| `leak` | The key goes to stdout, stderr, a warning, an error and a status message, then once as the node's output text |
| `raise` | The node raises an exception quoting the key |

Any other text passes through unchanged. When the IGlobal ends, it prints the
key once more.

The server masks the key, as `***`, in everything that is text: the run's
statuses, run log, console, events and error replies, and the server's own log.
The output text is pipeline data and arrives unmasked.

## Lanes

| Input | Output |
|---|---|
| `text` | `text` |

## Configuration

None. The node needs a connection of the Exa type, chosen for it like any
other node's connection.

## Limitations

- **Never shipped.** It lives in the test tree, and a test lends it to the server
  it starts for one run only. No build includes it.
- **Not on a hosted server.** The node is refused there (`nosaas`).
- **Not in the catalog.** It is `internal`: the pipeline builder never offers it.
- **It writes its connection's secret out on purpose.** Only the server's
  masking stands between that secret and every reader of the run's text, which
  is what the test proves. Never give it a real key.
