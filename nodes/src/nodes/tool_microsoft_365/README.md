# tool_microsoft_365

A RocketRide tool family that exposes Excel, OneDrive, Outlook Calendar, Outlook Mail, and Word to an agent. Use the service whose resource the agent needs, rather than a general HTTP tool.

## About Microsoft 365

Microsoft 365 is Microsoft's cloud productivity suite, bundling Word, Excel, Outlook, and OneDrive with Exchange and SharePoint under one subscription. Organizations use it for document authoring, spreadsheets, email, calendaring, and file storage, accessed from desktop, web, and mobile clients. The Microsoft Graph API exposes these services under one authentication and permissions model.

## What it does

This parent groups five no-lane tool services: Excel, OneDrive, Outlook Calendar, Outlook Mail, and Word. OneDrive, Outlook Calendar, Outlook Mail, and Word each have an "(app)" twin (OneDrive (app), and so on) that offers the same tools and acts as an Entra app; Excel has none, since Graph's workbook API does not support app-only tokens. Each service authenticates through the shared Microsoft Graph credential and request machinery in `graph_client.py`, builds only its own Graph client, and registers `<service>_*` functions as agent tools. Operational targets (file path/id, message id, event id) are always tool-call parameters, never node config, and outputs are cleaned shapes rather than raw Graph JSON. Select a service according to the Microsoft 365 resource the agent needs.

## As a tool

Each service registers exactly the functions below, every name prefixed with the service name; `<service>_check_connection` checks that service's configured access and connection. Individual operation arguments and return shapes are exposed in each function's registered schema.

### Excel

| Function | Description |
|---|---|
| `excel_list_worksheets` | List a workbook's worksheets (tabs). |
| `excel_read_range` | Read values/formulas in one A1 range. |
| `excel_read_used_range` | Read a worksheet's populated area. |
| `excel_update_range` | Overwrite values in an A1 range. |
| `excel_clear_range` | Clear an A1 range's contents. |
| `excel_add_worksheet` | Add a new worksheet (tab). |
| `excel_list_tables` | List a workbook's tables. |
| `excel_read_table` | Read every row of a table. |
| `excel_add_table` | Create a table over an A1 range. |
| `excel_add_table_rows` | Append rows to a table. |
| `excel_add_chart` | Add a chart plotting a source range. |
| `excel_calculate` | Full recalculation of the workbook. |
| `excel_create_workbook` | Create a new blank `.xlsx` workbook. |
| `excel_check_connection` | Diagnostics — connection and scope coverage. |

### OneDrive

| Function | Description |
|---|---|
| `onedrive_list_items` | List a folder's items (root by default). |
| `onedrive_search` | Search files and folders by name/content. |
| `onedrive_get_metadata` | Read one item's metadata. |
| `onedrive_download` | Download content (inline base64 ≤ 1 MiB, else a `downloadUrl`). |
| `onedrive_upload` | Upload/overwrite a file (chunked above 4 MB). |
| `onedrive_create_folder` | Create a folder inside a parent folder. |
| `onedrive_copy` | Copy a file or folder (async). |
| `onedrive_move` | Move an item to another folder. |
| `onedrive_rename` | Rename an item in place. |
| `onedrive_trash` | Move an item to the recycle bin. |
| `onedrive_restore` | Restore a trashed item. OneDrive Personal only (Graph limitation): refused by OneDrive (app); work/school accounts get Graph's error. |
| `onedrive_permanently_delete` | Permanently delete an item (gated). |
| `onedrive_create_sharing_link` | Create a view/edit sharing link (anonymous scope gated). |
| `onedrive_list_permissions` | List sharing permissions on an item. |
| `onedrive_invite` | Invite people by email (non-individual recipients gated via directory lookup). |
| `onedrive_delete_permission` | Revoke a sharing permission. |
| `onedrive_check_connection` | Diagnostics — connection and scope coverage. |

### Outlook Calendar

