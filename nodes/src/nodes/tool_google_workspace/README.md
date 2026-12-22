# tool_google_workspace

A RocketRide tool family that exposes Google Calendar, Docs, Drive, Gmail, and Sheets to an agent. Pick the service-specific tool matching the Google Workspace resource the agent must operate, rather than using a general HTTP tool.

## About Google Workspace

Google Workspace is a collection of cloud productivity services including mail, calendars, documents, file storage, and spreadsheets. Organizations use its services for collaboration and administrative work.

## What it does

This parent groups five no-lane tool services: Calendar, Docs, Drive, Gmail, and Sheets, each with an (app) twin (Google Calendar (app), Google Docs (app), Google Drive (app), Gmail (app), Google Sheets (app)) for runs with no one signing in, such as schedules and webhooks. Each service signs in through the shared Google lifecycle, builds only its own Google API client, and registers its own functions. Select a service according to the resource the agent needs; the individual variant READMEs document their service-specific calls in depth.

## As a tool

Each service registers exactly the functions below; the Description column names the service. Pipeline agents address a function as `<node id>.<function>`, where the node id is that service node's id in the pipeline, so two services' `check_connection` never collide. `check_connection` checks that service's configured access and connection. Individual operation arguments and return shapes are exposed in each function's registered schema.

