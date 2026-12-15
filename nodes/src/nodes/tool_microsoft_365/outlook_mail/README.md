# Outlook Mail tool node (`tool_outlook_mail`, `tool_outlook_mail_app`)

Exposes the Microsoft Graph mail API as agent tools: list, search, and read
messages, send mail and replies/forwards, manage drafts, move/organize
messages and folders, manage attachments, and mark read state. Operates on
the acting user's mailbox.

Two services share this package: **Outlook Mail** (`tool_outlook_mail`) acts
as the person who signed in on its Microsoft 365 connection, and **Outlook
Mail (app)** (`tool_outlook_mail_app`) acts as an Entra app for the user its
Acting User names. Both offer the same tools.

## What it does

An agent-invocable tool node — no data flows through lanes. Each operation is
a `@tool_function` an agent calls on demand. Operational targets (message id,
folder id, attachment id) are always tool-call parameters, never node
config. Outputs are cleaned shapes (`id`, `subject`, `from`, `toRecipients`,
`receivedDateTime`, `bodyPreview`, `isRead`, `hasAttachments`,
`parentFolderId`, plus a readable `body` on `outlook_mail_get_message`), not
raw Graph JSON. That `body` is cut at 50,000 characters with `truncated: true`;
`outlook_mail_get_attachment` refuses an attachment over 10 MiB with its size.

## Configuration

| Field | Notes |
|-------|-------|
| `connection` | The node's connection, by name: a Microsoft 365 connection for Outlook Mail, a Microsoft 365 users (app) connection for Outlook Mail (app). See Setup. |
| `userPrincipalName` | Outlook Mail (app) only: the Acting User's UPN (app-only calls target `/users/{upn}`); a user the connection allows, spelled as the connection lists it. |
| `outlookMailAccess` | `readonly`, `send`, or `modify` (default). Resolved by the shared `OUTLOOK_MAIL` spec in `core/microsoft_access.py`; scopes are never hand-entered. Node configuration, never a per-call parameter. For Outlook Mail, the connection must allow the level. |
| `allowHardDelete` | Off by default. When off, delete moves messages to Deleted Items; permanent delete is refused. Node configuration, never a per-call parameter. |

### Access tiers → scopes

| Tier | Scope | Capability |
|------|-------|------------|
| `readonly` | `Mail.Read` | list, search, and read messages/folders/attachments only |
| `send` | `Mail.Read`, `Mail.Send` | readonly plus sending mail, replies, and forwards |
| `modify` | `Mail.ReadWrite`, `Mail.Send` | full read/write (default) — drafts, moves, organizing, attachments, and permanent delete (when `allowHardDelete` is on), plus send |

The `send` tier is nominally "writable" (only `readonly` is treated as
read-only) but does **not** carry `Mail.ReadWrite`: sending is gated on the
`Mail.Send` scope, and every drafting/organizing/attachment tool is
separately gated on `Mail.ReadWrite`, so a `send`-tier node can send and
reply but cannot create drafts, move messages, or touch folders/attachments.

### Gate flags

- **`allowHardDelete`**: off by default. When off, `outlook_mail_delete_message`
  moves a message to Deleted Items (recoverable) and
  `outlook_mail_permanently_delete` is refused. Turn on to allow permanent,
  irreversible delete.

## Tools

- **Read:** `outlook_mail_list_messages` (a folder's messages, search or
  OData filter), `outlook_mail_get_message` (full body, HTML converted to
  readable text), `outlook_mail_list_folders`, `outlook_mail_list_attachments`,
  `outlook_mail_get_attachment`.
- **Send (send/modify tier):** `outlook_mail_send_message`, `outlook_mail_reply`,
  `outlook_mail_reply_all`, `outlook_mail_forward`.
- **Modify (modify tier):** `outlook_mail_create_draft`, `outlook_mail_move_message`,
  `outlook_mail_set_read`, `outlook_mail_set_categories`,
  `outlook_mail_delete_message` (soft delete), `outlook_mail_create_folder`,
  `outlook_mail_add_attachment` (drafts only).
- **Delete (modify tier + gate):** `outlook_mail_permanently_delete` (gated by
  `allowHardDelete`).
