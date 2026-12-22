# Outlook Calendar

Microsoft Outlook Calendar operations exposed as agent **tools**, backed by the
[Microsoft Graph calendar API](https://learn.microsoft.com/en-us/graph/api/resources/calendar).
Operates on the acting user's calendar.

## What it does

List and read events (including calendarView expansion of recurring series
into occurrences), create/update/delete events, respond to invitations, find
meeting times, get free/busy schedules, list/create calendars, and
delta-sync a calendar view. Two access tiers gate the surface — `readonly`
and `write` (default).

## Agent tools

| Tool | Graph call | Purpose |
| --- | --- | --- |
| `outlook_calendar_list_events` | `GET [/calendars/{id}]/calendarView` | List events in a window (recurring series expanded). |
| `outlook_calendar_get_event` | `GET /events/{id}` | Get a single event by id. |
| `outlook_calendar_create_event` | `POST [/calendars/{id}]/events` | Create an event, optionally inviting attendees (write tier). |
| `outlook_calendar_update_event` | `PATCH /events/{id}` | Update an event — only provided fields change (write tier). |
| `outlook_calendar_delete_event` | `DELETE /events/{id}` | Delete an event (write tier). |
| `outlook_calendar_respond` | `POST /events/{id}/{accept\|decline\|tentativelyAccept}` | Respond to a meeting invitation (write tier). |
| `outlook_calendar_find_meeting_times` | `POST /findMeetingTimes` | Suggest meeting times for a set of attendees. |
| `outlook_calendar_get_schedule` | `POST /calendar/getSchedule` | Get free/busy schedule information for mailboxes. |
| `outlook_calendar_list_calendars` | `GET /calendars` | List the mailbox's calendars. |
| `outlook_calendar_create_calendar` | `POST /calendars` | Create a new calendar (write tier). |
| `outlook_calendar_delta_sync` | `GET /calendarView/delta` | Incrementally sync a calendar view via a caller-provided delta link. |
| `outlook_calendar_check_connection` | `GET /calendar` + scope report | Diagnostics — connection and scope coverage. |

## Wiring

This is a `tool` node: wire it to an agent via `control` (class `tool`),
alongside the agent's required `memory` node:

```jsonc
{
  "id": "tool_outlook_calendar_1",
  "provider": "rocketride.tool_outlook_calendar",
  "config": { "connection": "Microsoft 365", "outlookCalendarAccess": "write" },
  "control": [{ "classType": "tool", "from": "agent_rocketride_1" }]
}
```

Outlook Calendar (app) is the provider `rocketride.tool_outlook_calendar_app`,
with
`"config": { "connection": "Contoso app", "userPrincipalName": "alex@contoso.com", "outlookCalendarAccess": "write" }`.

The agent discovers the `outlook_calendar_*` tools and calls them per its instructions.

## Configuration

| Field | Required | Notes |
| --- | --- | --- |
| `connection` | yes | Outlook Calendar: a Microsoft 365 connection. Outlook Calendar (app): a Microsoft 365 users (app) connection. |
| `userPrincipalName` | Outlook Calendar (app) | The Acting User's UPN; app-only calls target `/users/{upn}`. The connection must allow it. |
| `outlookCalendarAccess` | no | `readonly` or `write` (default). Resolved by the shared `OUTLOOK_CALENDAR` access spec; scopes are never hand-entered. For Outlook Calendar, the connection must allow the level. |

## Where to get your credentials

**Outlook Calendar:** add a Microsoft 365 connection on the connection screen
(Settings > Agent Connections), allow the `outlookCalendarAccess` levels the
pipeline needs, and sign in with Microsoft. The sign-in asks for delegated
`Calendars.Read` or `Calendars.ReadWrite`.

**Outlook Calendar (app):** register an app in the **Entra admin center**
(`entra.microsoft.com` > App registrations), grant it the Graph
`Calendars.Read` and/or `Calendars.ReadWrite` application permission matching
the configured level, with admin consent, and add a Microsoft 365 users (app)
connection with its tenant ID, client ID, client secret, and the users it
allows.

Never commit credentials: they live in the connection, never in the node's
config.

## Reference

<!-- ROCKETRIDE:GENERATED:PARAMS START -->
<!-- ROCKETRIDE:GENERATED:PARAMS END -->
