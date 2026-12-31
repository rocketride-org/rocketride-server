# Word tool node (`tool_word`)

Exposes a docx round-trip over the Microsoft Graph drive content API as agent
tools: read text, create a document from paragraphs, append text, find/replace
text, and export to PDF. Operates on `.docx` files in the acting user's
OneDrive, editing them in-process with `python-docx`.

**Word** (`tool_word`) takes a Microsoft 365 connection in either of its modes
(`"credentialModes": ["user", "app"]`): it acts as the person who signed in,
or as an Entra app for the one user the connection names. The tools are the
same in both modes.

## What it does

An agent-invocable tool node — no data flows through lanes. Each operation is
a `@tool_function` an agent calls on demand. Operational targets (file
path/id, new-document destination path) are always tool-call parameters,
never node config. Outputs are cleaned shapes (`id`, `name`, `webUrl`, text),
not raw Graph JSON and never the raw docx/PDF bytes.

There is no persisted Word Online editing session. Every write downloads the
current `.docx` (`GET` metadata for the eTag, then `GET .../content`), edits
it in-process, and re-uploads the whole file (`PUT .../content`) with an
`If-Match` header carrying that eTag — Graph rejects the write with
`409`/`412` if the file changed in between, which surfaces as a `GraphError`
naming the conflict rather than silently last-writer-wins overwriting someone
else's edit. On a conflict, re-read with `word_read_text` and retry.

## Configuration

| Field | Notes |
|-------|-------|
| `connection` | The node's Microsoft 365 connection, by name, in either mode. See Setup. |
| `wordAccess` | `readonly` or `write` (default). Resolved by the shared `WORD` spec in `core/microsoft_access.py`; scopes are never hand-entered. Node configuration, never a per-call parameter. The connection must allow the level, in either mode. |

### Access tiers → scopes

| Tier | Scope | Capability |
|------|-------|------------|
| `readonly` | `Files.Read` | read document text only |
| `write` | `Files.ReadWrite` | full read/write (default) |

There are no destructive gate flags.

## Tools

- **Read:** `word_read_text` — every body paragraph plus every table cell's
  text, newline-joined.
- **Write:** `word_create_document` (new `.docx` from a paragraph list, no
  `If-Match` — nothing to conflict with yet), `word_append_text` (append
  paragraphs, `If-Match`-guarded), `word_replace_text` (find/replace across
  paragraphs and table cells, `If-Match`-guarded, returns a replacement
  count), `word_export_pdf` (server-side PDF conversion, uploaded beside the
  source; returns file metadata, never the PDF bytes).
- **Diagnostics:** `word_check_connection` probes Graph and, in the user mode,
  checks that the scopes the sign-in granted cover the configured access
  level.

### `word_replace_text` approach

Replacement runs in a single pass per paragraph (body and table cells
alike), scanning each paragraph's *original* text exactly once:

- A paragraph is split into run groups: adjacent plain runs, and each
  hyperlink's runs on their own. A tracked change, a simple field (`w:fldSimple`)
  or a content control between runs, in a link too, ends a group and is left as it
  is, so a match that crosses one is not replaced. A complex field's shown result
  is plain runs, so it is replaced like any text. Each group's text (the concatenation of
  its runs) is scanned for `find` and the count and replacement are both
  computed from that one, never-mutated string. Link text is replaced
  inside its link; a match that crosses a link's edge is not replaced.
  Only top-level tables are visited, a merged cell once. Pictures and page
  breaks in a replaced run are kept, and they split the text: the text on
  each side is replaced on its own and stays on its side, so a match that
  crosses a picture or page break is not replaced. Each such piece is a
  text segment. Scanning already-replaced text instead
  (a run-then-paragraph two-pass approach) is how a `replace` value that
  itself contains `find` would double-count and corrupt the result — e.g.
  `find='foo'`, `replace='foobar'` on `'foo is here'` would match once,
  rewrite it to `'foobar is here'`, then find `'foo'` again inside the
  freshly written `'foobar'` on a second pass, ending with a wrong count
  of 2 and corrupted text `'foobarbar is here'`. A single pass over the
  original text avoids this entirely.
- Paragraphs with **zero** matches are left completely untouched — no run
  is touched, no formatting is disturbed.