| Function | Description |
|---|---|
| `check_connection` | Google Calendar operation registered by this service. |
| `event_list` | Google Calendar operation registered by this service. |
| `event_get` | Google Calendar operation registered by this service. |
| `event_instances` | Google Calendar operation registered by this service. |
| `freebusy_query` | Google Calendar operation registered by this service. |
| `calendar_list` | Google Calendar operation registered by this service. |
| `calendar_get` | Google Calendar operation registered by this service. |
| `acl_list` | Google Calendar operation registered by this service. |
| `event_create` | Google Calendar operation registered by this service. |
| `event_update` | Google Calendar operation registered by this service. |
| `event_move` | Google Calendar operation registered by this service. |
| `event_quick_add` | Google Calendar operation registered by this service. |
| `calendar_create` | Google Calendar operation registered by this service. |
| `calendar_update` | Google Calendar operation registered by this service. |
| `acl_insert` | Google Calendar operation registered by this service. |
| `acl_delete` | Google Calendar operation registered by this service. |
| `event_delete` | Google Calendar operation registered by this service. |
| `calendar_delete` | Google Calendar operation registered by this service. |
| `check_connection` | Google Docs operation registered by this service. |
| `document_get` | Google Docs operation registered by this service. |
| `document_create` | Google Docs operation registered by this service. |
| `batch_update` | Google Docs operation registered by this service. |
| `text_append` | Google Docs operation registered by this service. |
| `text_replace` | Google Docs operation registered by this service. |
| `image_insert` | Google Docs operation registered by this service. |
| `table_insert` | Google Docs operation registered by this service. |
| `check_connection` | Google Drive operation registered by this service. |
| `file_list` | Google Drive operation registered by this service. |
| `file_search` | Google Drive operation registered by this service. |
| `file_get` | Google Drive operation registered by this service. |
| `file_download` | Google Drive operation registered by this service. |
| `file_export` | Google Drive operation registered by this service. |
| `drives_list` | Google Drive operation registered by this service. |
| `changes_list` | Google Drive operation registered by this service. |
| `file_create` | Google Drive operation registered by this service. |
| `file_update` | Google Drive operation registered by this service. |
| `file_copy` | Google Drive operation registered by this service. |
| `file_move` | Google Drive operation registered by this service. |
| `file_trash` | Google Drive operation registered by this service. |
| `file_untrash` | Google Drive operation registered by this service. |
| `folder_create` | Google Drive operation registered by this service. |
| `permission_list` | Google Drive operation registered by this service. |
| `permission_update` | Google Drive operation registered by this service. |
| `permission_delete` | Google Drive operation registered by this service. |
| `permission_create` | Google Drive operation registered by this service. |
| `file_delete` | Google Drive operation registered by this service. |
| `check_connection` | Gmail operation registered by this service. |
| `message_list` | Gmail operation registered by this service. |
| `message_search` | Gmail operation registered by this service. |
| `message_get` | Gmail operation registered by this service. |
| `message_modify` | Gmail operation registered by this service. |
| `message_batch_modify` | Gmail operation registered by this service. |
| `label_apply` | Gmail operation registered by this service. |
| `label_remove` | Gmail operation registered by this service. |
| `thread_get` | Gmail operation registered by this service. |
| `thread_list` | Gmail operation registered by this service. |
| `label_list` | Gmail operation registered by this service. |
| `label_create` | Gmail operation registered by this service. |
| `label_update` | Gmail operation registered by this service. |
| `label_delete` | Gmail operation registered by this service. |
| `draft_list` | Gmail operation registered by this service. |
| `draft_get` | Gmail operation registered by this service. |
| `draft_create` | Gmail operation registered by this service. |
| `draft_update` | Gmail operation registered by this service. |
| `draft_send` | Gmail operation registered by this service. |
| `draft_delete` | Gmail operation registered by this service. |
| `message_send` | Gmail operation registered by this service. |
| `message_trash` | Gmail operation registered by this service. |
| `message_untrash` | Gmail operation registered by this service. |
| `attachment_get` | Gmail operation registered by this service. |
| `history_list` | Gmail operation registered by this service. |
| `message_delete` | Gmail operation registered by this service. |
| `messages_batchDelete` | Gmail operation registered by this service. |
| `thread_modify` | Gmail operation registered by this service. |
| `thread_trash` | Gmail operation registered by this service. |
| `thread_untrash` | Gmail operation registered by this service. |
| `thread_delete` | Gmail operation registered by this service. |
| `message_archive` | Gmail operation registered by this service. |
| `message_mark_read` | Gmail operation registered by this service. |
| `message_mark_unread` | Gmail operation registered by this service. |
| `message_star` | Gmail operation registered by this service. |
| `message_unstar` | Gmail operation registered by this service. |
| `message_get_body` | Gmail operation registered by this service. |
| `filter_list` | Gmail operation registered by this service. |
| `filter_create` | Gmail operation registered by this service. |
| `filter_delete` | Gmail operation registered by this service. |
| `watch_start` | Gmail operation registered by this service. |
| `watch_stop` | Gmail operation registered by this service. |
| `send_as_list` | Gmail operation registered by this service. |
| `send_as_get` | Gmail operation registered by this service. |
| `send_as_create` | Gmail operation registered by this service. |
| `send_as_update` | Gmail operation registered by this service. |
| `send_as_delete` | Gmail operation registered by this service. |
| `imap_get` | Gmail operation registered by this service. |
| `imap_update` | Gmail operation registered by this service. |
| `pop_get` | Gmail operation registered by this service. |
| `pop_update` | Gmail operation registered by this service. |
| `vacation_get` | Gmail operation registered by this service. |
| `vacation_update` | Gmail operation registered by this service. |
| `forwarding_address_list` | Gmail operation registered by this service. |
| `forwarding_address_create` | Gmail operation registered by this service. |
| `forwarding_address_delete` | Gmail operation registered by this service. |
| `delegate_list` | Gmail operation registered by this service. |
| `delegate_create` | Gmail operation registered by this service. |
| `delegate_delete` | Gmail operation registered by this service. |
| `smime_list` | Gmail operation registered by this service. |
| `smime_set_default` | Gmail operation registered by this service. |
| `smime_delete` | Gmail operation registered by this service. |
| `check_connection` | Google Sheets operation registered by this service. |
| `values_get` | Google Sheets operation registered by this service. |
| `values_batch_get` | Google Sheets operation registered by this service. |
| `spreadsheet_get` | Google Sheets operation registered by this service. |
| `values_update` | Google Sheets operation registered by this service. |
| `values_batch_update` | Google Sheets operation registered by this service. |
| `values_append` | Google Sheets operation registered by this service. |
| `values_clear` | Google Sheets operation registered by this service. |
| `spreadsheet_create` | Google Sheets operation registered by this service. |
| `sheet_add` | Google Sheets operation registered by this service. |
| `sheet_delete` | Google Sheets operation registered by this service. |
| `sheet_duplicate` | Google Sheets operation registered by this service. |
| `sheet_copy_to` | Google Sheets operation registered by this service. |
| `batch_update` | Google Sheets operation registered by this service. |

