# Outlook Calendar tool node (`tool_outlook_calendar`)

Exposes the Microsoft Graph calendar API as agent tools: list/read events
(including calendarView expansion of recurring series), create/update/delete
events, respond to invitations, find meeting times, get free/busy schedules,
list/create calendars, and delta-sync a calendar view. Operates on the
acting user's calendar.

**Outlook Calendar** (`tool_outlook_calendar`) takes a Microsoft 365
connection in either of its modes (`"credentialModes": ["user", "app"]`): it
acts as the person who signed in, or as an Entra app for the one user the
connection names. The tools are the same in both modes.

## What it does

An agent-invocable tool node — no data flows through lanes. Each operation is
a `@tool_function` an agent calls on demand. Operational targets (event id,
calendar id) are always tool-call parameters, never node config. Outputs are
cleaned shapes (`id`, `subject`, `start`, `end`, `location`, `organizer`,
`attendees`, `isAllDay`, `isCancelled`, `seriesMasterId`, `recurrence`,
`onlineMeeting`, `webLink`, `bodyPreview` for events; `id`, `name`,
`isDefaultCalendar`, `canEdit`, `owner` for calendars), not raw Graph JSON.

## Configuration

| Field | Notes |
|-------|-------|
| `connection` | The node's Microsoft 365 connection, by name, in either mode. See Setup. |
| `outlookCalendarAccess` | `readonly` or `write` (default). Resolved by the shared `OUTLOOK_CALENDAR` spec in `core/microsoft_access.py`; scopes are never hand-entered. Node configuration, never a per-call parameter. The connection must allow the level, in either mode. |

### Access tiers → scopes

| Tier | Scope | Capability |
|------|-------|------------|
| `readonly` | `Calendars.Read` | list/read events and calendars, find meeting times, get schedules, and delta-sync only |
| `write` | `Calendars.ReadWrite` | full read/write (default) — create/update/delete events, respond to invitations, and create calendars, plus everything `readonly` grants |

No gate flags — unlike Outlook Mail's hard-delete flag, event deletion here
needs only the `write` tier.

## Tools

- **Read:** `outlook_calendar_list_events` (calendarView, recurring series
  expanded), `outlook_calendar_get_event`, `outlook_calendar_find_meeting_times`,
  `outlook_calendar_get_schedule`, `outlook_calendar_list_calendars`,
  `outlook_calendar_delta_sync`.
- **Write:** `outlook_calendar_create_event`, `outlook_calendar_update_event`
  (PATCH — only provided fields change), `outlook_calendar_delete_event`,
  `outlook_calendar_respond` (accept/decline/tentativelyAccept),
  `outlook_calendar_create_calendar`.
- **Diagnostics:** `outlook_calendar_check_connection` probes Graph and, in
  the user mode, checks that the scopes the sign-in granted cover the
  configured access level.

## Setup

Outlook Calendar takes a **Microsoft 365** connection, named in its config.
The config is the same in both of the connection's modes, and names no user:

```jsonc
"config": { "connection": "Microsoft 365", "outlookCalendarAccess": "write" }
```

The connection says which levels of `outlookCalendarAccess` it allows. When
the pipeline starts, a node whose `outlookCalendarAccess` the connection does
not allow is refused (reason `not_allowed`), in either mode. The connection's
**Sign in** setting picks the mode:

- **Sign in as a user** (`user`): a person creates the connection on the
  connection screen (Settings > Agent Connections) and signs in with
  Microsoft there. Signing in asks Microsoft for exactly the delegated scopes
  of the levels the connection allows (`Calendars.Read` or
  `Calendars.ReadWrite`). The server keeps the sign-in fresh and hands the
  node a short-lived access token only. The node acts as the person who
  signed in (`/me`).
