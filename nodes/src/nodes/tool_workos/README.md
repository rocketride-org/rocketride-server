# tool_workos

A RocketRide tool node that gives an agent read-only access to WorkOS (AuthKit users, organizations, memberships, Directory Sync users, and SSO connections). Pick it for support and admin workflows that need to check which organization a user belongs to, whether an organization's SSO connection is active, or whether a directory user is provisioned.

## About WorkOS

WorkOS provides enterprise authentication and identity primitives — AuthKit user management, Organizations, SAML/OIDC Single Sign-On, and SCIM Directory Sync. Each WorkOS workspace has separate staging (`sk_test_...`) and production (`sk_live_...`) environments.

## What it does

The node has no data lanes and exposes eight read-only WorkOS operations as agent tools. It talks directly to `https://api.workos.com` over the engine's `httpx` client (avoiding extra SDK dependencies), trims responses to minimal fields (omitting `metadata`, `profile_picture_url`, `custom_attributes`, raw IdP payloads, and domain verification tokens), and enforces an optional organization allowlist.

## As a tool

Pipeline agents address these functions as `<node id>.<function>`, where the node id is this node's id in the pipeline (for example `tool_workos_1.workos_users_search` for a node with id `tool_workos_1`).

| Function | Description |
|---|---|
| `workos_check_connection` | List one organization to verify credentials; returns `{ok, environment}`. |
| `workos_users_search` | Search AuthKit users by `email` and/or `organization_id`. Returns `users[{id, email, first_name, last_name, email_verified, created_at}]` and `after`. |
| `workos_user_get` | Fetch one AuthKit user by `user_id`; returns the same fields plus `updated_at`. |
| `workos_organizations_list` | List organizations filtered by `search` and/or `domain`. Returns `organizations[{id, name, domains[]}]` and `after`. |
| `workos_user_memberships` | List a user's organization memberships by `user_id`. Returns `memberships[{organization_id, organization_name, role, status}]` and `after`. |
| `workos_organization_members` | List members of `organization_id` (optional `status`: `active`, `inactive`, `pending`). Returns `members[{user_id, email, role, status}]` and `after`. |
| `workos_directory_users` | List Directory Sync users for required `directory_id` (optional `email`). Returns `users[{id, email, state, groups[]}]` and `after`. |
| `workos_sso_connections` | List SSO connections filtered by `organization_id` and/or `domain`. Returns `connections[{id, name, type, state}]` and `after`. |

Every function returns `success: true` merged with its payload fields on success, or `{success: false, error}` on failure (never raising raw HTTP exceptions to the agent). List calls accept `after` for cursor pagination; all list calls except `workos_user_memberships` also accept `limit` (clamped to `1..100` and capped by `workos.maxResults`). `workos_user_memberships` always uses `workos.maxResults` as its page size.

## Configuration

The node exposes three guardrail settings alongside its WorkOS Agent Connection: keep **Read-only mode** enabled to block future write operations (version 1 ships only the eight read-only tools), optionally restrict **Allowed organizations**, and tune **Max results** (`1–100`, default `25`) to bound list-tool page sizes.

### Allowed organizations

Leave `organizations` empty or whitespace-only to allow every organization reachable by the API key, or pass a comma-separated list of organization IDs such as `org_example_a,org_example_b`. A nonblank separator-only value containing commas and no IDs (such as `, ,`) is rejected at startup instead of falling back to unrestricted access. When set:

- `workos_users_search` without an `organization_id` (or with one outside the allowlist) is refused with an error naming `workos.organizations`.
- `workos_user_get` binds profile disclosure to the matching membership response when WorkOS embeds the complete `user` object (avoiding a second request). When the membership response omits the embedded `user` object, it falls back to a **point-in-time** two-request check (membership lookup followed by `GET /user_management/users/{id}`): WorkOS has no atomic org-scoped user-get endpoint, so if the user's last qualifying membership is revoked between those two requests (including during a `429` retry on the profile request), that in-flight call can still return the user's profile fields. For small allowlists (five or fewer organizations) it queries each allowed organization directly; for larger allowlists it runs a bounded scan and returns an `incomplete_membership_check` error rather than falsely reporting `404` if a cursor remains at the page limit.
- `workos_organization_members` and `workos_sso_connections` for a disallowed `organization_id` return empty lists without calling the list endpoint.
- `workos_directory_users` resolves `GET /directories/{id}` first and returns an empty list if its organization is outside the allowlist or if WorkOS returns `404` (so callers cannot distinguish missing vs disallowed directory IDs; credential and transport failures are still surfaced).
- `workos_organizations_list`, `workos_user_memberships`, and `workos_sso_connections` (when `organization_id` is omitted) filter returned entries to the allowlist and scan ahead across bounded pages (up to 10) so `after` reflects the scoped result stream rather than exposing unfiltered upstream cursors. If the page bound is exhausted while upstream still has a cursor, they return `503 (incomplete_scoped_search)`.

