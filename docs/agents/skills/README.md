# Skills

RocketRide agent skills — hand-curated direction sets that tell an assistant how
to drive a specific connector or workflow.

Skills are authored by hand, not derived from other documentation. A skill is a
set of directions for an agent, so it is written for that reader and reviewed as
such, the same way the sibling `ROCKETRIDE_*.md` files are.

## The pipeline-builder skill set

Five skills that take a plain-language request to a valid, running RocketRide
pipeline — designed so even a weak/cheap model performs reliably, because
verification comes from tools (the engine validates, the run result is the
proof) and from hard process gates, not model intelligence.

| Skill | Owns |
|---|---|
| `rocketride-building-pipelines/` | The orchestrator: lifecycle phases, gate discipline (Waiting = STOP), tool ladder, `GATE_PROTOCOL.md` with the 17 forcing functions |
| `rocketride-designing-pipelines/` | Node selection from the bundled L1 index + DAG wiring with typed lanes (Gates A/B) |
| `rocketride-configuring-pipelines/` | Schema-driven config, anti-pattern checklist, validate + re-validate loop (Gate C), cost approval (Gate C.5) |
| `rocketride-running-pipelines/` | The run lifecycle over the HTTP MCP server (published pipes, uploads to the store, `monitor` for long runs), SDK fallback, Gate D save/publish |
| `rocketride-debugging-pipelines/` | Evidence-first diagnosis: `monitor` snapshot, then the run-log functions (`log.chapters`/`log.read`/`log_traces`/`log_trace`) |

`MCP_TOOL_CONTRACT.md` (this directory) is the contract between the skills and
the HTTP MCP server (`packages/ai/src/ai/modules/mcp/`): the five tools
(`search`, `execute_read`, `execute_write`, `execute_destructive` and
`upload_file`), the functions the skills call through them, `{ok, ...}` result
envelopes, when the server asks first, uploads, long runs, publishing, and the
server gaps the skills make up for. The skills use only names in that file or
names `search` returns. When the MCP server changes, update the contract and the
skills together.

## Install with `rocketride init`

`rocketride init` (both CLIs) installs the `rocketride-*` skills and `MCP_TOOL_CONTRACT.md`
into the workspace, from the docs bundle of the server it connects to:
`.claude/skills/` for Claude Code and `.agents/skills/` for Codex and Cursor.
Each run replaces every `rocketride-*` folder there, as it replaces the
`ROCKETRIDE_*` docs, so a retired skill does not linger; skills you added under
other names are left as they are. Pass `--no-skills` to skip this.
The skills come from the server `init` connects to, so connect only to a server
you trust. `init` refuses the skills when one's frontmatter sets anything but
`name`, `description`, `license`, `compatibility` or `metadata`, so none can set
`allowed-tools` or `hooks`, which would let a coding agent run tools without asking.
Use this or the plugin install below, not both: with both, Claude Code and
Codex may list each skill twice (once from the plugin, once from the workspace).

## Install in Claude Code

This repository is a Claude Code plugin marketplace (`.claude-plugin/marketplace.json`).
The plugin root is `docs/agents/`, so the skills install in place. The plugin also
registers the hosted MCP server (`https://api.rocketride.ai/mcp`) as `rocketride`.

```bash
claude plugin marketplace add rocketride-org/rocketride-server
claude plugin install rocketride@rocketride
```

This is a large monorepo. To check out only the plugin files, add
`--sparse .claude-plugin docs/agents` to the `marketplace add` command.

Self-hosted engines serve the same MCP at `http://localhost:5565/mcp` on the same machine, or at `https://<host>/mcp` behind a TLS proxy for any other host. The plugin registers only the hosted server, so add your own server by hand; see [MCP self-hosting](https://docs.rocketride.ai/connect/mcp/http/self-hosting).

## Install in Codex

The same plugin is listed for Codex (`.agents/plugins/marketplace.json`, plugin
manifest at `docs/agents/.codex-plugin/plugin.json`):

```bash
codex plugin marketplace add rocketride-org/rocketride-server
codex plugin add rocketride@rocketride
```

## Install in other coding agents

Any agent that reads the open `SKILL.md` format (Cursor, GitHub Copilot, Codex,
Claude Code, and others) can take just the five skills with the `skills` installer.
It finds them under `docs/agents/skills/` from the repository root:

```bash
npx skills add rocketride-org/rocketride-server
```

Add `-a <agent>` to choose agents (for example `-a cursor github-copilot`) and
`-y` to skip prompts. Install all five skills together, because they refer to
each other (for example the building skill's `tools/` and the node index in the
designing skill). This installs the skills only; add the MCP server
(`https://api.rocketride.ai/mcp`) in your agent's own MCP settings.

This installer copies skill folders only, so the shared `MCP_TOOL_CONTRACT.md`
(the MCP tools, functions and result shapes) is not included. Read it in this
repository at `docs/agents/skills/MCP_TOOL_CONTRACT.md`. The Claude Code and
Codex plugin installs include everything.

Each skill directory holds `SKILL.md` plus its reference files, worked examples,
and offline shims under `tools/`; the skills point to each other and to
`MCP_TOOL_CONTRACT.md` one level up. The bundled
`LAYER1_NODE_INDEX.json` (corpus-reconciled) regenerates from a live engine via
`rocketride-building-pipelines`' ladder — the engine remains the authority.

Part of the `/client/docs` bundle: `client-docs:agent` packs the `rocketride-*`
folders and `MCP_TOOL_CONTRACT.md` under `skills/` in `docs.zip` (this README is
left out). A new skill folder must be named `rocketride-*` to ship.