| Function | Description |
|---|---|
| `outlook_calendar_list_events` | List events in a window (recurring series expanded). |
| `outlook_calendar_get_event` | Get a single event by id. |
| `outlook_calendar_create_event` | Create an event, optionally inviting attendees (write tier). |
| `outlook_calendar_update_event` | Update an event — only provided fields change (write tier). |
| `outlook_calendar_delete_event` | Delete an event (write tier). |
| `outlook_calendar_respond` | Respond to a meeting invitation (write tier). |
| `outlook_calendar_find_meeting_times` | Suggest meeting times for a set of attendees. |
| `outlook_calendar_get_schedule` | Get free/busy schedule information for mailboxes. |
| `outlook_calendar_list_calendars` | List the mailbox's calendars. |
| `outlook_calendar_create_calendar` | Create a new calendar (write tier). |
| `outlook_calendar_delta_sync` | Incrementally sync a calendar view via a caller-provided delta link. |
| `outlook_calendar_check_connection` | Diagnostics — connection and scope coverage. |

### Outlook Mail

| Function | Description |
|---|---|
| `outlook_mail_list_messages` | List a folder's messages (inbox by default), search or OData filter. |
| `outlook_mail_get_message` | Get one message with its full body (HTML converted to readable text), capped at 50,000 characters. |
| `outlook_mail_send_message` | Send an email immediately (send/modify tier). |
| `outlook_mail_create_draft` | Create a draft message (modify tier). |
| `outlook_mail_reply` | Reply to the sender only (send/modify tier). |
| `outlook_mail_reply_all` | Reply to all recipients (send/modify tier). |
| `outlook_mail_forward` | Forward to new recipients (send/modify tier). |
| `outlook_mail_move_message` | Move a message to another folder (modify tier). |
| `outlook_mail_set_read` | Mark a message read/unread (modify tier). |
| `outlook_mail_set_categories` | Replace a message's category labels (modify tier). |
| `outlook_mail_delete_message` | Soft delete — move to Deleted Items (modify tier). |
| `outlook_mail_permanently_delete` | Permanently delete (modify tier + `allowHardDelete` gate). |
| `outlook_mail_list_folders` | List the mailbox's mail folders. |
| `outlook_mail_create_folder` | Create a mail folder (modify tier). |
| `outlook_mail_list_attachments` | List attachment metadata on a message. |
| `outlook_mail_get_attachment` | Download an attachment's content (base64), capped at 10 MiB. |
| `outlook_mail_add_attachment` | Attach a file to a draft message (modify tier). |
| `outlook_mail_check_connection` | Diagnostics — connection and scope coverage. |

### Word

| Function | Description |
|---|---|
| `word_read_text` | Read a document's paragraph and table-cell text, newline-joined. |
| `word_create_document` | Create a new `.docx` from a list of paragraph texts. |
| `word_append_text` | Append paragraphs to the end of a document. |
| `word_replace_text` | Find/replace text across paragraphs and table cells; returns the replacement count. |
| `word_export_pdf` | Convert to PDF and upload it beside the source. |
| `word_check_connection` | Diagnostics — connection and scope coverage. |

Write, delete, and sharing calls can be refused by the configured access tier or explicit safety flags. Connection and Graph API failures surface through the tool call; call the relevant `check_connection` function when a scope or permission error needs diagnosis.

## Configuration

Name the node's connection and choose the narrowest access level for each service. Each service has its own access setting, so a high level for one does not broaden another service.

| Service | Access setting | Levels (default in bold) | Gate flags |
|---|---|---|---|
| Excel | `excelAccess` | `readonly`, **`write`** | none |
| OneDrive, OneDrive (app) | `onedriveAccess` | `readonly`, **`write`** | `allowPublicSharing`, `allowHardDelete` |
| Outlook Calendar, Outlook Calendar (app) | `outlookCalendarAccess` | `readonly`, **`write`** | none |
| Outlook Mail, Outlook Mail (app) | `outlookMailAccess` | `readonly`, `send`, **`modify`** | `allowHardDelete` |
| Word, Word (app) | `wordAccess` | `readonly`, **`write`** | none |

The access level and the safety flags (`allowHardDelete`, `allowPublicSharing`) are the node's configuration, read once when the pipeline starts, not per-call parameters: a call cannot raise the level or turn a flag on, and a call that passes one is refused. Only a flag that is explicitly on enables its operation. A level that is never set takes the service's default above; an empty one is `readonly`, and a level the service does not offer fails the node's start.

