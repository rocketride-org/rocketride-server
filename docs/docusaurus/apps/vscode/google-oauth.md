---
title: Google Account Sign-In
description: "How the Login with Google button works for nodes that call Google services, such as the Gmail tool, from the VS Code extension."
sidebar_position: 4
---

# Google account sign-in (sign-in connections)

The Google Workspace nodes (Gmail, Drive, Docs, Calendar, Sheets) reach Google
through a Google sign-in connection (type `google`, standard name `Google`),
never through a token in the node's settings. A person signs in with their
Google account on the connection screen, and the node names the connection in
the pipeline file. Pipeline file:

```json
{
  "id": "gmail_1",
  "provider": "rocketride.tool_gmail",
  "config": { "connection": "Google", "gmailAccess": "readonly" }
}
```

The run finds the name as the person's own Google connection, else their home
team's, else the workspace's. The sign-in grant is a secret field of the
connection, kept in the server's keyring. It is never in a pipeline file and
never a node setting.

For runs with no one signing in (schedules, webhooks), Gmail, Drive, Docs,
Calendar and Sheets each have an `(app)` node (`tool_gmail_app`, ...,
`tool_sheets_app`). It takes a Google Cloud connection (type `google_cloud`,
standard name `Google Cloud`) that holds a service account's JSON key, and acts
for the Google Workspace user its **Act as user** setting names, through the
account's domain-wide delegation (Gmail (app) always names one). The same
connection serves the Firestore, Cloud Storage and Vertex AI Vector Search nodes.

## Signing in

1. In Settings > Agent Connections (or from the node's Connection field), add
   a Google connection. Its name is offered as `Google`.
2. Tick the accesses the connection allows (for example Gmail `readonly`),
   then click **Sign in with Google**.
3. The sign-in runs through RocketRide's OAuth broker
   (`https://oauth2.rocketride.ai/google`), asking for the scopes of every
   access the connection allows, plus identity (`openid email profile`). The
   broker checks each scope against an allowlist (an unknown one is refused
   with `400 invalid_scope`). On the web it opens in a window of its own, so
   the connection screen and its unsaved changes stay as they are. In VS
   Code, Google's consent screen cannot render inside a webview, so the
   extension opens the system browser, and the return comes back through the
   editor's deep link `<uriScheme>://rocketride.rocketride/auth/google`.
4. The broker exchanges the code with its own verified Google application; no
   client secret reaches the editor. The grant becomes the connection's secret
   field `grant`, and the accesses the grant covers become what the connection
   allows. Save the connection.

Signing in again on the same connection replaces the grant and what it
allows. To use a wider access later, tick it and sign in again.

## Scopes and access tiers

Each Google node has an access setting (`gmailAccess`, `driveAccess`,
`docsAccess`, `calendarAccess`, `sheetsAccess`). The node's `services.json`
declares it as the setting a connection narrows
(`"scopes": [{ "field": "gmailAccess" }]`), and the connection holds which
values it allows. A connection in the keyring:

```json
{ "scopes": { "gmailAccess": ["readonly", "modify"] } }
```

A node whose access the connection does not allow is refused when the run
starts (`not_allowed`). The node screen offers only the accesses the
connection allows. The per-service tiers are the `AccessSpec`s in
`nodes/src/nodes/core/google_access.py`; `https://mail.google.com/` covers
every Gmail scope and `gmail.modify` covers `gmail.readonly`
(`missing_scopes`).

## Token refresh

The server keeps the grant fresh. When a node asks for its connection and the
access token is missing or expires within five minutes, the server refreshes
it (through the grant's broker, `https` only and only a known broker host,
which a self-hosted server extends with `RR_OAUTH_BROKER_URL`; or through
Google's own token endpoint when the grant carries the client's id and
secret), stores the new grant in the connection, and serves it. The node is
handed the access token alone, never the refresh token. When Google or the
broker refuses the refresh, the connection is marked as needing sign-in, and
every run that names it is refused with `sign_in_needed` (`<name> (<whose>)
needs signing in again`) until its owner signs in again on the connection
screen.
