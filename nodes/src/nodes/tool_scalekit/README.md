# tool_scalekit

Use Scalekit AgentKit to run tools on a user's connected apps, such as Gmail or Slack.

## What it does

The node exposes four agent functions and has no data lanes. Start with the account list, choose an active connection, then inspect its tool schemas before executing a call.

## As a tool

| Function | Description |
|---|---|
| `scalekit_connections_list` | List allowed accounts, IDs and status. |
| `scalekit_tools_list` | Supply `connection_name` and optional `search` to filter names and descriptions. |
| `scalekit_execute` | Supply `connection_name`, `tool_name` and a `tool_input` object. Returns data and an execution ID. |
| `scalekit_authorization_link` | Supply `connection_name` to get a link and its expiry. Show it only to the signed-in user. |

## Configuration

Set **Identifier** to your application's user ID and **Connections** to a comma-separated list of connection names. Leave identifier overrides off to pin every call to that user. Enabling overrides grants the agent access to other users.

Allowed and denied tool names use case-insensitive comma-separated globs. Deny wins and defaults to blocking names containing delete or remove. Read only defaults on and looks for get, list, search, fetch or read anywhere in the name. This heuristic can miss writes such as mark_as_read. Use an explicit allowlist of reviewed names and restrict upstream permissions.

## Authentication

Create a Scalekit connection in Agent Connections with the environment HTTPS origin, client ID and client secret. Select it on this node. A person completes app authorization in a browser. Inactive accounts report reconnect needed and include a five-minute link when available.

## Notes

Experimental pending live validation. Each call returns success and failures include error. Execution limits input to 64 KiB of UTF-8 JSON. Larger results return a 256 KiB JSON text preview with truncated set to true. Only app-side RATE_LIMITED errors retry, after one and two seconds.

## Upstream docs

- [AgentKit tools](https://docs.scalekit.com/agentkit/tools/scalekit-optimized-tools/)

<!-- ROCKETRIDE:GENERATED:PARAMS START -->
<!-- ROCKETRIDE:GENERATED:PARAMS END -->
