# msservices

A RocketRide endpoint for Microsoft 365: SharePoint document libraries, reached
through the Microsoft Graph API.

## What it does

The node scans a Microsoft 365 tenant and feeds what it finds into the pipeline
on the `tags` lane, or writes to a drive as a target. It registers one service,
`ms-sharepointcpp`, over a Graph connector. The service is marked internal, so
it is not offered on the canvas and is reached through task or pipeline
configuration.

## Lanes

| Input | Output | Description |
| ----- | ------ | ----------- |
| `_source` | `tags` | Emits the scanned items to be processed. |

## Configuration

The service authenticates as a registered Entra ID application, so it takes a
`clientId` and a `clientSecret`. Include paths begin with the container: a site,
then a drive.

### ms-sharepointcpp

Set `tenant` to the directory (tenant) id the application belongs to.

## Notes

### What a lasting failure costs

A Graph request is tried up to 10 times, counted in ONE place: the call that
knows which answers this caller accepts. An ask itself is a single attempt, so
the tries are not multiplied as they were (10 asks of 10 tries each: about 25
minutes with no answer, about 90 minutes throttled). What a failure that lasts
costs now, before the object (or the scan) fails:

- **No answer** (the network): each try waits 15 s, so 10 tries cost about
  2.5 minutes per request.
- **Throttled** (HTTP 429): each try waits what Graph's `Retry-After` says,
  or 60 s when it says nothing, so 9 waits cost about 9 minutes per request
  without a `Retry-After`. A `Retry-After` is always honoured as sent.
- **Any other answer the call does not expect** (a 5xx, say): the same 10
  tries, 15 s apart, about 2.5 minutes.

Two paths count their own tries, because they do not go through that call:
the sign-in (up to `MS_MAX_TOKEN_RETRIES`) and a download's parts (up to
`SHAREPOINT_MAX_RETRIES`). Both retry a request that could not reach Graph.

### SharePoint stat

A SharePoint stat whose lookup fails (no client, or a request that failed or
ran out of retries) fails that one object, and the task goes on with the
next. Only Graph's answer reports it deleted: Graph's own "not there" (404),
or an item Graph finds in another folder than the one it was stored under (it
was moved), which is reported deleted from the stored path. A file renamed in
place still reads as present under its old name (R405).

<!-- ROCKETRIDE:GENERATED:PARAMS START -->
<!-- ROCKETRIDE:GENERATED:PARAMS END -->
