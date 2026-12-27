# OneDrive tool node (`tool_onedrive`)

Exposes the Microsoft Graph drive API as agent tools: list and search files
and folders, read metadata, download and upload content, create folders,
copy/move/rename items, trash/restore, and manage sharing (links and
permission grants). Operates on the acting user's OneDrive.

**OneDrive** (`tool_onedrive`) takes a Microsoft 365 connection in either of
its modes (`"credentialModes": ["user", "app"]`): it acts as the person who
signed in, or as an Entra app for the one user the connection names. The
tools are the same in both modes.

## What it does

An agent-invocable tool node — no data flows through lanes. Each operation is
a `@tool_function` an agent calls on demand. Operational targets (item path
or id, folder, permission id) are always tool-call parameters, never node
config. Outputs are cleaned shapes (`id`, `name`, `size`, `webUrl`,
`folder`/`file`, `lastModifiedDateTime`, `parentReference.path`), not raw
Graph JSON.

Items are addressed by either a drive-relative path (`'Reports/q3.pdf'`) or a
drive item id — whichever the caller has on hand. The rule (shared
`looks_like_item_id()` in `client.py`): the literal `root`, or a value that is
**15+ characters drawn only from `[A-Za-z0-9!]`** (Graph item ids look like
`01BYE5RZ6QN3ZWBTUFOFD3GSPGOHDJD36K`), is treated as an item id; anything else
— including a bare root-level filename such as `report.pdf` — is treated as a
path under the drive root.

## Configuration

| Field | Notes |
|-------|-------|
| `connection` | The node's Microsoft 365 connection, by name, in either mode. See Setup. |
| `onedriveAccess` | `readonly` or `write` (default). Resolved by the shared `ONEDRIVE` spec in `core/microsoft_access.py`; scopes are never hand-entered. Node configuration, never a per-call parameter. The connection must allow the level, in either mode. |
| `allowPublicSharing` | Off by default. Gates anonymous sharing links and invites to non-individual recipients. Node configuration, never a per-call parameter. |
| `allowHardDelete` | Off by default. Gates `onedrive_permanently_delete`; trash/restore are always available. Node configuration, never a per-call parameter. |

### Access tiers → scopes

| Tier | Scope | Capability |
|------|-------|------------|
| `readonly` | `Files.Read` | list, search, read metadata, and download only |
| `write` | `Files.ReadWrite` (the sign-in also asks for `User.ReadBasic.All`) | full read/write (default); the optional directory scope backs the invite gate and is unavailable to personal accounts |

### Gate flags

- **`allowPublicSharing`**: off by default. When off, `onedrive_create_sharing_link`
  refuses `scope="anonymous"` links, and `onedrive_invite` looks up every
  recipient in the directory (`GET /users/{email}`) and refuses the whole
  invite if any recipient fails to resolve to an individual directory user —
  distribution lists and unresolvable addresses included. Fails closed: a
  lookup permission error is treated the same as a non-user address.
- **`allowHardDelete`**: off by default. When off, `onedrive_permanently_delete`
  is refused; `onedrive_trash` is always available as the recoverable
  alternative (see the `onedrive_restore` limit below).

## Tools

