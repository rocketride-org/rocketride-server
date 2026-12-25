---
title: Resources & Widgets
sidebar_position: 3
description: Besides its tools, the RocketRide MCP server exposes two read-only resources for live engine state, and the file dropper widget that upload_file shows.
---

# Resources & Widgets

Besides the [tools](/connect/mcp/http/tools), the server exposes two read-only
MCP resources for live engine state, and one widget, the file dropper, in hosts
that support MCP Apps.

## Resources

| URI | Contents | Freshness |
| --- | --- | --- |
| `rocketride://status` | Connection state and your running tasks: `{"connected": true, "pipeline_count": N, "pipelines": ["name", ...]}` | Live, never cached |
| `rocketride://pipelines` | The first page of the deployments you can see, as the `deploy.list` function returns them: `{"deployments": [...], "count": N, "total": N, "page": 1, "pageSize": 50}`. Call `deploy.list` for more | Cached up to 30 s |

In a resource-aware host the two appear in the resource picker. Programmatic
clients read them with a standard `resources/read` request.

A host listing resources also sees `ui://rocketride/dropper.html`. That is the
widget below, published as a resource per the MCP Apps spec, not data to read.

## No prompts

The server exposes **no MCP prompt templates**. Task knowledge ships as agent
skills instead (see [Agents & Tools](/concepts/agents-tools-skills)).

## The file dropper

In hosts that support MCP Apps, every `upload_file` call shows the file dropper.
It reads the call's result:

- If the app already sent the file, the dropper shows the path where it was saved.
- Otherwise it shows a drop zone. The user drops a file, and the dropper sends it
  to the call's single-use upload link, with progress.

The file lands in your store at the path the call named. A published pipe then
takes it by that path. Hosts without MCP Apps get the same result as plain JSON,
and the assistant can give you the `curl` command instead.

The dropper follows the host's light or dark theme, and uses the system setting
when a host sends none.

### Widget security metadata

The dropper's resource carries the same `_meta` on its `resources/list` entry
and on its `resources/read` content item. Hosts that follow the MCP Apps spec,
ChatGPT among them, read it from the `resources/read` result.

- `csp`: what the widget may load and contact. The bundle is a single file with
  no outside scripts, styles, fonts or frames, so `resourceDomains` is empty.
  `connectDomains` holds the engine's origin and the MCP server's own, where it
  uploads files (one origin when the engine serves its own MCP endpoint).
- `openai/widgetDomain` (next to `ui`, not inside it): ChatGPT's widget domain,
  from `MCP_UI_DOMAIN` (see [Self-hosting](/connect/mcp/http/self-hosting)). It
  is left out when that is unset. The server never sends `ui.domain`: each host
  has its own format for it, so other hosts get no domain and use their default
  sandbox origin.

```json
{
  "uri": "ui://rocketride/dropper.html",
  "mimeType": "text/html;profile=mcp-app",
  "text": "<!doctype html>...",
  "_meta": {
    "ui": {
      "csp": { "connectDomains": ["https://engine.example.com"], "resourceDomains": [] }
    },
    "openai/widgetDomain": "https://widgets.example.com"
  }
}
```

The dropper's upload is a cross-origin request from the host's widget sandbox.
The server that takes the upload allows the sandbox origins listed in
`RR_CORS_WIDGET_ORIGINS`, on the upload route only and without credentials (see
[Self-hosting](/connect/mcp/http/self-hosting#configuration)).

**Self-hosters:** the widget bundle is built with `./builder
mcp-widgets:build`. Until it exists on disk, the server advertises no MCP Apps
capability, and every host gets the JSON results.
