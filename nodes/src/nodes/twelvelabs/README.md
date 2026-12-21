# twelvelabs

A RocketRide video node that sends an incoming video to TwelveLabs and emits
the service's generated text response.

## About TwelveLabs

TwelveLabs is the video-analysis service that this node contacts. RocketRide
uploads a submitted video to it as a temporary asset and requests text
generated from that asset.

## What it does

The node receives `video` data, streams it to a temporary file as it arrives,
submits the completed file for analysis, and writes the returned text to
`text` when that lane has a listener. Pick it when a pipeline needs a hosted
analysis response for a complete video, rather than local playback,
transcription, or speech generation. There is no agent-tool interface.

## Lanes

| Lane in | Lane out | Description |
| --- | --- | --- |
| `video` | `text` | Submit the completed video stream and emit its generated text response. |

## Configuration

Choose a TwelveLabs connection for the node (see Authentication), and add
instructions only when the default description prompt is not enough. The node has one `default` profile, so profile selection itself
does not change its behavior.

### Instructions

The instruction strings are joined with newlines and sent as the analysis
prompt. Leave the list empty to use `Describe this video.`. Add instructions
when the response needs to answer a particular question or follow a particular
format; use separate entries for distinct constraints so they remain readable
in the configuration panel.

## Authentication

The node has no `apikey` field and holds no key. Its service declares a
`twelvelabs` credential, so the key is the one held by an **Agent Connections**
connection of the TwelveLabs type: add one in Settings → Agent Connections with
your TwelveLabs API key, then name it in the node's settings (yours, your team's or the workspace's; a node added on the canvas after your connections have loaded takes the type's standard name when a connection by that name is available to you, else the only connection of the type available to you; opening the settings of a node that names none selects that connection, and the node keeps it when you save the settings). The node fetches its key when the pipeline starts. A pipeline started while the node names no connection is
refused with `TASK_AUTH_REQUIRED` naming the node ("has no connection yet: pick one in its settings, or add one").

`TWELVELABS_BASE_URL` is no longer read by the node: set the address as the
**Custom endpoint** of the node's TwelveLabs connection. An endpoint behind a
private CA, or with a self-signed certificate, takes that CA's PEM certificate
in the connection's **CA certificate**, trusted beside the usual roots and the
server's outbound CA, never instead of them, and used only with a Custom
endpoint. The node builds the
SDK's base client, which reads no environment, so the variable changes nothing
the node sends (the SDK's `TwelveLabs` wrapper would have sent the requests to
that address). With the server's pre-launch check (shipping
separately), a pipe holding the node is refused while the variable is set in
the engine's environment. Each request, the video upload included, keeps the
SDK's own 600-second timeout.

## Notes

### Submission lifecycle and failures

Every stream is written to a temporary file as its chunks arrive (not buffered
in memory first). Once the stream ends, the file is uploaded as a TwelveLabs
asset (a direct upload), the node polls the asset every five seconds until it
is ready, fails if TwelveLabs reports it `failed`, and gives up once 15 minutes
have passed on the clock (the polls' own requests count toward them); then it
asks TwelveLabs to analyze the asset by its id. No index is created. It
attempts to delete both the asset and the local temporary file even when
processing fails; an empty service response is emitted as
`No data from TwelveLabs`.

When TwelveLabs stops an analysis at its response length limit
(`finish_reason` `length`), the node emits the partial text it returned and
logs the warning "TwelveLabs: the analysis stopped at the response length
limit (finish_reason length): the text is partial". An analysis that comes
back with an error and text but any other `finish_reason` keeps the text and
logs "TwelveLabs: the analysis came back with an error (<code>) and with text:
the text may be incomplete", quoting only TwelveLabs' error code. An analysis
error that comes with no text fails the video, naming TwelveLabs' error code.

### Limits

A video may be at most **200 MB** (200,000,000 bytes), TwelveLabs' limit for a
direct upload. A larger video is refused before anything is sent, with a
message naming the video, its size and the limit: shorten or compress it. The
node stops writing a stream to its temporary file once it passes 200 MB (it
only counts the rest), and refuses it when the stream ends.
TwelveLabs takes larger files only as a multipart upload to presigned URLs on
another host, and the node never uses that path. TwelveLabs' own analysis limits apply as well
(for example a video of 1 second to 1 hour).

The node does not retry. One failed request while it waits for the asset to be
ready (for example a rate limit, 429, or a server error, 5xx) fails the whole
video.

If the upload's answer never arrives (it times out, for example) after
TwelveLabs accepted the video, the node has no asset id and cannot delete the
asset: it stays in the TwelveLabs account until it is deleted there.

Every analysis names the model `pegasus1.5`. The model moved from `pegasus1.2`
because the index path that model needed is being withdrawn by TwelveLabs
(SDK 1.3.2 and later analyze a video only by URL, asset id or base64). The node
names the model rather than taking TwelveLabs' default, so a change of that
default cannot change a pipe's output without a change to the node.

### Input file suffix

The local temporary-file suffix follows the input MIME type for MP4, QuickTime,
AVI, WebM, Matroska, and MPEG video. Any other MIME type is written with an
`.mp4` suffix. This only determines the temporary filename; choose a MIME type
that accurately describes the input so the upload is not mislabeled.

### SDK version and redirects

The node pins `twelvelabs` 1.3.8, whose assets API and `analyze` by asset id
the driver calls. The node's TwelveLabs client follows no redirect: a 3xx
answer fails the request, where the SDK's default client followed it.

## Upstream docs

- [TwelveLabs documentation](https://docs.twelvelabs.io)


<!-- ROCKETRIDE:GENERATED:PARAMS START -->
<!-- Generated by nodes:docs-generate. Do not edit by hand. -->

## Schema

| Field | Type | Description | Default |
|---|---|---|---|
| `instructions` | `array<string>` | **Instructions**<br/>Instructions to guide TwelveLabs when analyzing the video. | `[]` |

## Dependencies

- `twelvelabs` `==1.3.8`

## Source

[<svg viewBox="0 0 16 16" width="15" height="15" fill="currentColor" aria-hidden="true" style="vertical-align:-0.15em;margin-right:0.35em"><path d="M8 0C3.58 0 0 3.58 0 8c0 3.54 2.29 6.53 5.47 7.59.4.07.55-.17.55-.38 0-.19-.01-.82-.01-1.49-2.01.37-2.53-.49-2.69-.94-.09-.23-.48-.94-.82-1.13-.28-.15-.68-.52-.01-.53.63-.01 1.08.58 1.23.82.72 1.21 1.87.87 2.33.66.07-.52.28-.87.51-1.07-1.78-.2-3.64-.89-3.64-3.95 0-.87.31-1.59.82-2.15-.08-.2-.36-1.02.08-2.12 0 0 .67-.21 2.2.82.64-.18 1.32-.27 2-.27.68 0 1.36.09 2 .27 1.53-1.04 2.2-.82 2.2-.82.44 1.1.16 1.92.08 2.12.51.56.82 1.27.82 2.15 0 3.07-1.87 3.75-3.65 3.95.29.25.54.73.54 1.48 0 1.07-.01 1.93-.01 2.2 0 .21.15.46.55.38A8.013 8.013 0 0016 8c0-4.42-3.58-8-8-8z"/></svg> View source](https://github.com/rocketride-org/rocketride-server/tree/develop/nodes/src/nodes/twelvelabs)
<!-- ROCKETRIDE:GENERATED:PARAMS END -->
