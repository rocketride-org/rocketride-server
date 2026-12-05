# msservices

RocketRide source endpoints for Microsoft 365: SharePoint document libraries and
Outlook mailboxes, both reached through the Microsoft Graph API.

## What it does

The node scans a Microsoft 365 tenant and feeds what it finds into the pipeline
on the `tags` lane. It registers three services over one shared Graph connector:
`ms-sharepointcpp` for SharePoint drives, and `outlook-enterprise` and
`outlook-personal` for mailboxes, which differ only in how they authenticate.
The services are marked internal, so they are not offered on the canvas and are
reached through task or pipeline configuration.

## Lanes

| Input | Output | Description |
| ----- | ------ | ----------- |
| `_source` | `tags` | Emits the scanned items to be processed. |

## Configuration

Every service authenticates as a registered Entra ID application, so all of them
take a `clientId` and a `clientSecret`. Include paths begin with the container:
a site or drive for SharePoint, a mailbox folder for Outlook.

### ms-sharepointcpp

Set `tenant` to the directory (tenant) id the application belongs to.

### outlook-enterprise

Set `tenant` as above. The application authenticates on its own behalf, so it
reaches the mailboxes its Graph permissions allow.

### outlook-personal

Takes a `refreshToken` instead of a tenant, since a personal account
authenticates as the signed-in user rather than as the directory.

## Notes

### One library, three services

All three services name the same `msservices` library, which the engine loads
once, on the first lookup of any of them. That load registers the factories of
all three. Outlook is a source only; configuring it as a target is refused.

### What a lasting failure costs

The call that makes a Graph request asks up to 10 times, and each ask is up
to 10 tries of its own. What a failure that lasts costs, before the object
(or the scan) fails, depends on how it fails:

- **No answer** (the network): each try waits 15 s, so 10 x 10 tries cost
  about 25 minutes per request.
- **Throttled** (HTTP 429): each try waits what Graph's `Retry-After` says,
  or 60 s when it says nothing, so 10 x 9 waits cost about 90 minutes per
  request without a `Retry-After`.
- **Any other answer the call does not expect** (a 5xx, say): it is not
  tried again within the ask; the call asks again 15 s later, so 10 asks
  cost about 150 s.

### SharePoint stat

A SharePoint stat whose lookup fails (no client, or a request that failed or
ran out of retries) fails that one object, and the task goes on with the
next; only Graph's own answer that the item is not there reports it deleted.
Outlook's stat is unchanged: a failed client or lookup still reports the
message deleted.

<!-- ROCKETRIDE:GENERATED:PARAMS START -->
<!-- ROCKETRIDE:GENERATED:PARAMS END -->