Write, delete, and sharing calls can be refused by the configured access tier or explicit safety flags. Connection and Google API failures surface through the tool call; call the relevant `check_connection` function when a scope or permission error needs diagnosis.

## Configuration

Name the node's connection and choose the narrowest access level for each service. Each service has its own access setting, so a high level for one does not broaden another service.

| Service | Access setting | Levels (default in bold) | Gate flags |
|---|---|---|---|
| Gmail, Gmail (app) | `gmailAccess` | `readonly`, **`modify`**, `send`, `settings`, `settings_sharing`, `full` | `allowHardDelete` |
| Google Drive, Google Drive (app) | `driveAccess` | `readonly`, **`write`** | `allowPublicSharing`, `allowHardDelete` |
| Google Docs, Google Docs (app) | `docsAccess` | `readonly`, **`write`** | none |
| Google Calendar, Google Calendar (app) | `calendarAccess` | `readonly`, **`write`** | `allowDelete`, `allowPublicSharing` |
| Google Sheets, Google Sheets (app) | `sheetsAccess` | `readonly`, **`write`** | none |

The access setting is node configuration only, never a pipeline parameter: a call cannot raise it. The gate flags are pipeline parameters that a caller may set and an agent may not (`"param": true`, `"tool": false` in each services file). Only an explicit `true` turns a gate on; a value that is not a boolean is refused.

```jsonc
{
  "id": "tool_drive_1",
  "provider": "rocketride.tool_drive",
  "config": { "connection": "Google", "driveAccess": "readonly" },
  "control": [{ "classType": "tool", "from": "agent_rocketride_1" }]
}
```

### Google Calendar

Calendar defaults to the `write` access level; `readonly` allows only event, calendar, ACL, and free/busy reads. Deleting events or calendars remains refused until `allowDelete` is enabled. Public or domain-wide ACL inserts require `allowPublicSharing`; keep both safety flags off unless the agent has an explicit destructive or sharing responsibility.

### Google Docs

Docs defaults to `write`, which permits document creation, text and structural updates. Use `readonly` for an agent that should only read document text and metadata. In particular, reserve `batch_update` for agents that intentionally issue structured Docs update requests.

### Google Drive

Drive defaults to `write`; `readonly` supports listing, metadata, downloading, and export without modifications. Public or external sharing is blocked until `allowPublicSharing` is on. Permanent `file_delete` bypasses Trash and is separately blocked until `allowHardDelete` is on; prefer trashing for recoverable removal.

### Gmail

Gmail defaults to `modify`, permitting reads and organization but not sending. Select `readonly` for an inspection agent, `send` when it must send mail, `settings` or `settings_sharing` only for the corresponding administrative operations, and `full` only when permanent deletion is intended. Even at the full level, hard deletion is blocked until `allowHardDelete` is enabled.

### Google Sheets

Sheets defaults to `write`, covering spreadsheet creation, values operations, sheet structure changes, and batch updates. Select `readonly` when the agent should only retrieve values and metadata.

## Authentication

Gmail, Google Drive, Google Docs, Google Calendar, and Google Sheets take a **Google** connection: the node's config names it (`"connection": "Google"`), and the node holds no credential of its own.

- A person creates the connection on the connection screen (Settings > Agent Connections) by signing in with Google. The connection says which levels of which service it allows, for example `{ "driveAccess": ["readonly"], "sheetsAccess": ["write"] }`. Signing in asks Google for exactly those, and signing in again replaces the grant.
- The connection holds the grant. The server keeps it fresh and hands the node a short-lived access token only; the refresh token never reaches the node. The node asks the server for a new token before the one it holds expires.
- When the pipeline starts, a node whose access level the connection does not allow is refused (reason `not_allowed`, naming the setting and the level). A connection whose sign-in Google does not accept is refused with `sign_in_needed`: sign in again on the connection screen.
- The node acts as the Google account that signed in.

