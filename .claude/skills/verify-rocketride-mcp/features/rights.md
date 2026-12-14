# Rights

Who can do what stays in the SaaS account check. One user, team or org can't reach another's runs or store, and everything the account check refused before, it still refuses, on whichever tool surface the server lists.

## Sub-features

- `p18-runs-isolation`: alice's run and store file are hers; bob (same org, other team) and carol (other org) can't monitor, feed, stop or read them. Body written.
- `p21-rights-unchanged`: the rights matrix over two orgs, two teams, every audience and a scoped key. Body written.

## How to get to it (user POV)

- Each person connects their own app with their own key; a scoped key is what an integration gets for one team.

## Driving it with rrv

Preconditions:

- The baseline fixture (features/README.md).

- **A run and its output.** alice runs the echo pipe with `hello from alice`; the output carries it.
- **A held run.** alice starts the echo pipe with `ttl: 300` and no input; carol and bob each try `monitor`, `send` and `terminate` on its address and get "Access denied: not your control"; alice monitors it, sends to it (output echoes), and terminates it.
- **Store.** alice's `rrv/isolation.txt` (seeded through the SDK, since no MCP tool writes the store today) reads back through MCP for alice and never shows its content to bob or carol.
- **Matrix.** Each deploy is a version with a README added through the SDK (`deploy.add_pipe`, no target), then pointed at its target through MCP (`deploy_to_team`): a version goes live only with a README (piece 4f), and no MCP tool carries one until piece 1's `add_pipe`. alice deploys to `@me`, `@Alpha` and `@org` (allowed) and `@public` unreviewed (refused: not approved for the store). bob to `@Alpha` (refused: not a member) and `@org` (refused: org admins only), to `@Beta` (allowed). `alice_alpha` to `@Beta` (refused), `@Alpha` (allowed). A reviewed version (alice `submit_app`, root `admin_approve`) publishes to `@public`. deploy_list: bob sees alice's `@org`, not `@me` or `@Alpha`; `alice_alpha` doesn't see Beta; carol sees nothing of org A. carol can't read status, versions, or remove alice's `@org` or `@public` deployments (outside the developer namespace); bob can't read alice's `@Alpha` status (no membership) or disable her `@org` deployment (org admins only).

## Gotchas

- Every refusal is matched on its reason (`DENY` in `today.mjs`). If the server changes a message on purpose, change the pattern in the same commit and say so; never widen it to "any error".
- After piece 2, these run through `bin/journeys/ops.mjs`; piece 2 must make them pass on the redesign surface before it merges.
- Search visibility (who sees which pipe in results and counts) is p07, in search.md.