```jsonc
{
  "id": "tool_outlook_mail_1",
  "provider": "rocketride.tool_outlook_mail",
  "config": { "connection": "Microsoft 365", "outlookMailAccess": "send" },
  "control": [{ "classType": "tool", "from": "agent_rocketride_1" }]
}
```

### Excel

Excel defaults to the `write` access level; `readonly` refuses the mutating tools node-side. Both levels ask for the same delegated `Files.ReadWrite` scope: Graph's workbook API accepts no narrower scope and documents application-only tokens as not supported, so Excel is a sign-in service only. There are no destructive gate flags.

### OneDrive

OneDrive defaults to `write`; `readonly` supports listing, search, metadata, and download without modification. Public or non-individual-recipient sharing is refused until `allowPublicSharing` is on: with it off, `onedrive_invite` resolves every recipient against the directory and fails closed on any recipient (or lookup error) that isn't an individual user. Permanent delete bypasses the recycle bin and stays refused until `allowHardDelete` is on; prefer `onedrive_trash` for recoverable removal.

### Outlook Calendar

Outlook Calendar defaults to `write`; `readonly` allows only event/calendar reads, meeting-time suggestions, free/busy schedules, and delta-sync. There are no destructive gate flags — unlike Outlook Mail's hard-delete flag, event deletion needs only the `write` tier.

### Outlook Mail

Outlook Mail defaults to `modify`, the level needed for drafts, moves, organizing, and attachments; `send` adds only sending and replying (`Mail.Send`) without `Mail.ReadWrite`, and `readonly` allows reads only. Permanent deletion stays refused until `allowHardDelete` is on; with it off, `outlook_mail_delete_message` still moves messages to Deleted Items.

### Word

Word defaults to `write`; `readonly` allows only `word_read_text`. There are no destructive gate flags — every write is a read-modify-write round trip guarded by Graph's own `If-Match` precondition rather than a node-side gate.

## Authentication

Every service authenticates through the shared Microsoft Graph credential and request machinery in `graph_client.py`: the one copy every service's `client.py` binds via `functools.partial`. Scope diagnostics (`scope_report`) back each service's `check_connection` tool and the check a call makes before its first Graph request (`require_granted`), so the two cannot drift. Requests retry `429`/`5xx` with exponential backoff; permission `401`/`403` and other errors fail fast with an agent-readable message. The node holds no credential of its own: each service takes a connection, named in its config.

### Sign-in services (Excel, OneDrive, Outlook Calendar, Outlook Mail, Word)

These take a **Microsoft 365** connection (`"connection": "Microsoft 365"`) and act as the person who signed in (Graph's `/me`).

- A person creates the connection on the connection screen (Settings > Agent Connections) by signing in with Microsoft. The connection says which levels of which service it allows, for example `{ "onedriveAccess": ["readonly"], "outlookMailAccess": ["send"] }`. Signing in asks Microsoft for exactly those delegated scopes, and signing in again replaces the grant. OneDrive's `write` level also asks for `User.ReadBasic.All`, for the invite gate's directory lookup; a personal account cannot grant it, and the invite gate then fails closed.
- The connection holds the grant. The server keeps it fresh and hands the node a short-lived access token only; the refresh token never reaches the node. The node asks the server for a new token before the one it holds expires.
- When the pipeline starts, a node whose access level the connection does not allow is refused (reason `not_allowed`, naming the setting and the level). A connection whose sign-in Microsoft does not accept is refused with `sign_in_needed`: sign in again on the connection screen.
- A call checks once that the sign-in's granted scopes cover the node's level, and refuses with the missing scopes when they do not.

### (app) services (OneDrive (app), Outlook Calendar (app), Outlook Mail (app), Word (app))

These take a **Microsoft 365 users (app)** connection and act as an Entra app (client credentials) on behalf of the user the node's Acting User names (`userPrincipalName`; Graph's `/users/{upn}`).

```jsonc
{
  "id": "tool_outlook_mail_1",
  "provider": "rocketride.tool_outlook_mail_app",
  "config": { "connection": "Microsoft 365 users app", "userPrincipalName": "alex@contoso.com", "outlookMailAccess": "send" },
  "control": [{ "classType": "tool", "from": "agent_rocketride_1" }]
}
```