### The (app) services

Gmail (app), Google Drive (app), Google Docs (app), Google Calendar (app) and Google Sheets (app) (`tool_gmail_app`, `tool_drive_app`, `tool_docs_app`, `tool_calendar_app`, `tool_sheets_app`) are for runs with no one signing in: a schedule, a webhook, an app's background work. Each takes a **Google Cloud** connection instead of a sign-in (`"connection": "Google Cloud"`): a Google Cloud service account's JSON key. The same connection serves the Firestore, Cloud Storage and Vertex AI Vector Search nodes, so one key is entered once.

- **Act as user** (`actAsUser`) names the Google Workspace user the node acts for, through the service account's domain-wide delegation: in the Google Workspace Admin console (Security > API controls > Domain-wide delegation), authorize the service account's client ID for the scopes of the node's access level. Gmail (app) always names one: a service account has no mailbox.
- Left empty (every other (app) service), the node acts as the service account itself and reaches only what is shared with the account's email, such as a spreadsheet shared with it.
- The connection reaches everything the service account can, and with domain-wide delegation it can act for every user of the Workspace: provide it only to the people who may do that.
- Each service's access level is the node's setting, as for the sign-in services; the scopes a token is asked for are that level's, and Google refuses a scope the delegation does not authorize when the node first calls.

Each service's `check_connection` reports the node's access level and the scopes it needs, and for a sign-in it checks that the scopes the sign-in granted cover them (`missingScopes` lists any gap).

## Notes

### Separate tool nodes

Calendar, Docs, Drive, Gmail, and Sheets are distinct tool nodes even though they share authentication lifecycle code; an agent tells their functions apart by each node's id.

### Network and certificates

The node connects directly; it does not use a proxy named in the server's environment (`HTTP_PROXY`, `HTTPS_PROXY`).

