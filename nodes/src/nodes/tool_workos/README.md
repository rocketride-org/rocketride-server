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

Every function returns `success: true` merged with its payload fields on success, or `{success: false, error}` on failure (never raising raw HTTP exceptions to the agent). List calls accept `limit` (clamped to `1..100` and capped by `workos.maxResults`) and `after` for cursor pagination.

## Configuration

| Field | Default | Description |
|---|---|---|
| `readOnly` | `true` | Keeps write operations refused (v1 ships only the eight read-only tools). |
| `organizations` | `""` | Comma-separated organization IDs (`org_...`) the node may access. Empty means all organizations reachable by the API key. |
| `maxResults` | `25` | Default and upper bound for `limit` on list calls (clamped to `1–100`). |

When `organizations` is set:

- `workos_users_search` without an `organization_id` (or with one outside the allowlist) is refused with an error naming `workos.organizations`.
- `workos_user_get` verifies the user belongs to at least one allowed organization.
- `workos_organization_members` and `workos_sso_connections` for a disallowed `organization_id` return empty lists without calling the list endpoint.
- `workos_directory_users` resolves `GET /directories/{id}` first and returns an empty list if its organization is outside the allowlist.
- `workos_organizations_list`, `workos_user_memberships`, and `workos_sso_connections` filter returned entries to the allowlist.

## Authentication

The node declares a `workos` credential type in **Settings → Agent Connections** holding:

- `apiKey` (secret, required): WorkOS API key (`sk_test_...` for staging, `sk_live_...` for production).
- `clientId` (required): WorkOS Client ID (`client_...`).

The node fetches the connection when the pipeline starts and reads no environment variables. HTTP `401` errors name the detected environment (`staging`, `production`, or `unknown`) and point to the connection; HTTP `404` notes the resource was not found in that environment; HTTP `429` retries once honoring numeric `Retry-After` (otherwise 1 s + jitter) and returns `{success: false, error}` if still rate-limited.

## Notes

### Experimental

The node is marked `experimental` until verified end to end against a live WorkOS staging environment.

### Endpoints

- `GET /organizations`
- `GET /user_management/users`
- `GET /user_management/users/{id}`
- `GET /user_management/organization_memberships`
- `GET /directories/{id}`
- `GET /directory_users`
- `GET /connections`

## Upstream docs

- [WorkOS API reference](https://workos.com/docs/reference)
- [WorkOS Python SDK](https://github.com/workos/workos-python)

<!-- ROCKETRIDE:GENERATED:PARAMS START -->
<!-- Generated by nodes:docs-generate. Do not edit by hand. -->

## Schema

- `readOnly` — boolean, default `true`. When enabled (the default), any write operation is refused. Version 1 ships only the eight read-only lookup tools.
- `organizations` — string, default `""`. Comma-separated WorkOS organization IDs (org_...) this node may access. Empty means all organizations reachable by the API key.
- `maxResults` — integer, default `25` (1–100). Default and maximum number of items returned by list tools (clamped to 1-100; default 25).

## Dependencies

- `httpx`

## Source

[<svg viewBox="0 0 16 16" width="15" height="15" fill="currentColor" aria-hidden="true" style="vertical-align:-0.15em;margin-right:0.35em"><path d="M8 0C3.58 0 0 3.58 0 8c0 3.54 2.29 6.53 5.47 7.59.4.07.55-.17.55-.38 0-.19-.01-.82-.01-1.49-2.01.37-2.53-.49-2.69-.94-.09-.23-.48-.94-.82-1.13-.28-.15-.68-.52-.01-.53.63-.01 1.08.58 1.23.82.72 1.21 1.87.87 2.33.66.07-.52.28-.87.51-1.07-1.78-.2-3.64-.89-3.64-3.95 0-.87.31-1.59.82-2.15-.08-.2-.36-1.02.08-2.12 0 0 .67-.21 2.2.82.64-.18 1.32-.27 2-.27.68 0 1.36.09 2 .27 1.53-1.04 2.2-.82 2.2-.82.44 1.1.16 1.92.08 2.12.51.56.82 1.27.82 2.15 0 3.07-1.87 3.75-3.65 3.95.29.25.54.73.54 1.48 0 1.07-.01 1.93-.01 2.2 0 .21.15.46.55.38A8.013 8.013 0 0016 8c0-4.42-3.58-8-8-8z"/></svg> View source](https://github.com/rocketride-org/rocketride-server/tree/develop/nodes/src/nodes/tool_workos)
<!-- ROCKETRIDE:GENERATED:PARAMS END -->
