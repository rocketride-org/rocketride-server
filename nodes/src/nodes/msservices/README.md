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

### Connection

`authMode` chooses how the node signs in. `settings`, the default and what a
pipe without `authMode` gets, is the sign-in above: the node signs in with
`clientId` and `clientSecret` itself, exactly as before. `connection` runs the
node on a SharePoint (app) connection of the `microsoft` type (Settings >
Agent Connections), which holds the tenant, the app's client id and its
secret: every Graph request goes to the egress proxy, which signs in with them
and writes the token, and the node holds none of them. Leave `clientId` and
`clientSecret` empty in that mode. `tenant` stays required in both modes and
is still the endpoint's key, so a pipe switched to its connection keeps its
objects' URLs and its scan state; a start or a validation refuses a connection
whose tenant is not the node's, naming both.

In the connection mode a small file is written as two requests (its content,
then its times) where the settings mode sends one `$batch`, which the
connection does not allow. Graph's next-page links are followed through the
proxy; a link that is not Graph's own is not followed. Download and upload
links Graph hands back (pre-authorized URLs on the SharePoint host) are used
directly in both modes, and carry no key. Saving the node no longer signs in
when it is in the connection mode: the connection is first used when the
pipeline runs.

## Notes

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
next. Only Graph's answer reports it deleted: Graph's own "not there" (404),
or an item Graph finds in another folder than the one it was stored under (it
was moved), which is reported deleted from the stored path. A file renamed in
place still reads as present under its old name (R405).

<!-- ROCKETRIDE:GENERATED:PARAMS START -->
<!-- ROCKETRIDE:GENERATED:PARAMS END -->