- **Google API calls** (and, for the (app) services, the key's token endpoint) trust the certifi certificate bundle and ignore `HTTPLIB2_CA_CERTS`.
- The node never refreshes a sign-in itself: the server does, and the node asks the server for the fresh token.

Each pipeline keeps one Google connection per worker thread and access tier, and closes them all when the pipeline ends.

## Upstream docs

- [Google Workspace developer documentation](https://developers.google.com/workspace)

<!-- ROCKETRIDE:GENERATED:PARAMS START -->
<!-- Generated by nodes:docs-generate. Do not edit by hand. -->

## Schema

### Google Calendar (`services.calendar.json`)

| Field | Type | Description | Default |
|---|---|---|---|
| `calendarAccess` | `string` | **Access level**<br/>Calendar scopes to request. readonly: read events, calendars, ACLs, and free/busy only. write: full read/write (create, update, move, quick-add events; manage calendars and ACLs). Deletion additionally requires the allowDelete flag; public/domain-wide ACL sharing requires allowPublicSharing. | `"write"` |
| `allowDelete` | `boolean` | **Allow event / calendar deletion**<br/>When off (the default), event_delete and calendar_delete are refused even at the write tier. Enable only if the agent should be able to permanently delete events and calendars — this is irreversible. | `false` |
| `allowPublicSharing` | `boolean` | **Allow public / domain-wide calendar sharing**<br/>Off by default. When off, acl_insert refuses rules that expose the calendar beyond individual grantees (scopeType 'default' = anyone on the internet, and 'domain' = everyone in a domain). Turn on to allow public or domain-wide sharing. Grants to individual users/groups are not gated. | `false` |

### Google Calendar (app) (`services.calendar_app.json`)

| Field | Type | Description | Default |
|---|---|---|---|
| `actAsUser` | `string` | **Act as user**<br/>The email address of the Google Workspace user this node acts for, such as ana@example.com. The service account needs domain-wide delegation for this node's access in your Google Workspace Admin console. Empty, the node acts as the service account itself and reaches only what is shared with the service account's email. |  |
| `calendarAccess` | `string` | **Access level**<br/>Calendar scopes to request. readonly: read events, calendars, ACLs, and free/busy only. write: full read/write (create, update, move, quick-add events; manage calendars and ACLs). Deletion additionally requires the allowDelete flag; public/domain-wide ACL sharing requires allowPublicSharing. | `"write"` |
| `allowDelete` | `boolean` | **Allow event / calendar deletion**<br/>When off (the default), event_delete and calendar_delete are refused even at the write tier. Enable only if the agent should be able to permanently delete events and calendars — this is irreversible. | `false` |
| `allowPublicSharing` | `boolean` | **Allow public / domain-wide calendar sharing**<br/>Off by default. When off, acl_insert refuses rules that expose the calendar beyond individual grantees (scopeType 'default' = anyone on the internet, and 'domain' = everyone in a domain). Turn on to allow public or domain-wide sharing. Grants to individual users/groups are not gated. | `false` |

### Google Docs (`services.docs.json`)

| Field | Type | Description | Default |
|---|---|---|---|
| `docsAccess` | `string` | **Access level**<br/>Docs scopes to request. readonly: read document text and metadata only. write: full read/write (create documents, append and replace text, insert images and tables, and run arbitrary batchUpdate requests). | `"write"` |

### Google Docs (app) (`services.docs_app.json`)

| Field | Type | Description | Default |
|---|---|---|---|
| `actAsUser` | `string` | **Act as user**<br/>The email address of the Google Workspace user this node acts for, such as ana@example.com. The service account needs domain-wide delegation for this node's access in your Google Workspace Admin console. Empty, the node acts as the service account itself and reaches only what is shared with the service account's email. |  |
| `docsAccess` | `string` | **Access level**<br/>Docs scopes to request. readonly: read document text and metadata only. write: full read/write (create documents, append and replace text, insert images and tables, and run arbitrary batchUpdate requests). | `"write"` |

### Google Drive (`services.drive.json`)

| Field | Type | Description | Default |
|---|---|---|---|
| `driveAccess` | `string` | **Access level**<br/>Drive scopes to request. readonly: list, read metadata, download, and export only. write: full read/write (create, update, copy, move, trash, folders, and sharing). | `"write"` |
| `allowPublicSharing` | `boolean` | **Allow public / external sharing**<br/>Off by default. When off, permission_create refuses anyone-with-link grants and grants to a domain or user outside the account's own domain. Turn on to allow sharing files publicly or with external parties. | `false` |
| `allowHardDelete` | `boolean` | **Allow permanent delete**<br/>Off by default. When off, file_delete (which permanently deletes a file, bypassing Trash and irreversibly) is refused. Turn on to allow permanent deletion; file_trash is the recoverable alternative. | `false` |

### Google Drive (app) (`services.drive_app.json`)

| Field | Type | Description | Default |
|---|---|---|---|
| `actAsUser` | `string` | **Act as user**<br/>The email address of the Google Workspace user this node acts for, such as ana@example.com. The service account needs domain-wide delegation for this node's access in your Google Workspace Admin console. Empty, the node acts as the service account itself and reaches only what is shared with the service account's email. |  |
| `driveAccess` | `string` | **Access level**<br/>Drive scopes to request. readonly: list, read metadata, download, and export only. write: full read/write (create, update, copy, move, trash, folders, and sharing). | `"write"` |
| `allowPublicSharing` | `boolean` | **Allow public / external sharing**<br/>Off by default. When off, permission_create refuses anyone-with-link grants and grants to a domain or user outside the account's own domain. Turn on to allow sharing files publicly or with external parties. | `false` |
| `allowHardDelete` | `boolean` | **Allow permanent delete**<br/>Off by default. When off, file_delete (which permanently deletes a file, bypassing Trash and irreversibly) is refused. Turn on to allow permanent deletion; file_trash is the recoverable alternative. | `false` |

### Gmail (`services.gmail.json`)

| Field | Type | Description | Default |
|---|---|---|---|
| `gmailAccess` | `string` | **Access level**<br/>Gmail scopes to request. readonly: read only. modify: read + label/organize. send: modify + send mail. settings: modify + filters/IMAP/POP/vacation/forwarding. settings_sharing: settings + sendAs/delegation/S⁠MIME. full: complete mailbox access, required for permanent delete. | `"modify"` |
| `allowHardDelete` | `boolean` | **Allow permanent delete**<br/>Enable permanent message/thread deletion (requires full access tier). Disabled by default to protect against accidental data loss. | `false` |

### Gmail (app) (`services.gmail_app.json`)

| Field | Type | Description | Default |
|---|---|---|---|
| `actAsUser` | `string` | **Act as user**<br/>The email address of the Google Workspace user whose mailbox this node acts on, such as ana@example.com. The service account needs domain-wide delegation for this node's access in your Google Workspace Admin console. |  |
| `gmailAccess` | `string` | **Access level**<br/>Gmail scopes to request. readonly: read only. modify: read + label/organize. send: modify + send mail. settings: modify + filters/IMAP/POP/vacation/forwarding. settings_sharing: settings + sendAs/delegation/S⁠MIME. full: complete mailbox access, required for permanent delete. | `"modify"` |
| `allowHardDelete` | `boolean` | **Allow permanent delete**<br/>Enable permanent message/thread deletion (requires full access tier). Disabled by default to protect against accidental data loss. | `false` |

### Google Sheets (`services.sheets.json`)

| Field | Type | Description | Default |
|---|---|---|---|
| `sheetsAccess` | `string` | **Access level**<br/>Sheets scopes to request. readonly: read values and metadata only. write: full read/write (create, update, append, clear, and structure changes such as add/delete/duplicate sheet). | `"write"` |

### Google Sheets (app) (`services.sheets_app.json`)

| Field | Type | Description | Default |
|---|---|---|---|
| `actAsUser` | `string` | **Act as user**<br/>The email address of the Google Workspace user this node acts for, such as ana@example.com. The service account needs domain-wide delegation for this node's access in your Google Workspace Admin console. Empty, the node acts as the service account itself and reaches only what is shared with the service account's email. |  |
| `sheetsAccess` | `string` | **Access level**<br/>Sheets scopes to request. readonly: read values and metadata only. write: full read/write (create, update, append, clear, and structure changes such as add/delete/duplicate sheet). | `"write"` |

## Dependencies

- `google-api-python-client`
- `google-auth`
- `google-auth-oauthlib`
- `google-auth-httplib2`
- `PySocks`
- `idna` `>=3.15`
- `protobuf` `>=5.29.6`

## Source

[<svg viewBox="0 0 16 16" width="15" height="15" fill="currentColor" aria-hidden="true" style="vertical-align:-0.15em;margin-right:0.35em"><path d="M8 0C3.58 0 0 3.58 0 8c0 3.54 2.29 6.53 5.47 7.59.4.07.55-.17.55-.38 0-.19-.01-.82-.01-1.49-2.01.37-2.53-.49-2.69-.94-.09-.23-.48-.94-.82-1.13-.28-.15-.68-.52-.01-.53.63-.01 1.08.58 1.23.82.72 1.21 1.87.87 2.33.66.07-.52.28-.87.51-1.07-1.78-.2-3.64-.89-3.64-3.95 0-.87.31-1.59.82-2.15-.08-.2-.36-1.02.08-2.12 0 0 .67-.21 2.2.82.64-.18 1.32-.27 2-.27.68 0 1.36.09 2 .27 1.53-1.04 2.2-.82 2.2-.82.44 1.1.16 1.92.08 2.12.51.56.82 1.27.82 2.15 0 3.07-1.87 3.75-3.65 3.95.29.25.54.73.54 1.48 0 1.07-.01 1.93-.01 2.2 0 .21.15.46.55.38A8.013 8.013 0 0016 8c0-4.42-3.58-8-8-8z"/></svg> View source](https://github.com/rocketride-org/rocketride-server/tree/develop/nodes/src/nodes/tool_google_workspace)
<!-- ROCKETRIDE:GENERATED:PARAMS END -->