- **Read:** `onedrive_list_items` (a folder's children), `onedrive_search`,
  `onedrive_get_metadata`, `onedrive_download` (inline base64 ≤ 1 MiB, else a
  `downloadUrl`).
- **Write:** `onedrive_upload` (simple PUT ≤ 4 MB, else a chunked resumable
  session), `onedrive_create_folder`, `onedrive_copy`, `onedrive_move`,
  `onedrive_rename`.
- **Trash / restore / delete (write):** `onedrive_trash`, `onedrive_restore`,
  `onedrive_permanently_delete` (gated by `allowHardDelete`).
- **Sharing (write):** `onedrive_create_sharing_link` (gated by
  `allowPublicSharing` for anonymous links), `onedrive_list_permissions`
  (read-only), `onedrive_invite` (gated by `allowPublicSharing`; recipients
  must resolve to individual directory users otherwise), `onedrive_delete_permission`.
- **Diagnostics:** `onedrive_check_connection` probes Graph and, in the
  user mode, checks that the scopes the sign-in granted cover the configured
  access level.

## Setup

OneDrive takes a **Microsoft 365** connection, named in its config. The
config is the same in both of the connection's modes, and names no user:

```jsonc
"config": { "connection": "Microsoft 365", "onedriveAccess": "write" }
```

The connection says which levels of `onedriveAccess` it allows. When the
pipeline starts, a node whose `onedriveAccess` the connection does not allow
is refused (reason `not_allowed`), in either mode. The connection's **Sign
in** setting picks the mode:

- **Sign in as a user** (`user`): a person creates the connection on the
  connection screen (Settings > Agent Connections) and signs in with
  Microsoft there. Signing in asks Microsoft for exactly the delegated scopes
  of the levels the connection allows. The server keeps the sign-in fresh and
  hands the node a short-lived access token only. The node acts as the person
  who signed in (`/me`).
- **App registration** (`app`): the connection holds an Entra app's Tenant ID,
  Client ID and Client secret, and the one user the app acts for (Act as user
  (UPN), `userPrincipalName`). The node trades the secret for a Graph token
  itself on its first Graph request, and acts as that user
  (`/users/{upn}`). A connection that names no Act as user is refused at the
  start: every OneDrive call targets one user's drive.

The Graph permissions differ by mode:

| Mode | Tier | Graph permission | Invite directory lookup (`allowPublicSharing` off) |
|-----------|------|------------------|-----------------------------------------------------|
| `user` (delegated, asked for by the sign-in) | `readonly` | `Files.Read` | none: invites need `write` |
| `user` (delegated, asked for by the sign-in) | `write` | `Files.ReadWrite` | `User.ReadBasic.All` (unavailable to personal accounts) |
| `app` (application, admin consent) | `readonly` | `Files.Read.All` | `User.Read.All` |
| `app` (application, admin consent) | `write` | `Files.ReadWrite.All` | `User.Read.All` |

Application permissions always require admin consent. The directory-lookup
permission is only needed when `allowPublicSharing` is off and the agent calls
`onedrive_invite`; without it the invite fails closed with a hint naming the
missing scope. See the parent README's Authentication section for the
connection and both modes.

## Limits

- `onedrive_copy` runs asynchronously on Graph's side; the tool returns once
  the copy is accepted, not once it completes.
- `onedrive_upload` chunks large files at 5 MiB per PUT to the resumable
  upload session, per Graph's recommended chunk size.
- Rate limits are per Entra app / tenant; the node retries `429`/`5xx` with
  exponential backoff (chunked-upload PUTs included — they are idempotent by
  `Content-Range`).
- `onedrive_restore` is **OneDrive Personal only** — Microsoft Graph does not
  support `POST /drive/items/{id}/restore` for work or school accounts.
  The tool is refused up front in the connection's app mode; a work/school
  account signed in through the user mode surfaces Graph's own error. Use the
  OneDrive web recycle bin instead.

## Examples

An agent uploads a report, then shares it with a named colleague:

```text
onedrive_upload  { "path": "Reports/q3.pdf", "content_base64": "..." }
onedrive_invite  { "item": "Reports/q3.pdf", "emails": ["alex@contoso.com"],
                    "role": "read" }
```

## Upstream docs

- Microsoft Graph OneDrive API: https://learn.microsoft.com/en-us/graph/api/resources/onedrive
- DriveItem: https://learn.microsoft.com/en-us/graph/api/resources/driveitem
- Upload large files: https://learn.microsoft.com/en-us/graph/api/driveitem-createuploadsession
- Sharing: https://learn.microsoft.com/en-us/graph/api/driveitem-createlink

## Troubleshooting

- **Scope / 403 errors:** call `onedrive_check_connection`; if scopes are
  missing, allow the level on the Microsoft 365 connection and sign in again
  there (user mode), or grant and consent the Entra app permission (app
  mode).
- **Start refused `not_allowed`:** the connection does not allow the node's
  `onedriveAccess`, in either mode.
- **Start refused: the connection names no user to act as:** the connection
  is in the app mode and has no Act as user; give it the user principal name
  of the user whose drive the node works on.
- **Start refused `sign_in_needed`:** Microsoft does not accept the
  connection's sign-in (user mode); sign in again on the connection screen.
- **`onedriveAccess` is read-only:** write tools raise `MicrosoftAccessError`;
  raise `onedriveAccess` to `write`.
- **Sharing/invite refused:** anonymous links, and invites to any recipient
  that doesn't resolve to an individual directory user (including a lookup
  permission error), need `allowPublicSharing` enabled; permanent delete needs
  `allowHardDelete` enabled.
- **Item not found:** confirm whether the caller meant a path or an item id —
  a value without `/` is always treated as an item id, never a bare
  root-level filename.

<!-- ROCKETRIDE:GENERATED:PARAMS START -->
<!-- ROCKETRIDE:GENERATED:PARAMS END -->
