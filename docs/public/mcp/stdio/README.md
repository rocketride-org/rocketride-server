# RocketRide MCP Server

<!-- This README is both a docs:export source and, unlike the other package
     READMEs, the site page itself for /connect/mcp/stdio, and gather never
     stages assets/, so a relative image link here would 404 on the
     published page. Keep this one banner absolute. -->
<p align="center">
  <img src="https://raw.githubusercontent.com/rocketride-org/rocketride-server/main/docs/public/mcp/stdio/assets/banner-mcp.png" alt="RocketRide MCP Server" width="900" height="352" />
</p>

<p align="center">
  Let AI assistants run your RocketRide pipelines via the Model Context Protocol.
</p>

<p align="center">
  <a href="https://glama.ai/mcp/servers/rocketride-org/rocketride-server"><img src="https://glama.ai/mcp/servers/rocketride-org/rocketride-server/badges/score.svg" alt="Glama MCP Score" width="110" height="20" /></a>
</p>

<p align="center">
  <a href="https://pypi.org/project/rocketride-mcp/"><img src="https://img.shields.io/pypi/v/rocketride-mcp?color=222223&label=PyPI" alt="PyPI" /></a>
  <a href="https://github.com/rocketride-org/rocketride-server"><img src="https://img.shields.io/github/stars/rocketride-org/rocketride-server?style=flat&color=238636&label=GitHub&logo=github&logoColor=white" alt="GitHub" /></a>
  <a href="https://discord.gg/PMXrtenMsY"><img src="https://img.shields.io/badge/Discord-Join-370b7a?logo=discord&logoColor=white" alt="Discord" width="99" height="20" /></a>
  <a href="https://github.com/rocketride-org/rocketride-server/blob/develop/LICENSE"><img src="https://img.shields.io/badge/License-MIT-41b6e6" alt="MIT License" width="82" height="20" /></a>
</p>

> [!WARNING]
> **This package is deprecated.** The RocketRide engine now ships a built-in
> **HTTP MCP server** with a far larger tool surface: create, validate, run,
> and trace pipelines directly from your AI assistant. Use it instead; the
> setup is in the next section.
>
> `rocketride-mcp` 1.5.0 is the final release. It continues to work against
> existing engines, but receives no new features or fixes.

## Connect with the built-in server

