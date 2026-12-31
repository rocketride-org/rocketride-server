# tool_scalekit

Use Scalekit AgentKit to run tools on a user's connected apps, such as Gmail or Slack.

## What it does

The node exposes four agent functions and has no data lanes. Start with the account list, choose an active connection, then inspect its tool schemas before executing a call.

## As a tool

Pipeline agents address these functions as `<node id>.<function>`, where the node id is this node's id in the pipeline (for example `tool_scalekit_1.scalekit_connections_list` for a node with id `tool_scalekit_1`).

| Function | Description |
|---|---|
| `scalekit_connections_list` | List allowed accounts, IDs and status. |
| `scalekit_tools_list` | Supply `connection_name` and optional `search` to filter names and descriptions. |
| `scalekit_execute` | Supply `connection_name`, `tool_name` and a `tool_input` object. Returns data and an execution ID. |
| `scalekit_authorization_link` | Supply `connection_name` to get a link and its expiry. Requires explicit enablement and the configured user. |

## Configuration

Set **Identifier** to your application's user ID and **Connections** to a comma-separated list of connection names. Leave identifier overrides off to pin every call to that user. Enabling overrides grants the agent access to other users.

Allowed and denied tool names use case-insensitive comma-separated globs. Deny wins and defaults to blocking names containing delete or remove. Read only defaults on, rejects names containing send, requires a leading `get`, `list`, `search`, `fetch` or `read` token (split on punctuation, acronym and camelCase boundaries) and rejects common write-verb tokens anywhere after it (such as `get_and_update`, `fetch_then_create`, `list_star_message`, `list_close_issue`, or singular `label`/`tag`/`bookmark` tokens). This blocks substring false positives such as `update_target` and `mark_as_read`, and also blocks connector-prefixed or trailing-verb names such as `mail_list` or `github_user_repos_list`. Name matching is only a heuristic, not a guarantee against side effects: a tool with a misleading read-prefixed name can still mutate data, and relaxing read-only can let writes such as `mark_as_read` through. Use an explicit allowlist of reviewed names and restrict upstream permissions.

## Authentication

Create a Scalekit connection in Agent Connections with the environment HTTPS origin, client ID and client secret. Select it on this node. A person completes app authorization in a browser. Inactive accounts report reconnect needed without requesting a link by default.

**Enable authorization links** only in a trusted private session where the application has verified the configured user. The node cannot verify who is signed in. When enabled, both the explicit link tool and reconnect results (including account listings) can expose a five-minute URL to the model and conversation history. Leave this off for shared sessions or untrusted models. With identifier overrides enabled, another user’s link is refused and reconnect results for that user omit links. With overrides off, the configured identifier always wins.

## Notes

Experimental pending live validation. Each call returns success and failures include error. Execution limits input to 64 KiB of UTF-8 JSON. Larger results return a 256 KiB JSON text preview with truncated set to true. Only app-side RATE_LIMITED errors retry, after one and two seconds. Transport errors or invalid/incomplete responses from `execute_tool` are not retried and set `outcome_unknown` to `true`: the remote action may already have completed, so reconcile against the connected app before retrying non-idempotent operations.

## Upstream docs

- [AgentKit tools](https://docs.scalekit.com/agentkit/tools/scalekit-optimized-tools/)

<!-- ROCKETRIDE:GENERATED:PARAMS START -->
<!-- ROCKETRIDE:GENERATED:PARAMS END -->
