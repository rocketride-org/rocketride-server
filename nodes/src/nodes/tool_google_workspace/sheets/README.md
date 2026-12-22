# Google Sheets tool node (`tool_sheets`)

Exposes the Google Sheets API v4 as agent tools: read, write, append, and clear
cell values; create spreadsheets; add, delete, duplicate, and copy sheets; and
run arbitrary `batchUpdate` requests (formatting, charts, conditional
formatting, sheet deletion).

Two services share this package: **Google Sheets** (`tool_sheets`), which signs
in with a Google connection, and **Google Sheets (app)** (`tool_sheets_app`),
for runs with no one signing in, which acts through a Google Cloud connection
(a service account's key). Both offer the same tools.

## What it does

An agent-invocable tool node — no data flows through lanes. Each operation is a
`@tool_function` an agent calls on demand. Operational targets
(`spreadsheetId`, `sheetId`, ranges) are always tool-call parameters, never node
config. Outputs are cleaned shapes (`updatedRange`, `updatedRows`,
`updatedCells`, `values`, sheet properties), not raw API JSON.

## Configuration

| Field | Notes |
|-------|-------|
| `connection` | The node's connection, by name: a Google connection for Google Sheets, a Google Cloud connection for Google Sheets (app) (see Setup). The node holds no credential of its own. |
| `actAsUser` | Google Sheets (app) only: the Google Workspace user the node acts for, through the service account's domain-wide delegation. Empty, it acts as the service account itself. |
| `sheetsAccess` | `readonly` or `write` (default). Resolved by the shared `SHEETS` spec in `core/google_access.py`; scopes are never hand-entered. Node configuration only, never a pipeline parameter. For Google Sheets, the connection must allow the level. |

### Access tiers → scopes

| Tier | Scope | Capability |
|------|-------|------------|
| `readonly` | `spreadsheets.readonly` | read values + metadata only |
| `write` | `spreadsheets` | full read/write (default) |

There are no destructive gate flags. Note that sheet deletion and value clears
are NOT trash-recoverable — the Sheets API has no trash; recovery is only
possible through the spreadsheet's version history. Permanent spreadsheet
deletion is a Drive operation and lives in `tool_drive`.

## Tools

- **Read:** `spreadsheet_get` (metadata + sheet properties), `values_get`
  (one A1 range), `values_batch_get` (multiple ranges).
- **Write values:** `values_update`, `values_batch_update`, `values_append`,
  `values_clear`. Writes use `valueInputOption` (default `USER_ENTERED`, so
  `=SUM(...)` becomes a formula and `1,000` a number; pass `RAW` to store
  literally).
- **Structure (write):** `spreadsheet_create`, `sheet_add`, `sheet_delete`,
  `sheet_duplicate`, `sheet_copy_to` (copy a tab into another spreadsheet).
- **Catch-all (write):** `batch_update` accepts the full Sheets `batchUpdate`
  request list — formatting, charts, conditional formatting, protected ranges,
  and sheet deletion all go through it. `sheet_add` / `sheet_delete` /
  `sheet_duplicate` are convenience wrappers over the same endpoint;
  `sheet_copy_to` is the separate `spreadsheets.sheets.copyTo` endpoint.
- **Diagnostics:** `check_connection` probes the Sheets API with a live call.
  For Google Sheets it also checks that the scopes the Google sign-in granted
  cover the configured access level; a service account has no granted list to
  check.

## Setup

**Google Sheets** (`tool_sheets`) takes a **Google** connection, named in its
config:

```jsonc
"config": { "connection": "Google", "sheetsAccess": "write" }
```

A person creates the connection on the connection screen (Settings > Agent
Connections) by signing in with Google. The connection says which levels of
`sheetsAccess` it allows, and signing in asks Google for exactly those. The
server keeps the sign-in fresh and hands the node a short-lived access token
only. When the pipeline starts, a node whose `sheetsAccess` the connection
does not allow is refused (reason `not_allowed`). The node acts as the Google
account that signed in.

**Google Sheets (app)** (`tool_sheets_app`) takes a **Google Cloud**
connection, named the same way:

```jsonc
"config": { "connection": "Google Cloud", "actAsUser": "ana@example.com", "sheetsAccess": "write" }
```

The connection holds a Google Cloud service account's JSON key, as Google
downloads it, with the Google Sheets API enabled on the account's project; the
same connection serves the other Google Cloud nodes. The node fetches the key
when the pipeline starts and signs in as that service account: acting for the
user `actAsUser` names, through the account's domain-wide delegation, or with
none as the service account itself, which reaches the spreadsheets shared with
its email. The signed token request goes only to the key's `token_uri`
(Google's endpoint when the key names none), and the token only to the Sheets
API.

Which to choose: Google Sheets acts as the person who signed in on the
connection, and suits a pipeline that acts on that person's own spreadsheets.
Google Sheets (app) needs no one to sign in, and suits a pipeline other people
call, or one that runs on a schedule or a webhook.

## Limits

- `batch_update` request bodies follow Google's Sheets `batchUpdate` limits.
- Value ranges use A1 notation; very large reads should be paged by range.
- Rate limits are per Google project; the node retries `429`/`5xx` with
  exponential backoff.

## Examples

An agent reads a range, then appends a row:

```
values_get      { "spreadsheetId": "1AbC...", "range": "Sheet1!A1:C10" }
values_append   { "spreadsheetId": "1AbC...", "range": "Sheet1!A1",
                  "values": [["2026-07-10", "Widget", 42]] }
```

## Upstream docs

- Google Sheets API v4: https://developers.google.com/sheets/api/reference/rest
- `spreadsheets.values`: https://developers.google.com/sheets/api/reference/rest/v4/spreadsheets.values
- `spreadsheets.batchUpdate`: https://developers.google.com/sheets/api/reference/rest/v4/spreadsheets/batchUpdate

## Troubleshooting

- **Scope / 403 errors:** call `check_connection`; if scopes are missing,
  allow the level on the Google connection and sign in again there. For the
  service account, share the spreadsheet with the account's email.
- **Start refused `not_allowed`:** the Google connection does not allow the
  node's `sheetsAccess`; allow it on the connection and sign in again, or
  lower the node's level.
- **Start refused `sign_in_needed`:** Google does not accept the
  connection's sign-in; sign in again on the connection screen.
- **`sheetsAccess` is read-only:** write operations raise `GoogleAccessError`;
  raise `sheetsAccess` to `write`.
- **Empty `values`:** the range may be outside the populated grid, or
  `valueRenderOption` may be filtering formulas — try `UNFORMATTED_VALUE`.

<!-- ROCKETRIDE:GENERATED:PARAMS START -->
<!-- ROCKETRIDE:GENERATED:PARAMS END -->