- Segments with **at least one** match get their new text written in
  place of their first text, with the rest of that segment's text removed;
  segments with no match keep their text. The first run of a matched
  segment gives its formatting to the whole merged text — a multi-run
  segment that matches loses its formatting boundaries
  (bold/italic spans, etc.) on replacement. This is a known trade-off of a
  plain read-modify-write text replace, not a substitute for a real Word
  editing session.

## Setup

Word takes a **Microsoft 365** connection, named in its config. The config is
the same in both of the connection's modes, and names no user:

```jsonc
"config": { "connection": "Microsoft 365", "wordAccess": "write" }
```

The connection says which levels of `wordAccess` it allows. When the pipeline
starts, a node whose `wordAccess` the connection does not allow is refused
(reason `not_allowed`), in either mode. The connection's **Sign in** setting
picks the mode:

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
  start: every Word call targets one user's drive.

The Graph permission differs by mode:

| Mode | Tier | Graph permission |
| --- | --- | --- |
| `user` (delegated, asked for by the sign-in) | `readonly` | `Files.Read` |
| `user` (delegated, asked for by the sign-in) | `write` | `Files.ReadWrite` |
| `app` (application, admin consent) | `readonly` | `Files.Read.All` |
| `app` (application, admin consent) | `write` | `Files.ReadWrite.All` |

Application permissions always require admin consent. Unlike the Excel
workbook API, Word's drive-item download/upload/convert calls work with
application permissions, so Word takes both modes. See the parent README's
Authentication section for the connection and both modes.

## Limits

- Concurrency: round-trip edits (`word_append_text`, `word_replace_text`) use
  `If-Match`; a stale eTag (someone else edited the file since it was
  downloaded) surfaces as a `GraphError` naming the conflict. The tool does
  not retry automatically — re-read with `word_read_text` and retry the edit.
- `word_export_pdf` relies on Graph's server-side format conversion
  (`?format=pdf`); very large or exotic documents may take longer to convert
  or fail conversion upstream.
- `word_replace_text` writes a matched text segment's new text into its first
  run and removes the rest of that segment's text, collapsing per-run formatting
  in that segment to the first run's style — acceptable for plain text edits, not a
  substitute for a real Word editing session. Unmatched segments are untouched. A
  match that crosses a hyperlink edge, a picture, a page break, a tracked change, a
  field or a content control is not replaced.
- Rate limits are per Entra app / tenant; the node retries `429`/`5xx` with
  exponential backoff.

## Examples

An agent creates a report, then finds and replaces a placeholder:

```
word_create_document  { "path": "Docs/report.docx",
                         "paragraphs": ["Q3 Report", "Status: DRAFT"] }
word_replace_text      { "file": "Docs/report.docx", "find": "DRAFT",
                          "replace": "FINAL" }
```

## Upstream docs

- Microsoft Graph drive content API: https://learn.microsoft.com/en-us/graph/api/driveitem-get-content
- DriveItem format conversion: https://learn.microsoft.com/en-us/graph/api/driveitem-get-content-format
- python-docx: https://python-docx.readthedocs.io/

## Troubleshooting

- **Scope / 403 errors:** call `word_check_connection`; if scopes are
  missing, allow the level on the Microsoft 365 connection and sign in again
  there (user mode), or grant and consent the Entra app permission (app
  mode).
- **Start refused `not_allowed`:** the connection does not allow the node's
  `wordAccess`, in either mode.
- **Start refused: the connection names no user to act as:** the connection
  is in the app mode and has no Act as user; give it the user principal name
  of the user whose drive the node works on.
- **Start refused `sign_in_needed`:** Microsoft does not accept the
  connection's sign-in (user mode); sign in again on the connection screen.
- **`wordAccess` is read-only:** write tools raise `MicrosoftAccessError`;
  raise `wordAccess` to `write`.
- **Conflict / 409 / 412 errors:** the file changed since it was downloaded
  (someone else edited it, or a prior call's upload already advanced the
  eTag). Call `word_read_text` to get the current content and retry the edit.
- **`word_replace_text` returns 0:** confirm the exact text — `find` is a
  literal (case-sensitive) substring match, not a regex.

<!-- ROCKETRIDE:GENERATED:PARAMS START -->
<!-- ROCKETRIDE:GENERATED:PARAMS END -->
