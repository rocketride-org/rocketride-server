# Conformance and real apps

The server follows the MCP protocol as the official conformance suite checks it, and works end to end in the apps people use.

## Sub-features

- `p19-conformance`: `@modelcontextprotocol/conformance` 0.1.16 `server` against both engines' `/mcp`, judged against `bin/conformance-baseline.yaml`. Body written.
- `p20-real-apps`: Claude web, ChatGPT and Manufact end to end. Not scheduled: Manufact is out for now and hosted apps need a public address and sign-in.

## How to get to it (user POV)

- Any MCP client connects to `/mcp`; the suite is a scripted client that probes protocol behavior.

## Driving it with rrv

Preconditions:

- Both engines are up; the conformance proxy port is free.

- **Suite.** For each engine, a local proxy adds the caller's bearer (the suite has no header option) and passes every other header, `Host` and `Origin` included, unchanged; the suite runs with `--expected-failures` and its per-scenario output goes to `conformance-<engine>/`. Pass means exit 0: no unexpected failure and no stale baseline entry.
- **Baseline.** Only scenarios that need the suite's reference server (its test tools, `test://` resources, prompts) or capabilities RocketRide doesn't declare are listed, each with its reason.

## Gotchas

- `dns-rebinding-protection` passes from piece 2: an engine bound to loopback refuses a foreign `Host` (421) or `Origin` (403) and accepts loopback names on any port, which is what the proxy forwards. A deployed engine is not checked. It must never be added to the baseline.
- A scenario that starts passing makes the run fail as a stale baseline entry; remove it from the baseline in the same change.
- Hosted apps (Claude web, ChatGPT) stay manual checks for Dylan, recorded in each PR with the app and date.
