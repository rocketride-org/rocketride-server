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

<!-- ROCKETRIDE:GENERATED:PARAMS START -->
<!-- ROCKETRIDE:GENERATED:PARAMS END -->