Register the app in the Entra admin center (`entra.microsoft.com` > App registrations) and grant it the Graph application permission each service needs, with admin consent. The connection (Settings > Agent Connections), kept encrypted in the server's keyring, holds the app registration's tenant (its Directory ID or a domain such as `contoso.onmicrosoft.com`), its client ID and a client secret, and the **users** (user principal names) it allows. A connection's list may hold a pattern (`*@contoso.com`): it allows every acting user it matches.

- The node fetches the tenant, client ID and secret when the pipeline starts, and signs in with them itself, as an app, at `login.microsoftonline.com`, on its first Graph request: a secret that Microsoft does not accept passes the start and fails that request. A connection changed later is used when the node next starts.
- `userPrincipalName` must be a user the connection allows, written as the connection lists it and with no spaces around it; the node refuses to start otherwise (`not_allowed`). A name holding `/`, `?`, a backslash, whitespace or a control character is refused at start: no directory writes a name that way, and the name is written into the Graph path (`/users/<name>`). A name with other characters a URL reserves is sent encoded, so a guest's user principal name (which holds `#EXT#`) works as it is written.
- The app's permissions are its application roles, not a scope list: `check_connection` finds a missing one through its live Graph probe.

## Notes

### Excel

- Every call is sessionless — no persisted workbook session (`workbook-session-id`) is opened or closed. Graph fully supports this; the tradeoff is one extra recalculation round trip per call versus a session, deferred until usage shows the need for sessions.
- `excel_create_workbook` writes a minimal blank workbook (one empty "Sheet1"); it does not clone an existing file or template.
- Range/table operations use A1 notation and Graph's workbook function addressing; very large reads should be paged by range.
- Troubleshooting: scope/403 errors — call `excel_check_connection`; if scopes are missing, allow the level on the Microsoft 365 connection and sign in again there. `excelAccess` is read-only — write tools raise `MicrosoftAccessError`; raise `excelAccess` to `write`. Empty `values` — the range may be outside the used range, or the file path/sheet name may not match exactly; call `excel_list_worksheets` to confirm names.

### OneDrive

- `onedrive_copy` runs asynchronously on Graph's side; the tool returns once the copy is accepted, not once it completes.
- `onedrive_upload` chunks large files at 5 MiB per PUT to the resumable upload session, per Graph's recommended chunk size.
- `onedrive_restore` is OneDrive Personal only — Microsoft Graph does not support restore for work or school accounts. OneDrive (app) refuses it up front; a work/school account signed in to OneDrive surfaces Graph's own error. Use the OneDrive web recycle bin instead.
- Troubleshooting: scope/403 errors — call `onedrive_check_connection`. Sharing/invite refused — anonymous links, and invites to any recipient that doesn't resolve to an individual directory user (including a lookup permission error), need `allowPublicSharing` enabled; permanent delete needs `allowHardDelete` enabled. Item not found — confirm whether the caller meant a path or an item id; a value without `/` is always treated as an item id, never a bare root-level filename.

### Outlook Calendar

- `outlook_calendar_create_event` / `outlook_calendar_update_event` accept `start`/`end` as either a plain `'YYYY-MM-DDTHH:MM:SS'` string (wrapped as UTC) or an already-shaped `{dateTime, timeZone}` object.
- `attendees` invites are sent by Graph itself as part of creating/updating the event — the `write` tier gates the Graph call, not a separate "send" step.
- `outlook_calendar_find_meeting_times` needs a delegated (signed-in user) context on Microsoft's side and may not be supported by Outlook Calendar (app).
- `outlook_calendar_delta_sync` takes `start`/`end` on the first call; pass the returned `delta_link` back in on subsequent calls to fetch only what changed. Only a link of the shape the first call returns is sent: https on `graph.microsoft.com`, path `/v1.0/me/calendarView/delta` for Outlook Calendar, or `/v1.0/users/<user>/calendarView/delta` for Outlook Calendar (app), for a user the Microsoft 365 users (app) connection allows. Any other link is refused. One call follows Graph's pages up to 50; past that it returns `next_link` with `delta_link` null, and passing `next_link` back as `delta_link` fetches the rest.
- Troubleshooting: scope/403 errors — call `outlook_calendar_check_connection`. `outlookCalendarAccess` is `readonly` — every write tool raises `MicrosoftAccessError`; raise `outlookCalendarAccess` to `write`. `outlook_calendar_find_meeting_times` fails in Outlook Calendar (app) — this endpoint needs a delegated (signed-in user) context; use Outlook Calendar, or `outlook_calendar_get_schedule` instead.