- **App registration** (`app`): the connection holds an Entra app's Tenant ID,
  Client ID and Client secret, and the one user the app acts for (Act as user
  (UPN), `userPrincipalName`). The node trades the secret for a Graph token
  itself on its first Graph request, and acts as that user
  (`/users/{upn}`). A connection that names no Act as user is refused at the
  start: every Outlook Calendar call targets one user's calendar. The app
  must be granted the Graph `Calendars.Read` and/or `Calendars.ReadWrite`
  application permission, matching the configured level, with admin consent.

See the parent README's Authentication section for the connection and both
modes.

## Limits

- `outlook_calendar_create_event` / `outlook_calendar_update_event` accept
  `start`/`end` as either a plain `'YYYY-MM-DDTHH:MM:SS'` string (wrapped as
  UTC) or an already-shaped `{dateTime, timeZone}` object.
- `attendees` invites are sent by Graph itself as part of creating/updating
  the event — the `write` tier gates the Graph call, not a separate "send"
  step.
- `outlook_calendar_find_meeting_times` (`findMeetingTimes`) needs a
  delegated (signed-in user) context on Microsoft's side and may not be
  supported in the connection's app mode.
- `outlook_calendar_delta_sync` takes `start`/`end` on the first call; pass
  the returned `delta_link` back in on subsequent calls to fetch only what
  changed. Only a link of the shape the first call returns is sent: https on
  `graph.microsoft.com`, path `/v1.0/me/calendarView/delta` in the user mode,
  or `/v1.0/users/<user>/calendarView/delta` in the app mode, for the user the
  connection acts for and no other. Any other link is refused.
  One call follows Graph's pages up to 50; past that it returns `next_link`
  with `delta_link` null, and passing `next_link` back as `delta_link`
  fetches the rest.
- Rate limits are per Entra app / tenant; the node retries `429`/`5xx` with
  exponential backoff.

## Examples

An agent creates a meeting and later syncs changes:

```text
outlook_calendar_create_event { "subject": "Sync", "start": "2026-08-11T14:00:00",
                                 "end": "2026-08-11T14:30:00",
                                 "attendees": ["alex@contoso.com"] }
outlook_calendar_delta_sync   { "start": "2026-08-01T00:00:00", "end": "2026-08-08T00:00:00" }
outlook_calendar_delta_sync   { "delta_link": "<deltaLink from the previous call>" }
```

## Upstream docs

- Microsoft Graph calendar API: https://learn.microsoft.com/en-us/graph/api/resources/calendar
- Event: https://learn.microsoft.com/en-us/graph/api/resources/event
- Find meeting times: https://learn.microsoft.com/en-us/graph/api/user-findmeetingtimes
- Get schedule: https://learn.microsoft.com/en-us/graph/api/calendar-getschedule
- Delta query: https://learn.microsoft.com/en-us/graph/delta-query-events

## Troubleshooting

- **Scope / 403 errors:** call `outlook_calendar_check_connection`; if scopes
  are missing, allow the level on the Microsoft 365 connection and sign in
  again there (user mode), or grant and consent the Entra app permission (app
  mode).
- **Start refused `not_allowed`:** the connection does not allow the node's
  `outlookCalendarAccess`, in either mode.
- **Start refused: the connection names no user to act as:** the connection
  is in the app mode and has no Act as user; give it the user principal name
  of the user whose calendar the node works on.
- **Start refused `sign_in_needed`:** Microsoft does not accept the
  connection's sign-in (user mode); sign in again on the connection screen.
- **`outlookCalendarAccess` is `readonly`:** every write tool raises
  `MicrosoftAccessError`; raise `outlookCalendarAccess` to `write`.
- **`outlook_calendar_find_meeting_times` fails in the app mode:** this
  endpoint needs a delegated (signed-in user) context; use a connection in
  the user mode, or `outlook_calendar_get_schedule` instead.

<!-- ROCKETRIDE:GENERATED:PARAMS START -->
<!-- ROCKETRIDE:GENERATED:PARAMS END -->
