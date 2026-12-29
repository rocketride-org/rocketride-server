---
title: Microsoft Account Sign-In
description: "How the Login with Microsoft button works for nodes that call Microsoft 365 services such as Excel, Word, OneDrive and Outlook."
sidebar_position: 6
---

# Microsoft account sign-in (the Microsoft 365 connection)

The Microsoft 365 nodes (Excel, Word, OneDrive, Outlook Mail, Outlook
Calendar: `tool_excel`, `tool_word`, `tool_onedrive`, `tool_outlook_mail`,
`tool_outlook_calendar`) reach Microsoft Graph through one kind of connection,
the **Microsoft 365** connection (type `microsoft`, standard name
`Microsoft 365`), never through a token in the node's settings. The
connection states how it signs in, its credential mode:

- **Sign in as a user** (`user`): a person signs in with their Microsoft
  account on the connection screen, and the node calls Graph as that person
  (`/me`). Every Microsoft 365 node takes this mode.
- **App registration** (`app`): an Entra app registration with a client
  secret, acting for the one user the connection names (its **Act as user**),
  and the node calls Graph as that user (`/users/{upn}`). Word, OneDrive,
  Outlook Mail and Outlook Calendar take this mode; Excel does not. See
  [App registration](#app-registration-client-credentials).

There is one node per service, whichever way its connection signs in: the
same pipeline runs on a connection in either mode its nodes take. A
connection in a mode the node does not take is refused at validate and when
the run starts.

A node names its connection in the pipeline file. Pipeline file:

```json
{
  "id": "mail_1",
  "provider": "rocketride.tool_outlook_mail",
  "config": { "connection": "Microsoft 365", "outlookMailAccess": "readonly" }
}
```

The run finds the name as the person's own Microsoft 365 connection, else
their home team's, else the workspace's. The sign-in grant, and in the app
mode the client secret, are secret fields of the connection, kept in the
server's keyring. They are never in a pipeline file and never a node setting.
Nor is the user an app acts for: that is the connection's, so each caller's
own connection decides whose data the node reaches.

:::note Broker rollout in progress
The hosted OAuth broker's Microsoft provider and its bounce page are being
built in the cloud repo; signing in on a Microsoft 365 connection works once
they ship. The [app registration](#app-registration-client-credentials)
mode below does not depend on the broker.
:::

## Signing in

1. In Settings > Agent Connections (or from the node's Connection field), add
   a Microsoft 365 connection. Its name is offered as `Microsoft 365`. Choose
   **Sign in as a user**.
2. Tick the accesses the connection allows (for example Outlook Mail
   `readonly`), then click **Sign in with Microsoft**.
3. The sign-in runs through RocketRide's OAuth broker
   (`https://oauth2.rocketride.ai/microsoft`), asking for the Graph scopes of
   every access the connection allows, plus identity (`openid email
   profile`). On the web it opens in a window of its own, so the connection
   screen and its unsaved changes stay as they are. In VS Code, Microsoft's
   consent screen cannot render inside a webview, so the extension opens the
   system browser, and the return comes back through the editor's deep link
   `<uriScheme>://rocketride.rocketride/auth/microsoft`.
4. The broker exchanges the code with its own verified Entra application; no
   client secret reaches the editor. The grant becomes the connection's secret
   field `grant`, and the accesses the grant covers become what the connection
   allows. Save the connection.

Signing in again on the same connection replaces the grant and what it
allows. To use a wider access later, tick it and sign in again.

## Scopes and access tiers

Each Microsoft 365 node has an access setting (`excelAccess`, `wordAccess`,
`onedriveAccess`, `outlookMailAccess`, `outlookCalendarAccess`). The node's
`services.json` declares it as the setting a connection narrows
(`"scopes": [{ "field": "outlookMailAccess" }]`), and the connection holds
which values it allows. A connection in the keyring:

```json
{ "scopes": { "outlookMailAccess": ["readonly", "send"] } }
```

A node whose access the connection does not allow is refused when the run
starts (`not_allowed`: `<name> (<whose>) does not allow modify`), in either
credential mode. The node screen offers only the accesses the connection
allows. The scopes below are what a sign-in asks Microsoft for; the app
registration's application permissions are in
[its walkthrough](#entra-app-registration-walkthrough).

| Service | Tiers | Scopes |
| --- | --- | --- |
| Excel | `readonly`, `write` (default) | `Files.ReadWrite` / `Files.ReadWrite` (Graph's workbook API accepts only delegated `Files.ReadWrite`, reads included; the `readonly` tier is a node-side write gate) |
| Word | `readonly`, `write` (default) | `Files.Read` / `Files.ReadWrite` |
| OneDrive | `readonly`, `write` (default) | `Files.Read` / `Files.ReadWrite` (sign-in also requests `User.ReadBasic.All` for invite recipient lookup; personal accounts cannot grant it, and the invite gate then refuses invites) |
| Outlook Mail | `readonly`, `send`, `modify` (default) | `Mail.Read` / `Mail.Read` + `Mail.Send` / `Mail.ReadWrite` + `Mail.Send` |
| Outlook Calendar | `readonly`, `write` (default) | `Calendars.Read` / `Calendars.ReadWrite` |

The per-service tiers are the `AccessSpec`s in
`nodes/src/nodes/core/microsoft_access.py`. A family's `.ReadWrite` (or
`.ReadWrite.All`) scope covers the matching `.Read` scope, and any `.All`
scope covers the same scope without `.All` (`missing_scopes`).

## Token refresh

The server keeps the grant fresh. When a node asks for its connection and the
access token is missing or expires within five minutes, the server sends the
refresh token to the grant's broker (`https` only, and only a known broker
host; a self-hosted server adds its own with `RR_OAUTH_BROKER_URL`), stores
the new grant in the connection, and serves it. The node is handed the access
token alone, never the refresh token. When Microsoft or the broker refuses the
refresh, the connection is marked as needing sign-in, and every run that
names it is refused with `sign_in_needed` (`<name> (<whose>) needs signing in
again`) until its owner signs in again on the connection screen.

## App registration (client credentials)

A Microsoft 365 connection in its **App registration** mode holds an Entra
app registration's own client credentials and the one user it acts for,
instead of a person's sign-in. The Word, OneDrive, Outlook Mail and Outlook
Calendar nodes take it, the same nodes that take a sign-in. The node trades
the client secret for a Graph token itself, at `login.microsoftonline.com`,
on its first Graph request: a secret Microsoft does not accept passes the
start and fails that request. This mode does not depend on the OAuth broker.

:::caution Excel is user sign-in only
Microsoft Graph's workbook (Excel) API does not support application
permissions — an app-only token is rejected regardless of what the app
registration has been granted. `tool_excel` takes a Microsoft 365 connection
in its **Sign in as a user** mode only (`"credentialModes": ["user"]`), with
the delegated `Files.ReadWrite` permission; a connection in the app mode is
refused. Do not add Excel to the walkthrough below.
:::

### Entra app registration walkthrough

1. In the **Entra admin center** (`entra.microsoft.com`) go to
   **App registrations** → **New registration**. Register a
   **single-tenant** app (accounts in this organizational directory only).
2. Under **API permissions**, add **Microsoft Graph** →
   **Application permissions** (not delegated) matching each service the
   node will use **and the access tier configured on that node**. The engine
   checks the token's granted permissions against the tier's required scopes
   (`missing_scopes` in `core/microsoft_access.py`); an `.All` application
   permission satisfies the matching delegated scope name.

   | Service | Tier | Application permission |
   | --- | --- | --- |
   | Word | `readonly` | `Files.Read.All` |
   | Word | `write` (default) | `Files.ReadWrite.All` |
   | OneDrive | `readonly` | `Files.Read.All` |
   | OneDrive | `write` (default) | `Files.ReadWrite.All` |
   | OneDrive | any, when `onedrive.allowPublicSharing` is off and the agent uses `onedrive_invite` | `User.Read.All` (directory lookup of invite recipients; without it the invite fails closed) |
   | Outlook Mail | `readonly` | `Mail.Read` |
   | Outlook Mail | `send` | `Mail.Read` + `Mail.Send` |
   | Outlook Mail | `modify` (default) | `Mail.ReadWrite` + `Mail.Send` |
   | Outlook Calendar | `readonly` | `Calendars.Read` |
   | Outlook Calendar | `write` (default) | `Calendars.ReadWrite` |

   `Mail.Send` is a separate action permission — `Mail.ReadWrite` does not
   imply it, so the `send` and `modify` tiers list both.
3. Click **Grant admin consent for &lt;tenant&gt;** — application permissions
   are tenant-wide and require an admin to consent; the app cannot self-consent.
4. Under **Certificates & secrets**, create a **client secret** and copy its
   value immediately (it is not shown again).
5. Add a **Microsoft 365** connection in **Settings > Agent Connections**
   (kept encrypted in the server's keyring), for yourself, a team or the
   workspace, and choose **App registration**. The node holds none of the
   app's credentials; the connection holds:

   | Connection field | Value |
   | --- | --- |
   | Tenant ID | the Entra tenant (directory) ID, or a domain such as `contoso.onmicrosoft.com` |
   | Client ID | the app registration's application (client) ID |
   | Client secret | the client secret value from step 4 |
   | Act as user (UPN) | the user principal name of the one user the app acts for, such as `ana@contoso.com` |

   Tick the accesses the connection allows, as for a sign-in: a node whose
   access the connection does not allow is refused when the run starts.
6. Name the connection in the node's config, as for a sign-in. Pipeline file:

   ```json
   {
     "id": "mail_1",
     "provider": "rocketride.tool_outlook_mail",
     "config": { "connection": "Contoso app", "outlookMailAccess": "send" }
   }
   ```

   Application permissions are not scoped to a mailbox or drive by
   themselves — every Graph call the node makes targets
   `/users/{upn}` (mail, calendar) or that user's OneDrive, so the
   connection's Act as user selects whose data the app-only credentials act
   on. A connection that names no Act as user is refused when the run starts,
   with a sentence naming the node and the connection: every Word, OneDrive,
   Outlook Mail and Outlook Calendar call needs one user. A name holding `/`,
   `?`, a backslash, whitespace or a control character is refused at start;
   other characters a URL reserves are sent encoded, so a guest's user
   principal name (with `#EXT#`) works as written. The node config names no
   user: a pipeline that still stores `userPrincipalName` is refused as an
   unknown setting. Beyond that one user, the app-only credentials reach
   whatever the app's Graph permissions allow (OneDrive's check of an invite
   recipient looks up one user's directory profile, and Outlook Calendar
   reads free/busy schedules): give the app only the permissions its nodes
   need.

### App-only limitations

- **Excel:** not available under app-only auth (see the caution above).
- **OneDrive `onedrive_restore`:** Graph's item restore is OneDrive Personal
  only; the tool refuses up front under app-only auth, which is always a
  work/school tenant. Use the OneDrive web recycle bin instead.
- **Outlook Calendar `outlook_calendar_find_meeting_times`:** Graph's
  `findMeetingTimes` needs a signed-in user context and may not be
  supported under client credentials.

### Narrowing app-only access

`Files.ReadWrite.All`, `Mail.ReadWrite`, and `Calendars.ReadWrite` grant the
app access to every mailbox/calendar/drive in the tenant, not just the
connection's Act as user — RocketRide holds a node only to the one user its
connection names. To restrict the app's reach at the Microsoft 365 side:

- **Mail and calendar:** Exchange Online's
  [`New-ApplicationAccessPolicy`](https://learn.microsoft.com/en-us/powershell/module/exchange/new-applicationaccesspolicy)
  restricts an application permission grant to a mail-enabled security group
  of specific mailboxes, so the app can only act on the users in that group
  even though the Graph permission is tenant-wide.
- **Files (OneDrive/SharePoint):** the sites-selected pattern
  (`Sites.Selected` plus a site-level permission grant) narrows file access
  to specific SharePoint sites rather than every drive in the tenant; the
  bundled OneDrive node declares `Files.ReadWrite.All` and does not use
  `Sites.Selected`, so adopting it is a deployment-side choice, not something
  the node configures.

Both mechanisms are configured directly against Microsoft 365 / Entra, not
through RocketRide.