The RocketRide engine has a built-in MCP server, so there is nothing to
install. The hosted server is at `https://api.rocketride.ai/mcp`. A
self-hosted engine serves it on its own port: use `http://localhost:5565/mcp` on
the same machine, or `https://<host>/mcp` behind a TLS proxy for any other host. See
[MCP self-hosting](https://docs.rocketride.ai/connect/mcp/http/self-hosting).

The quickest example, with Claude Code:

```bash
claude mcp add --transport http rocketride https://api.rocketride.ai/mcp
```

For every other client and for sign-in details, see
[Connect a client](https://docs.rocketride.ai/connect/mcp/http/connect).
To run the engine locally and connect a coding agent to it, start at the
[coding-agents start page](https://docs.rocketride.ai/quickstart/coding-agents/).

The rest of this page is about the deprecated stdio package. If you must stay
on it, the install and config commands are in the last section, "Only if you
must stay on stdio".

## How It Works

The MCP server connects to a running RocketRide engine and dynamically exposes your pipelines as MCP tools. When an AI assistant calls a tool, the server sends the file to the corresponding pipeline and returns the result.

```text
AI Assistant (Claude, Cursor, ...)
        |
   MCP Protocol
        |
  rocketride-mcp server
        |
   WebSocket (DAP)
        |
  RocketRide Engine
        |
   Your Pipelines
```

Running pipelines are discovered automatically - start a pipeline in VS Code or via the SDK, and it appears as a callable tool in your AI assistant.

## What is RocketRide?

[RocketRide](https://rocketride.ai) is an open source AI meta-harness with an enterprise-grade runtime built on C++, for companies and pro-builders building durable AI at production scale.

- **Ready-to-use nodes** - LLM providers, vector databases, OCR, NER, PII anonymization, and more
- **High-performance C++ engine** - production-grade speed and reliability
- **Deploy anywhere** - locally, on-premises, or self-hosted with Docker
- **MIT licensed** - fully open-source, OSI-compliant

## How pipelines become tools

Every pipeline you start in RocketRide is automatically registered as an MCP
tool by the server — no extra configuration required.

When you start a pipeline (via the VS Code extension, the CLI, or an SDK), the
engine assigns it a **task token**. The MCP server discovers all running tasks
for your API key and exposes each one as a callable tool. The tool name is
derived from the pipeline name; the tool schema is derived from the pipeline's
input lanes.

```
You start a pipeline          →  engine assigns a task token
                                    ↓
rocketride-mcp discovers it   →  registers it as an MCP tool
                                    ↓
Claude calls the tool         →  MCP server forwards the request to the pipeline
                                    ↓
Pipeline processes it         →  result streamed back to Claude
```

Stop the pipeline and the tool disappears from the next tool-list refresh.
Start a new pipeline and it appears automatically.

## Available Tools

Tools are **discovered from the RocketRide server** (pipelines/tasks available to your account) plus a built-in convenience tool:

- **Server tasks** - Any pipelines or tasks returned by the server for your API key are exposed as MCP tools. Each tool accepts a `filepath` argument and sends that file's contents to the corresponding pipeline.
- **RocketRide_Document_Processor** - A convenience tool that runs the bundled document-parsing pipeline (`simpleparser.json`) without requiring a pre-started task. Supports multi-modal parsing (text, images, video, tables, audio).

All tools accept a single `filepath` parameter (path to the file to process). File paths support:

- Absolute and relative paths
- `file://` URIs (automatically decoded)
- `~` home directory expansion

### Response format

Tool results include both human-readable text and structured data:

- **Text content**: Confirmation message plus extracted text from the pipeline result
- **Structured content**: Raw pipeline result in `structuredContent.result` for programmatic access
- **Media**: every image, audio and video the pipeline returns, an answer's media item and a Return Image, Return Audio or Return Video entry alike, comes as a `resource_link` block to the stored file, never as bytes. Media the pipeline returned by value is stored in your `.tmp` folder first (`.tmp/<32 hex digits><ext>`, with a link valid for one hour), and its entry in `structuredContent.result` then holds `mimeType`, `path`, `url` and `urlExpires`. A `data:` url counts as bytes by value: it is never sent. An app on a protocol version before 2025-06-18 gets no `resource_link` blocks: the link is in the result's JSON. One result stores at most 100 files and 64 MiB. Media past that, or media the store refuses (no `.tmp`, a failed write), is described by its `mimeType` and `size` with `inline: true` and an `unlinked` note, still without its bytes. A Return lane entry's `metadata` keeps only numbers, booleans and strings of up to 256 characters (no `data:` url), and none of it past 4,096 characters.

## MCP Resources

The server exposes three read-only **MCP Resources** that provide live information about the connected RocketRide engine. Resources use the `rocketride://` URI scheme and return JSON payloads.

| URI                      | Name          | Description                                                                          |
| ------------------------ | ------------- | ------------------------------------------------------------------------------------ |
| `rocketride://pipelines` | Pipeline List | JSON array of all available pipelines (name and description) on the connected server |
| `rocketride://status`    | Server Status | Connection status, pipeline count, and list of loaded pipeline names                 |
| `rocketride://nodes`     | Node Registry | Available pipeline node types and their schemas (via `rrext_get_nodes`)              |

### Reading resources

In Claude Desktop or any MCP-compatible client, resources are listed automatically. You can also access them programmatically:

```python
# Example: read the pipeline list resource
result = await session.read_resource('rocketride://pipelines')
# Returns: {"pipelines": [{"name": "my-pipeline", "description": "..."}, ...]}

# Example: check server status
result = await session.read_resource('rocketride://status')
# Returns: {"connected": true, "pipeline_count": 3, "pipelines": ["pipe-a", "pipe-b", "pipe-c"]}

# Example: list available node types
result = await session.read_resource('rocketride://nodes')
# Returns: {"nodes": [{"name": "llm_openai", "type": "processor"}, ...]}
```

When the RocketRide client is not connected, resources return a JSON error payload (e.g. `{"pipelines": [], "error": "Client is not connected"}`) instead of raising an exception. Unknown URIs raise a `ValueError`.

## MCP Prompt Templates

The server provides three reusable **MCP Prompt Templates** for common RocketRide operations. These templates generate pre-formatted user messages that can be sent to an LLM.

### analyze-document

Analyze a document through a RocketRide pipeline.

| Argument   | Required | Description                       |
| ---------- | -------- | --------------------------------- |
| `pipeline` | Yes      | Pipeline name to use for analysis |
| `query`    | Yes      | Analysis question or instruction  |

**Example usage in Claude Desktop:**

Select the "analyze-document" prompt, then fill in:

- **pipeline**: `invoice-parser`
- **query**: `Extract all line items and totals`

This generates the message: _"Please analyze the document using the RocketRide pipeline "invoice-parser". Focus on the following: Extract all line items and totals"_

### chat-with-data

Start a conversation about data processed by RocketRide.

| Argument   | Required | Description                  |
| ---------- | -------- | ---------------------------- |
| `pipeline` | Yes      | Pipeline name                |
| `question` | Yes      | Your question about the data |

**Example usage:**

- **pipeline**: `quarterly-reports`
- **question**: `What was the revenue growth in Q3?`

This generates the message: _"I would like to discuss data processed by the RocketRide pipeline "quarterly-reports". My question is: What was the revenue growth in Q3?"_

### evaluate-pipeline

Evaluate a pipeline's output quality using test data.

| Argument          | Required | Description                    |
| ----------------- | -------- | ------------------------------ |
| `pipeline`        | Yes      | Pipeline to evaluate           |
| `test_input`      | Yes      | Test input data                |
| `expected_output` | No       | Expected output for comparison |

**Example usage:**

- **pipeline**: `sentiment-classifier`
- **test_input**: `This product is fantastic!`
- **expected_output**: `positive`

This generates the message: _"Evaluate the output quality of the RocketRide pipeline "sentiment-classifier" using the following test input: This product is fantastic! Expected output: positive"_

### Using prompts programmatically

```python
# List available prompts
prompts = await session.list_prompts()

# Get a rendered prompt
result = await session.get_prompt(
    'analyze-document', arguments={'pipeline': 'my-pipeline', 'query': 'Summarize the key findings'}
)
# result.messages[0].content.text contains the rendered message
```

## Only if you must stay on stdio

These are the install and config commands for the deprecated `rocketride-mcp` package. New setups should use the built-in server above.

There is no `rocketride mcp --transport stdio` command: the `rocketride` CLI does not start an MCP server. The stdio server is the separate `rocketride-mcp` package, and its command is `rocketride-mcp`.

### Installation

```bash
pip install rocketride-mcp
```

Requires Python 3.10+ and `rocketride` >= 2.0.0. Then configure your MCP client (see the client examples below) and ask your AI assistant to process files through your running RocketRide pipelines.

### Configuration

Set these environment variables (required; no config file is used):

| Variable            | Required | Description                                                         |
| ------------------- | -------- | ------------------------------------------------------------------- |
| `ROCKETRIDE_URI`    | Yes      | WebSocket URI of the RocketRide engine (e.g. `ws://localhost:5565`) |
| `ROCKETRIDE_AUTH`   | Yes\*    | API authentication token                                            |
| `ROCKETRIDE_APIKEY` | Yes\*    | Alternative to `ROCKETRIDE_AUTH`                                    |
| `MCP_API_KEY`       | No (loopback) / Yes (non-loopback binds) | Bearer token for SSE server authentication      |
| `MCP_ALLOWED_DIR`   | No (disables `run_pipeline` when unset)  | Directory `run_pipeline` in SSE mode may read   |

\*Either `ROCKETRIDE_AUTH` or `ROCKETRIDE_APIKEY` must be set.

### Client Configuration

#### Claude Desktop

Add to your Claude Desktop config file:

**macOS:** `~/Library/Application Support/Claude/claude_desktop_config.json`
**Windows:** `%APPDATA%\Claude\claude_desktop_config.json`

```json
{
	"mcpServers": {
		"rocketride": {
			"command": "rocketride-mcp",
			"env": {
				"ROCKETRIDE_URI": "ws://localhost:5565",
				"ROCKETRIDE_AUTH": "your-api-key"
			}
		}
	}
}
```

#### Cursor

Add to `.cursor/mcp.json` in your workspace:

```json
{
	"mcpServers": {
		"rocketride": {
			"command": "rocketride-mcp",
			"env": {
				"ROCKETRIDE_URI": "ws://localhost:5565",
				"ROCKETRIDE_AUTH": "your-api-key"
			}
		}
	}
}
```

#### Claude Code

```bash
claude mcp add rocketride -- rocketride-mcp
```

Set `ROCKETRIDE_URI` and `ROCKETRIDE_AUTH` in your environment before running, or pass them to the server with `-e`:

```bash
claude mcp add rocketride -e ROCKETRIDE_URI=ws://localhost:5565 -e ROCKETRIDE_AUTH=your-api-key -- rocketride-mcp
```

#### Command line

```bash
# Using the installed entry point
rocketride-mcp

# Or using Python module
python -m rocketride_mcp
```

### Worked example

The stdio server turns each running pipeline into a tool that takes one
argument, `filepath`, and sends that file to the pipeline.

**1. Start the MCP server** (if not already running via a client config). The
`rocketride` command in step 2 reads `ROCKETRIDE_APIKEY` too, so set that one:

```bash
export ROCKETRIDE_URI=ws://localhost:5565
export ROCKETRIDE_APIKEY=your-api-key
rocketride-mcp
```

**2. Start a pipeline**, for example one that reads a file and returns its text
(`file-text.pipe`). It needs no model provider key:

```json
{
  "schema": 2,
  "project_id": "file-text-example",
  "source": "source_1",
  "components": [
    {
      "id": "source_1",
      "provider": "rocketride.webhook",
      "config": {}
    },
    {
      "id": "parse_1",
      "provider": "rocketride.parse",
      "config": {},
      "input": [
        { "lane": "tags", "from": "source_1" }
      ]
    },
    {
      "id": "target_1",
      "provider": "rocketride.response_text",
      "config": {},
      "input": [
        { "lane": "text", "from": "parse_1" }
      ]
    }
  ]
}
```

```bash
rocketride start --pipeline ./file-text.pipe
```

**3. Ask Claude to use it.** Open Claude Desktop (configured with the
`mcpServers` block above) and type, with a real path on the machine that runs
the MCP server:

> Use the RocketRide pipeline to read /path/to/report.pdf and summarize it.

Claude discovers the tool, calls it with the file path, gets the file's text
back from your pipeline, and summarizes it.

**4. Inspect resources.** Claude can also list your pipelines and check server
status using MCP resources:

> Show me the available RocketRide pipelines.

This reads `rocketride://pipelines` and returns the list of running tasks.

### SSE Mode

For remote or Docker deployments, the server can run as an HTTP/SSE server instead of stdio:

```bash
pip install rocketride-mcp[sse]
export MCP_API_KEY=your-secret-token
export MCP_ALLOWED_DIR=/path/to/inputs
rocketride-mcp-sse --host 0.0.0.0 --port 8080
```

SSE mode supports Bearer token authentication via the `MCP_API_KEY` environment variable. It is optional when binding localhost, but mandatory for non-loopback binds (the server refuses to start on hosts like `0.0.0.0` without it). The server speaks plain HTTP only, so the token is not encrypted on the way. For clients on another machine, put it behind a TLS proxy and connect with `https://`. The `/health` endpoint is always accessible for monitoring.

`run_pipeline` is disabled unless `MCP_ALLOWED_DIR` is set to an existing directory (only `list_pipelines` stays available). Every caller with `MCP_API_KEY` can read and send any file the server process can read inside `MCP_ALLOWED_DIR`; symlinks are resolved and any path outside that directory is rejected. Point `MCP_ALLOWED_DIR` at a dedicated input directory—never `/` or a directory containing `.env` files, keys, or other secrets.

## Links

- [Documentation](https://docs.rocketride.ai/)
- [GitHub](https://github.com/rocketride-org/rocketride-server)
- [Discord](https://discord.gg/PMXrtenMsY)
- [Contributing](https://github.com/rocketride-org/rocketride-server/blob/develop/CONTRIBUTING.md)

## License

MIT - see [LICENSE](https://github.com/rocketride-org/rocketride-server/blob/develop/LICENSE).
