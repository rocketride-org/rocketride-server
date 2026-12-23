# docs/agents/

Documentation written for AI coding assistants, not people.

> **Using RocketRide from a coding agent?** This folder is the source of the
> bundled docs and of the skills. To run RocketRide, start at the
> [coding-agents start page](https://docs.rocketride.ai/quickstart/coding-agents/)
> or read [llms.txt](https://docs.rocketride.ai/llms.txt).

- **`context/`** — installed verbatim into a workspace's `.rocketride/docs/` by the
  VS Code extension and by `rocketride init`. `client-docs:agent`
  (`scripts/tasks.js` here) packs this folder — the `ROCKETRIDE_*.md` files at
  the root and `stubs/` beneath them — into `docs.zip`, which the engine serves
  at `GET /client/docs`. Everything in `context/` ships, and so do the
  `rocketride-*` skills (see `skills/` below).
  `stubs/` holds the per-assistant pointer files (`CLAUDE.md`, `cursor.mdc`, ...)
  the installer writes next to a workspace's code.
- **`skills/`** — hand-curated pipeline-building skills. `client-docs:agent`
  packs the `rocketride-*` skill folders and `MCP_TOOL_CONTRACT.md` (not this
  folder's README) under `skills/` in `docs.zip`, and `rocketride init` copies
  them into `.claude/skills/` and `.agents/skills/`.
- **`task-battery.md`** — the acceptance test for `context/`: 506 tasks a user
  would hand a coding agent, grouped by category, with the latest doc-coverage
  scoring pass. Run a category against an agent that has only `context/` loaded
  when you change a doc; items it cannot complete are the gaps. Not part of the
  bundle.

This folder is now a plugin root (for Claude Code and Codex), so every file in it goes to each plugin user.

The site does not render this folder. Edit `context/` and rebuild any client
(`./builder client-typescript:build`, `client-python:build`, `vscode:build`)
or run `./builder client-docs:agent` to restage the bundle.
