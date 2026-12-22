# Google Docs tool node (`tool_docs`)

Exposes the Google Docs API v1 as agent tools: read a document's text; create
documents; append and replace text; insert inline images and tables; and run
arbitrary `batchUpdate` requests (styling, named ranges, positioned inserts,
deletes).

## What it does

An agent-invocable tool node — no data flows through lanes. Each operation is a
`@tool_function` an agent calls on demand. Operational targets (`documentId`)
are always tool-call parameters, never node config. Outputs are cleaned shapes
(`documentId`, `title`, `revisionId`, `body_text`, `replies_count`,
`occurrencesChanged`), not raw API JSON.

## Configuration

| Field | Notes |
|-------|-------|
| `connection` | The node's connection, by name: a Google connection, or a Google Cloud connection for Google Docs (app) (see Setup). The node holds no credential of its own. |
| `actAsUser` | Google Docs (app) only: the Google Workspace user the node acts for, through the service account's domain-wide delegation. Empty, it acts as the service account itself and reaches only what is shared with the account's email. |
| `docsAccess` | `readonly` or `write` (default). Resolved by the shared `DOCS` spec in `core/google_access.py`; scopes are never hand-entered. Node configuration only, never a pipeline parameter. The connection must allow the level. |

### Access tiers → scopes

| Tier | Scope | Capability |
|------|-------|------------|
| `readonly` | `documents.readonly` | read document text + metadata only |
| `write` | `documents` | full read/write (default) |

There are no destructive gate flags. Permanent document deletion is a Drive
operation and lives in `tool_drive`.

## Tools

- **Read:** `document_get` — returns `{documentId, title, revisionId,
  body_text}`, where `body_text` is the concatenated plain text of the
  paragraph text runs. Long documents are capped at 50,000 characters and
  flagged with `truncated: true`. Works at the `readonly` tier.
- **Write:** `document_create` (create a document, optionally seeding initial
  body text via a follow-up `insertText`), `batch_update` (the catch-all: pass
  the full Docs `batchUpdate` request list).
- **Convenience wrappers (write)** over `batch_update`, so an agent needn't do
  index math:
  - `text_append` — append text at the end of the body
    (`insertText` at `endOfSegmentLocation`).
  - `text_replace` — replace all occurrences of a string (`replaceAllText`);
    `matchCase` defaults to `false`. Returns `occurrencesChanged`.
  - `image_insert` — insert an inline image at the end of the body
    (`insertInlineImage`); the `uri` **must** be a public `https://` URL.
    Optional `width`/`height` in points (PT).
  - `table_insert` — insert an empty `rows`×`columns` table at the end of the
    body (`insertTable`); `rows` is clamped to 1..1000 and `columns` to 1..25.
- **Diagnostics:** `check_connection` probes the Docs API with a live call and
  checks that the scopes the Google sign-in granted cover the configured access
  level.

The entire Docs v1 surface is `documents().get` / `create` / `batchUpdate`; the
wrappers are conveniences over `batch_update`.

## Setup

The node takes a **Google** connection, named in its config:

```jsonc
"config": { "connection": "Google", "docsAccess": "write" }
```

A person creates the connection on the connection screen (Settings > Agent
Connections) by signing in with Google. The connection says which levels of
`docsAccess` it allows, and signing in asks Google for exactly those. The
server keeps the sign-in fresh and hands the node a short-lived access token
only. When the pipeline starts, a node whose `docsAccess` the connection does
not allow is refused (reason `not_allowed`). The node acts as the Google
account that signed in.

**Google Docs (app)** (`tool_docs_app`) is for runs with no one signing in (a
schedule, a webhook). It takes a **Google Cloud** connection instead: a Google
Cloud service account's JSON key, which also serves the Firestore, Cloud Storage
and Vertex AI Vector Search nodes. It acts for the Google Workspace user
`actAsUser` names, through the account's domain-wide delegation, authorized for
this node's scopes in the Google Workspace Admin console. Empty, it acts as the
service account itself and reaches only what is shared with the account's email.

```jsonc
"config": { "connection": "Google Cloud", "actAsUser": "ana@example.com", "docsAccess": "write" }
```

## Limits

- **Export is not a Docs operation.** Exporting a document to PDF or `.docx` is a
  Drive export, not a Docs API call — use `tool_drive`'s `file_export`
  (issue #1056), not this node.
- `document_get`'s `body_text` is capped at 50,000 characters (`truncated: true`
  when the document is longer) and covers paragraph text runs only — table
  cells, headers/footers, and footnotes are not concatenated. For full
  structure use `batch_update` reads or the raw document.
- `batch_update` request bodies follow Google's Docs `batchUpdate` limits.
- Rate limits are per Google project; the node retries `429`/`5xx` with
  exponential backoff.

## Examples

An agent creates a document, appends text, then inserts a table:

```
document_create { "title": "Weekly Report", "text": "Summary\n" }
text_append     { "documentId": "1AbC...", "text": "\nMetrics below:\n" }
table_insert    { "documentId": "1AbC...", "rows": 3, "columns": 2 }
```

Replace a placeholder throughout a template:

```
text_replace    { "documentId": "1AbC...", "containsText": "{{name}}",
                  "text": "Ada Lovelace", "matchCase": true }
```

## Upstream docs

- Google Docs API v1: https://developers.google.com/docs/api/reference/rest
- `documents.batchUpdate`: https://developers.google.com/docs/api/reference/rest/v1/documents/batchUpdate
- Request types (insertText, replaceAllText, insertInlineImage, insertTable): https://developers.google.com/docs/api/reference/rest/v1/documents/request

## Troubleshooting

- **Scope / 403 errors:** call `check_connection`; if scopes are missing,
  allow the level on the Google connection and sign in again there.
- **Start refused `not_allowed`:** the Google connection does not allow the
  node's `docsAccess`; allow it on the connection and sign in again, or lower
  the node's level.
- **Start refused `sign_in_needed`:** Google does not accept the
  connection's sign-in; sign in again on the connection screen.
- **`docsAccess` is read-only:** write operations raise `GoogleAccessError`;
  raise `docsAccess` to `write`.
- **`image_insert` rejects the URL:** the `uri` must be a public `https://` URL
  Google can fetch (not `http://`, a data URL, or a private/authenticated link).

<!-- ROCKETRIDE:GENERATED:PARAMS START -->
<!-- ROCKETRIDE:GENERATED:PARAMS END -->