- **Diagnostics:** `outlook_mail_check_connection` probes Graph and, for
  Outlook Mail, checks that the scopes the sign-in granted cover the
  configured access level.

## Setup

**Outlook Mail** takes a **Microsoft 365** connection, named in its config:

```jsonc
"config": { "connection": "Microsoft 365", "outlookMailAccess": "send" }
```

A person creates the connection on the connection screen (Settings > Agent
Connections) by signing in with Microsoft. The connection says which levels of
`outlookMailAccess` it allows, and signing in asks Microsoft for exactly those
(delegated `Mail.Read`, `Mail.Send`, `Mail.ReadWrite`, per the table above).
The server keeps the sign-in fresh and hands the node a short-lived access
token only. When the pipeline starts, a node whose `outlookMailAccess` the
connection does not allow is refused (reason `not_allowed`). The node acts as
the person who signed in (`/me`).

**Outlook Mail (app)** takes a **Microsoft 365 users (app)** connection: an
Entra app's tenant ID, client ID and client secret, and the users it allows.
The node acts as the user its `userPrincipalName` names, which the connection
must allow:

```jsonc
"config": { "connection": "Contoso app", "userPrincipalName": "alex@contoso.com", "outlookMailAccess": "send" }
```

The app must be granted the Graph `Mail.Read`, `Mail.Send`, and/or
`Mail.ReadWrite` application permission, matching the configured level, with
admin consent. See the parent README's Authentication section for both
connections.

## Limits

- `outlook_mail_list_messages`' `query` is treated as a full-text `$search`
  term unless it starts as an OData filter expression (after any leading
  `(` or `not`: a property, an operator `eq`/`ne`/`gt`/`lt`/`ge`/`le` and a literal, as in
  `isRead eq false`, or `startswith(`, `endswith(`, `contains(`,
  `<collection>/any(`), in which case it is passed through as `$filter`.
  A search such as `réunion le lundi` stays a search. A short query that has
  that shape, an unaccented word, an operator and a number or
  `true`/`false`/`null` (`rapport le 12`), is still sent as `$filter` and
  Graph rejects it with HTTP 400; reword it (`rapport du 12`).
- `outlook_mail_add_attachment` only works against a draft message — create
  one with `outlook_mail_create_draft` first.
- Rate limits are per Entra app / tenant; the node retries `429`/`5xx` with
  exponential backoff.

## Examples

An agent drafts a reply and attaches a file:

```text
outlook_mail_create_draft  { "to": ["alex@contoso.com"], "subject": "Re: Q3",
                              "body": "See attached." }
outlook_mail_add_attachment { "message_id": "<draft id>", "name": "q3.pdf",
                               "content_base64": "..." }
```

## Upstream docs

- Microsoft Graph mail API: https://learn.microsoft.com/en-us/graph/api/resources/mail-api-overview
- Message: https://learn.microsoft.com/en-us/graph/api/resources/message
- Send mail: https://learn.microsoft.com/en-us/graph/api/user-sendmail
- Search messages: https://learn.microsoft.com/en-us/graph/search-query-parameter

## Troubleshooting

- **Scope / 403 errors:** call `outlook_mail_check_connection`; if scopes are
  missing, allow the level on the Microsoft 365 connection and sign in again
  there (Outlook Mail), or grant and consent the Entra app permission
  (Outlook Mail (app)).
- **Start refused `not_allowed`:** the connection does not allow the node's
  `outlookMailAccess` (Outlook Mail) or its `userPrincipalName` (Outlook Mail
  (app)).
- **Start refused `sign_in_needed`:** Microsoft does not accept the
  connection's sign-in; sign in again on the connection screen.
- **`outlookMailAccess` is `readonly`:** every write/send tool raises
  `MicrosoftAccessError`; raise `outlookMailAccess` to `send` or `modify`.
- **`outlookMailAccess` is `send` but drafts/moves/attachments are refused:**
  the `send` tier lacks `Mail.ReadWrite`; raise `outlookMailAccess` to
  `modify`.
- **Permanent delete refused:** needs `allowHardDelete` enabled;
  `outlook_mail_delete_message` (soft delete to Deleted Items) is always
  available at the `modify` tier.

<!-- ROCKETRIDE:GENERATED:PARAMS START -->
<!-- ROCKETRIDE:GENERATED:PARAMS END -->
