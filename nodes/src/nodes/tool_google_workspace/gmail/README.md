# Gmail tool node (`tool_gmail`)

Exposes the Gmail v1 API as agent tools: read/search/organize mail, manage
labels and drafts, send (including in-thread replies), and—when explicitly
enabled—permanently delete.

## Configuration

| Field | Notes |
|-------|-------|
| `connection` | The node's connection, by name: a Google connection, or a Google Cloud connection for Gmail (app) (see Setup). The node holds no credential of its own. |
| `actAsUser` | Gmail (app) only: the Google Workspace user the node acts for, through the service account's domain-wide delegation. Gmail (app) always names one: a service account has no mailbox. |
| `gmailAccess` | `readonly`, `modify` (default), `send`, `settings`, `settings_sharing`, or `full`. Resolved by the shared `GMAIL` spec in `core/google_access.py`; scopes are never hand-entered. Node configuration only, never a pipeline parameter. The connection must allow the level. |
| `allowHardDelete` | Off by default. Gate for permanent delete; only effective with `gmailAccess` `full`. A pipeline parameter a caller may set and an agent may not. |

## Access tiers → scopes

| Tier | Scope(s) | Capability |
|------|----------|------------|
| `readonly` | `gmail.readonly` | read/search only |
| `modify` | `gmail.modify` | read + label/organize (default) |
| `send` | `gmail.modify`, `gmail.send` | + send mail |
| `settings` | `gmail.modify`, `gmail.settings.basic` | modify + filters, IMAP, POP, vacation, forwarding |
| `settings_sharing` | `gmail.modify`, `gmail.settings.basic`, `gmail.settings.sharing` | settings + sendAs, delegation, S/MIME |
| `full` | `https://mail.google.com/` | + permanent delete (with `allowHardDelete`) |

## Setup

The node takes a **Google** connection, named in its config:

```jsonc
"config": { "connection": "Google", "gmailAccess": "send" }
```

A person creates the connection on the connection screen (Settings > Agent
Connections) by signing in with Google. The connection says which levels of
`gmailAccess` it allows, and signing in asks Google for exactly those. The
server keeps the sign-in fresh and hands the node a short-lived access token
only. When the pipeline starts, a node whose `gmailAccess` the connection does
not allow is refused (reason `not_allowed`); a connection whose sign-in Google
does not accept is refused with `sign_in_needed` (sign in again on the
connection screen). The node acts as the Google account that signed in.

**Gmail (app)** (`tool_gmail_app`) is for runs with no one signing in (a
schedule, a webhook). It takes a **Google Cloud** connection instead: a Google
Cloud service account's JSON key, which also serves the Firestore, Cloud Storage
and Vertex AI Vector Search nodes. It acts for the Google Workspace user
`actAsUser` names, through the account's domain-wide delegation, authorized for
this node's scopes in the Google Workspace Admin console. Gmail (app) always
names one: a service account has no mailbox.

```jsonc
"config": { "connection": "Google Cloud", "actAsUser": "ana@example.com", "gmailAccess": "send" }
```

## Tools

- **Read/sync:** `message_list`, `message_get`, `message_search`, `thread_get`,
  `thread_list`, `label_list`, `draft_list`, `draft_get`, `attachment_get`,
  `history_list`.
- **Organize (write):** `message_modify`, `message_batch_modify`, `label_apply`,
  `label_remove`, `label_create`, `label_update`, `label_delete`. Change read
  state by adding/removing the `UNREAD` label via `message_modify` /
  `message_batch_modify`.
- **Write:** `message_send` (reply in-thread via `threadId`), `message_trash`,
  `message_untrash`, `draft_create`, `draft_update`, `draft_send`,
  `draft_delete`. Sending requires the `send` or `full` tier.
- **Permanent delete (gated):** `message_delete`, `messages_batchDelete` —
  require `allowHardDelete` **and** the `full` tier; batch ops take an explicit
  id list (never a query), capped at 1000 per call.
- **Diagnostics:** `check_connection` probes the Gmail API with a live call
  and checks that the scopes the Google sign-in granted cover the configured
  access level.

Operational targets (`messageId`, `threadId`, `labelId`, `query`) are always
tool-call parameters, never node config. Outputs are cleaned shapes (ids,
labelIds, snippet, headers, threadId, historyId), not raw API JSON.

`attachment_get` refuses an attachment over 10 MiB with its size;
`message_get_body` cuts its `text` and `html` at 50,000 characters each and sets
`truncated: true`.