## Authentication

The node declares a `workos` credential type in **Settings → Agent Connections** holding:

- `apiKey` (secret, required): WorkOS API key (`sk_test_...` for staging, `sk_live_...` for production).
- `clientId` (required): WorkOS Client ID (`client_...`).

The node fetches the connection when the pipeline starts and reads no environment variables. HTTP `401` errors name the detected environment (`staging`, `production`, or `unknown`) and point to the connection; HTTP `404` notes the resource was not found in that environment; HTTP `429` retries once honoring numeric `Retry-After` (capped at 60 s, otherwise 1 s + jitter) and returns `{success: false, error}` if still rate-limited.

## Notes

### Experimental

The node is marked `experimental` until verified end to end against a live WorkOS staging environment.

### Endpoints

- `GET /organizations` (query params: `search`, comma-separated `domains`, `limit`, `after`)
- `GET /user_management/users` (query params: `email`, `organization_id`, `limit`, `after`)
- `GET /user_management/users/{id}`
- `GET /user_management/organization_memberships` (query params: `user_id`, `organization_id`, comma-separated `statuses`, `limit`, `after`)
- `GET /directories/{id}` (used to enforce `organizations` allowlist on directory lookups)
- `GET /directory_users` (query params: `directory`, `email`, `limit`, `after` — marked deprecated by WorkOS in favor of `GET /directories/{id}/users`; for teams created on or after 2026-05-01 WorkOS returns `groups: []` by default, and when `groups` is omitted from the payload this node returns `groups: null`)
- `GET /connections` (query params: `organization_id`, `domain`, `limit`, `after`)

## Upstream docs

- [WorkOS API reference](https://workos.com/docs/reference)
- [WorkOS Python SDK](https://github.com/workos/workos-python)

<!-- ROCKETRIDE:GENERATED:PARAMS START -->
<!-- Generated by nodes:docs-generate. Do not edit by hand. -->

## Schema

| Field | Type | Description | Default |
|---|---|---|---|
| `readOnly` | `boolean` | When enabled (the default), any write operation is refused. Version 1 ships only the eight read-only lookup tools. Options: `Yes: read only` (`true`), `No: allow writes` (`false`). | `true` |
| `organizations` | `string` | Comma-separated WorkOS organization IDs (org_...) this node may access. Empty means all organizations reachable by the API key. When set, unscoped user searches are refused and out-of-scope membership, directory, and SSO lookups return empty lists. | `""` |
| `maxResults` | `integer` | Default and maximum number of items returned by list tools (clamped to 1-100; default 25). | `25` |

## Dependencies

- `httpx`

## Source

[<svg viewBox="0 0 16 16" width="15" height="15" fill="currentColor" aria-hidden="true" style="vertical-align:-0.15em;margin-right:0.35em"><path d="M8 0C3.58 0 0 3.58 0 8c0 3.54 2.29 6.53 5.47 7.59.4.07.55-.17.55-.38 0-.19-.01-.82-.01-1.49-2.01.37-2.53-.49-2.69-.94-.09-.23-.48-.94-.82-1.13-.28-.15-.68-.52-.01-.53.63-.01 1.08.58 1.23.82.72 1.21 1.87.87 2.33.66.07-.52.28-.87.51-1.07-1.78-.2-3.64-.89-3.64-3.95 0-.87.31-1.59.82-2.15-.08-.2-.36-1.02.08-2.12 0 0 .67-.21 2.2.82.64-.18 1.32-.27 2-.27.68 0 1.36.09 2 .27 1.53-1.04 2.2-.82 2.2-.82.44 1.1.16 1.92.08 2.12.51.56.82 1.27.82 2.15 0 3.07-1.87 3.75-3.65 3.95.29.25.54.73.54 1.48 0 1.07-.01 1.93-.01 2.2 0 .21.15.46.55.38A8.013 8.013 0 0016 8c0-4.42-3.58-8-8-8z"/></svg> View source](https://github.com/rocketride-org/rocketride-server/tree/develop/nodes/src/nodes/tool_workos)
<!-- ROCKETRIDE:GENERATED:PARAMS END -->