### Outlook Mail

- `outlook_mail_list_messages`'s `query` is treated as a full-text `$search` term unless it starts as an OData filter expression (after any leading `(` or `not`: a property, an operator `eq`/`ne`/`gt`/`lt`/`ge`/`le` and a literal, as in `isRead eq false`, or `startswith(`, `endswith(`, `contains(`, `<collection>/any(`), in which case it is passed through as `$filter`. A search such as `réunion le lundi` stays a search. A short query that has that shape, an unaccented word, an operator and a number or `true`/`false`/`null` (`rapport le 12`), is still sent as `$filter` and Graph rejects it with HTTP 400; reword it (`rapport du 12`).
- `outlook_mail_add_attachment` only works against a draft message — create one with `outlook_mail_create_draft` first.
- Troubleshooting: scope/403 errors — call `outlook_mail_check_connection`. `outlookMailAccess` is `readonly` — every write/send tool raises `MicrosoftAccessError`; raise `outlookMailAccess` to `send` or `modify`. `outlookMailAccess` is `send` but drafts/moves/attachments are refused — the `send` level lacks `Mail.ReadWrite`; raise `outlookMailAccess` to `modify`. Permanent delete refused — needs `allowHardDelete` enabled; `outlook_mail_delete_message` (soft delete to Deleted Items) is always available at the `modify` tier.

### Word

- Concurrency: round-trip edits (`word_append_text`, `word_replace_text`) use `If-Match`; a stale eTag (someone else edited the file since it was downloaded) surfaces as a `GraphError` naming the conflict. The tool does not retry automatically — re-read with `word_read_text` and retry the edit. `word_create_document` sends no `If-Match` — nothing to conflict with yet.
- `word_replace_text` scans each paragraph's original, never-mutated text exactly once, so a `replace` value containing `find` cannot double-count. Paragraphs with zero matches are left completely untouched. A paragraph is replaced per run group (contiguous plain runs, and each hyperlink's runs on their own): a group with a match gets its new text written into its first run with every other run in the group blanked, so that run's formatting wins for the group. Link text stays inside its link; a match that crosses a link's edge is not replaced. Pictures and page breaks in a replaced run are kept. Both `word_replace_text` and `word_read_text` visit top-level tables only (a nested table is skipped), and a merged cell once.
- `word_export_pdf` relies on Graph's server-side format conversion (`?format=pdf`); very large or exotic documents may take longer to convert or fail conversion upstream.
- Troubleshooting: scope/403 errors — call `word_check_connection`. `wordAccess` is read-only — raise `wordAccess` to `write`. Conflict / 409 / 412 errors — the file changed since it was downloaded; call `word_read_text` to get the current content and retry the edit. `word_replace_text` returns 0 — confirm the exact text; `find` is a literal (case-sensitive) substring match, not a regex.

### Rate limits

All five services are subject to per Entra app / tenant rate limits; the node retries `429`/`5xx` responses with exponential backoff.

## Upstream docs

