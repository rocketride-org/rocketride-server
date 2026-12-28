---
title: Google Account Sign-In
description: "How the Login with Google button works for nodes that call Google services, such as the Gmail tool, from the VS Code extension."
sidebar_position: 4
---

# Google account sign-in (the Google connection)

Every Google node reaches Google through one kind of connection, the Google
connection (type `google`, standard name `Google`), never through a token, key
or account in the node's settings. The node names the connection in the
pipeline file, and the connection states how it reaches Google, in one of three
credential modes:

| Credential mode | The connection holds | Nodes that take it |
|---|---|---|
| **Sign in as a user** (`user`) | the grant of a person's Google sign-in | Gmail, Drive, Docs, Calendar, Sheets |
| **Service account** (`serviceAccount`) | a Google Cloud service account's JSON key; optionally a **Project ID**, the Google Cloud project the Cloud nodes work in when it is not the key's; optionally **Act as user**, the Google Workspace user it acts for through its domain-wide delegation; optionally a Cloud Storage endpoint and its CA | Gmail, Drive, Docs, Calendar, Sheets; Firestore, Cloud Storage, Vertex AI Vector Search |
| **API key** (`apiKey`) | a Gemini API key (Google AI Studio) | Gemini, Gemini Vision, Accessibility Describe |

One node serves each product whichever way its connection signs in: Gmail on a
sign-in acts as the person who signed in, and on a service account acts for
the connection's Act as user, for runs with no one signing in (schedules,
webhooks). Gmail needs an Act as user on a service account (a service account
has no mailbox); the other Workspace nodes, given none, act as the service
account itself and reach only what is shared with its email. The Google Cloud
nodes work in the connection's Project ID, or in the project the key names when
that is empty. A node refuses, when the run starts, a
connection in a mode it does not take (an API key on Gmail, say).

The rest of this page is the sign-in mode. A person signs in with their Google
account on the connection screen, and the node names the connection in the
pipeline file. Pipeline file:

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

## Signing in

1. In Settings > Agent Connections (or from the node's Connection field), add
   a Google connection and choose **Sign in as a user**. Its name is offered
   as `Google`.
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
   field `grant` (stored as `user.grant`, the sign-in mode's own), and the accesses the grant covers become what the connection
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
starts (`not_allowed`), whether the connection signs in as a user or as a
service account. A service account that acts for a Workspace user (the
connection has an Act as user) does so through domain-wide delegation, so the
accesses must also be authorized for its client ID in the Google Workspace
Admin console's domain-wide delegation, or Google refuses the first call. A
service account with no Act as user acts as itself and needs no delegation; it
reaches only what is shared with its email. The node screen offers only the
accesses the connection allows. The per-service tiers are the `AccessSpec`s in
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
