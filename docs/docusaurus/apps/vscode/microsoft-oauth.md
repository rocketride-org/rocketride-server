---
title: Microsoft Account Sign-In
description: "How the Login with Microsoft button works for nodes that call Microsoft 365 services such as Excel, Word, OneDrive and Outlook."
sidebar_position: 6
---

# Microsoft account sign-in (sign-in connections)

The Microsoft 365 nodes (Excel, Word, OneDrive, Outlook Mail, Outlook
Calendar) reach Microsoft Graph through a connection, never through a token in
the node's settings. There are two kinds:

- **A Microsoft 365 sign-in connection** (type `microsoft`, standard name
  `Microsoft 365`): a person signs in with their Microsoft account on the
  connection screen. The nodes `tool_excel`, `tool_word`, `tool_onedrive`,
  `tool_outlook_mail` and `tool_outlook_calendar` take one.
- **A Microsoft 365 users connection** (type `microsoft_users`, standard name
  `Microsoft 365 users app`): an Entra app registration with a client secret,
  acting as the users the connection allows. The nodes `tool_word_app`,
  `tool_onedrive_app`, `tool_outlook_mail_app` and `tool_outlook_calendar_app`
  take one. See
  [App authentication](#app-authentication-client-credentials).

A node names its connection in the pipeline file. Pipeline file:

```json
{
  "id": "mail_1",
  "provider": "rocketride.tool_outlook_mail",
  "config": { "connection": "Microsoft 365", "outlookMailAccess": "readonly" }
}
```

The run finds the name as the person's own Microsoft 365 connection, else
their home team's, else the workspace's. The sign-in grant is a secret field of
the connection, kept in the server's keyring. It is never in a pipeline file
and never a node setting.

:::note Broker rollout in progress
The hosted OAuth broker's Microsoft provider and its bounce page are being
built in the cloud repo; signing in on a Microsoft 365 connection works once
they ship. The [app-only (client credentials)](#app-authentication-client-credentials)
path below does not depend on the broker.
:::

## Signing in

1. In Settings > Agent Connections (or from the node's Connection field), add
   a Microsoft 365 connection. Its name is offered as `Microsoft 365`.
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
starts (`not_allowed`: `<name> (<whose>) does not allow modify`). The node
screen offers only the accesses the connection allows.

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

## App authentication (client credentials)

The `*_app` nodes (`tool_word_app`, `tool_onedrive_app`,
`tool_outlook_mail_app`, `tool_outlook_calendar_app`) act
as an Entra app registration with its own client credentials, held by a
Microsoft 365 users connection, instead of a signed-in person. This path does
not depend on the OAuth broker.

:::caution Excel is user sign-in only
Microsoft Graph's workbook (Excel) API does not support application
permissions — an app-only token is rejected regardless of what the app
registration has been granted. Use `tool_excel` on a Microsoft 365 sign-in
connection, with the delegated `Files.ReadWrite` permission. Do not add Excel
to the app-only walkthrough below.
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
5. Add a **Microsoft 365 users** connection in **Settings > Agent
   Connections** (kept encrypted in the server's keyring), for yourself, a
   team or the workspace. The node holds none of the app's credentials; the
   connection holds:

   | Connection field | Value |
   | --- | --- |
   | Tenant ID | the Entra tenant (directory) ID, or a domain such as `contoso.onmicrosoft.com` |
   | Client ID | the app registration's application (client) ID |
   | Client secret | the client secret value from step 4 |

   What the connection allows is the users the app may act as: the values
   of the node's `userPrincipalName` setting, listed in the connection's
   allowed part.
6. Fill in the node's config. Pipeline file:

   ```json
   {
     "id": "mail_1",
     "provider": "rocketride.tool_outlook_mail_app",
     "config": { "connection": "Microsoft 365 users app", "userPrincipalName": "ana@contoso.com" }
   }
   ```

   Application permissions are not scoped to a mailbox or drive by
   themselves — every Graph call the node makes targets
   `/users/{userPrincipalName}` (mail, calendar) or that user's OneDrive, so
   `userPrincipalName` selects whose data the app-only credentials act on.
   A run is refused at its start (`not_allowed`) when the node's acting user
   is not one the connection allows, so a node acts only as an allowed user.
   Beyond that, the app-only credentials reach whatever the app's Graph
   permissions allow (OneDrive's check of an invite recipient looks up one
   user's directory profile, and Outlook Calendar reads free/busy
   schedules): give the app only the permissions its nodes need.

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
configured `userPrincipalName` — RocketRide narrows only which users a node
may act as. To restrict the app's reach at the Microsoft 365 side:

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