- Microsoft Graph Excel API: https://learn.microsoft.com/en-us/graph/api/resources/excel
- Workbook range: https://learn.microsoft.com/en-us/graph/api/range-get
- Workbook tables: https://learn.microsoft.com/en-us/graph/api/resources/table
- Microsoft Graph OneDrive API: https://learn.microsoft.com/en-us/graph/api/resources/onedrive
- DriveItem: https://learn.microsoft.com/en-us/graph/api/resources/driveitem
- Upload large files: https://learn.microsoft.com/en-us/graph/api/driveitem-createuploadsession
- Sharing: https://learn.microsoft.com/en-us/graph/api/driveitem-createlink
- Microsoft Graph calendar API: https://learn.microsoft.com/en-us/graph/api/resources/calendar
- Event: https://learn.microsoft.com/en-us/graph/api/resources/event
- Find meeting times: https://learn.microsoft.com/en-us/graph/api/user-findmeetingtimes
- Get schedule: https://learn.microsoft.com/en-us/graph/api/calendar-getschedule
- Delta query: https://learn.microsoft.com/en-us/graph/delta-query-events
- Microsoft Graph mail API: https://learn.microsoft.com/en-us/graph/api/resources/mail-api-overview
- Message: https://learn.microsoft.com/en-us/graph/api/resources/message
- Send mail: https://learn.microsoft.com/en-us/graph/api/user-sendmail
- Search messages: https://learn.microsoft.com/en-us/graph/search-query-parameter
- Microsoft Graph drive content API: https://learn.microsoft.com/en-us/graph/api/driveitem-get-content
- DriveItem format conversion: https://learn.microsoft.com/en-us/graph/api/driveitem-get-content-format
- python-docx: https://python-docx.readthedocs.io/

<!-- ROCKETRIDE:GENERATED:PARAMS START -->
<!-- Generated by nodes:docs-generate. Do not edit by hand. -->

## Schema

### Excel (`services.excel.json`)

| Field | Type | Description | Default |
|---|---|---|---|
| `excelAccess` | `string` | **Access level**<br/>Graph scopes to request. readonly: read worksheets, ranges, and tables only. write: full read/write (update ranges, add worksheets/tables/charts, create workbooks). | `"write"` |

### OneDrive (`services.onedrive.json`)

| Field | Type | Description | Default |
|---|---|---|---|
| `onedriveAccess` | `string` | **Access level**<br/>Graph scopes to request. readonly: list, search, read metadata, and download only. write: full read/write (upload, create folders, copy/move/rename, trash/restore, and sharing). | `"write"` |
| `allowPublicSharing` | `boolean` | **Allow public / org-wide sharing**<br/>Off by default. When off, create_sharing_link refuses 'anonymous' links and invite only accepts recipients that resolve to individual directory users (distribution lists and unresolvable addresses are refused). Turn on to allow public links and unrestricted invites. | `false` |
| `allowHardDelete` | `boolean` | **Allow permanent delete**<br/>Off by default. When off, only trash/restore are available; permanent delete is refused. | `false` |

### OneDrive (app) (`services.onedrive_app.json`)

| Field | Type | Description | Default |
|---|---|---|---|
| `userPrincipalName` | `string` | **Acting User (UPN)**<br/>User principal name (e-mail) the app acts as. App-only Graph calls target /users/{upn}. It must be one the node's Microsoft 365 users connection allows, spelled exactly as the connection spells it. |  |
| `onedriveAccess` | `string` | **Access level**<br/>Graph scopes to request. readonly: list, search, read metadata, and download only. write: full read/write (upload, create folders, copy/move/rename, trash/restore, and sharing). | `"write"` |
| `allowPublicSharing` | `boolean` | **Allow public / org-wide sharing**<br/>Off by default. When off, create_sharing_link refuses 'anonymous' links and invite only accepts recipients that resolve to individual directory users (distribution lists and unresolvable addresses are refused). Turn on to allow public links and unrestricted invites. | `false` |
| `allowHardDelete` | `boolean` | **Allow permanent delete**<br/>Off by default. When off, only trash/restore are available; permanent delete is refused. | `false` |

### Outlook Calendar (`services.outlook_calendar.json`)

| Field | Type | Description | Default |
|---|---|---|---|
| `outlookCalendarAccess` | `string` | **Access level**<br/>Graph scopes to request. readonly: list and read events/calendars, find meeting times, get schedules, and delta-sync only. write: full read/write (default): create/update/delete events, respond to invitations, and create calendars. | `"write"` |

### Outlook Calendar (app) (`services.outlook_calendar_app.json`)

| Field | Type | Description | Default |
|---|---|---|---|
| `userPrincipalName` | `string` | **Acting User (UPN)**<br/>User principal name (e-mail) the app acts as. App-only Graph calls target /users/{upn}. It must be one the node's Microsoft 365 users connection allows, spelled exactly as the connection spells it. |  |
| `outlookCalendarAccess` | `string` | **Access level**<br/>Graph scopes to request. readonly: list and read events/calendars, find meeting times, get schedules, and delta-sync only. write: full read/write (default): create/update/delete events, respond to invitations, and create calendars. | `"write"` |

### Outlook Mail (`services.outlook_mail.json`)

| Field | Type | Description | Default |
|---|---|---|---|
| `outlookMailAccess` | `string` | **Access level**<br/>Graph scopes to request. readonly: list, search, and read messages/folders/attachments only. send: readonly plus sending mail, replies, and forwards. modify: full read/write (default): drafts, moves, organizing, attachments, and permanent delete (when allowHardDelete is on), plus send. | `"modify"` |
| `allowHardDelete` | `boolean` | **Allow permanent delete**<br/>Off by default. When off, delete moves messages to Deleted Items; permanent delete is refused. Turn on to allow permanent delete. | `false` |

### Outlook Mail (app) (`services.outlook_mail_app.json`)

| Field | Type | Description | Default |
|---|---|---|---|
| `userPrincipalName` | `string` | **Acting User (UPN)**<br/>User principal name (e-mail) the app acts as. App-only Graph calls target /users/{upn}. It must be one the node's Microsoft 365 users connection allows, spelled exactly as the connection spells it. |  |
| `outlookMailAccess` | `string` | **Access level**<br/>Graph scopes to request. readonly: list, search, and read messages/folders/attachments only. send: readonly plus sending mail, replies, and forwards. modify: full read/write (default): drafts, moves, organizing, attachments, and permanent delete (when allowHardDelete is on), plus send. | `"modify"` |
| `allowHardDelete` | `boolean` | **Allow permanent delete**<br/>Off by default. When off, delete moves messages to Deleted Items; permanent delete is refused. Turn on to allow permanent delete. | `false` |

### Word (`services.word.json`)

| Field | Type | Description | Default |
|---|---|---|---|
| `wordAccess` | `string` | **Access level**<br/>Graph scopes to request. readonly: read document text only. write: full read/write (create, append, replace text, export PDF). | `"write"` |

### Word (app) (`services.word_app.json`)

| Field | Type | Description | Default |
|---|---|---|---|
| `userPrincipalName` | `string` | **Acting User (UPN)**<br/>User principal name (e-mail) the app acts as. App-only Graph calls target /users/{upn}. It must be one the node's Microsoft 365 users connection allows, spelled exactly as the connection spells it. |  |
| `wordAccess` | `string` | **Access level**<br/>Graph scopes to request. readonly: read document text only. write: full read/write (create, append, replace text, export PDF). | `"write"` |

## Dependencies

- `python-docx`

## Source

[<svg viewBox="0 0 16 16" width="15" height="15" fill="currentColor" aria-hidden="true" style="vertical-align:-0.15em;margin-right:0.35em"><path d="M8 0C3.58 0 0 3.58 0 8c0 3.54 2.29 6.53 5.47 7.59.4.07.55-.17.55-.38 0-.19-.01-.82-.01-1.49-2.01.37-2.53-.49-2.69-.94-.09-.23-.48-.94-.82-1.13-.28-.15-.68-.52-.01-.53.63-.01 1.08.58 1.23.82.72 1.21 1.87.87 2.33.66.07-.52.28-.87.51-1.07-1.78-.2-3.64-.89-3.64-3.95 0-.87.31-1.59.82-2.15-.08-.2-.36-1.02.08-2.12 0 0 .67-.21 2.2.82.64-.18 1.32-.27 2-.27.68 0 1.36.09 2 .27 1.53-1.04 2.2-.82 2.2-.82.44 1.1.16 1.92.08 2.12.51.56.82 1.27.82 2.15 0 3.07-1.87 3.75-3.65 3.95.29.25.54.73.54 1.48 0 1.07-.01 1.93-.01 2.2 0 .21.15.46.55.38A8.013 8.013 0 0016 8c0-4.42-3.58-8-8-8z"/></svg> View source](https://github.com/rocketride-org/rocketride-server/tree/develop/nodes/src/nodes/tool_microsoft_365)
<!-- ROCKETRIDE:GENERATED:PARAMS END -->
