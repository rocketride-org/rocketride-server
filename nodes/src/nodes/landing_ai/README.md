# landing_ai

A RocketRide document-processing package with separate Landing.ai Parse and Extract services: use Parse to turn an incoming document into Markdown and tables, then Extract when that Markdown must conform to a JSON Schema.

## About Landing.ai

Landing.ai provides Agentic Document Extraction (ADE), a document-processing
service for converting unstructured files into usable text and structured
data. In this package, ADE supplies a parsing operation and a schema-guided
extraction operation, which can be composed in a RocketRide pipeline.

## What it does

Landing.ai Parse receives document bytes on the `tags` lane and emits the ADE
Markdown response and any table chunks. Landing.ai Extract receives parsed
Markdown on `text`, calls ADE with an uploaded JSON Schema, and emits the
result as either an answer or one or more documents. Pick this package when
you need both operations from the same ADE service; choose Parse alone when
you only need readable document text and tables.

## Lanes

| Lane in | Lane out | Description |
| --- | --- | --- |
| `tags` | `text` | Landing.ai Parse writes the document Markdown response. |
| `tags` | `table` | Landing.ai Parse writes each ADE chunk whose type is `table`. |
| `text` | `answers` | Landing.ai Extract writes its structured extraction as a JSON answer. |
| `text` | `documents` | Landing.ai Extract writes the extraction as JSON document content. |

## Configuration

Both services have one default profile. Configure the service that is placed
on the canvas: Parse needs only its default model; Extract needs an uploaded
schema. Neither holds a key or a region: both are the node's Landing.ai
connection's (see Authentication). The services look up a nested `default`
configuration when one is present.

### Landing.ai Parse

**Model** controls the value sent to ADE's `parse` call; its default is
`dpt-2-latest`, the only value offered by this node. Keep that default unless
the node's configuration is extended with another supported ADE model.

### Landing.ai Extract

**Extraction Schema (JSON Schema file)** is required by the service metadata.
Upload a JSON-object data URL, not a plain value or array: the node decodes it,
rejects malformed JSON and uploads over 2 MiB, then serializes the object for
ADE. Use it to define the fields the response must contain; a bad upload is
reported during validation as a warning and fails when extraction runs.

**Strict** defaults to off. Leave it off when a partial extraction is useful;
enable it when a document that does not satisfy the schema must fail instead
of yielding a partial result.

## Authentication

Neither service has an API key field or holds a key. Both declare the one
`landing_ai` credential, so the key is the one held by an **Agent
Connections** connection of the Landing.ai type: add one in Settings → Agent
Connections with your Landing.ai ADE key and its **region** (US, production,
`https://api.va.landing.ai`; or EU, eu-west-1,
`https://api.va.eu-west-1.landing.ai`, for EU data residency), then choose it
for the node (for yourself, your team or the workspace). The node's ADE client
reaches Landing.ai through the egress proxy, which writes the connection's key
into each request and sends it to the connection's region; the client carries
only a placeholder key. A Landing.ai connection reaches only ADE's parse and
extract calls.

A pipe saved with the old **API Key** and **Region** fields converts: the key
is dropped (it is not carried into a connection; choose one), and a stored
region is named in a warning ("this pipe used Landing.ai region eu ...: choose
a Landing.ai connection of the eu region in Settings > Agent Connections").

Saving the node checks only its settings (and Extract's uploaded schema) and
never calls Landing.ai. A node with no connection does not start. A call the
egress proxy refuses fails with the proxy's own sentence, after the node's
title ("Landing.ai Parse: " and the proxy's words). A key ADE refuses shows on
the first parse or extract as "Landing.ai Parse: Landing.ai refused the key:
check the connection chosen for this node in Agent Connections" (on a 403,
followed by ADE's own reason in parentheses, sanitized: a plan, a region or a
suspended account), and a Landing.ai it cannot reach as "Landing.ai Parse:
could not reach Landing.ai (unreachable): check the connection chosen for this
node in Agent Connections" (or "timed out", or "TLS refused"). Any other answer
is named by its status: a rate limit as "Landing.ai Parse: Landing.ai is
limiting requests (rate limit): ..." with ADE's words, or "try again later"
when it gave none; another 4xx as "Landing.ai Parse: Landing.ai answered with
an error (HTTP 422): ..." with ADE's words (one line, at most 300 characters,
no URL, host or key), or "the run log holds its message" when it gave none;
and a 5xx with "the run log holds its message". Extract's sentences start with
"Landing.ai Extract". ADE's whole message is in the debug log; the error log
line names only the classification.

## Notes

### Processing and failure behavior

Parse skips the ADE call entirely when neither its `text` nor `table` output
has a listener. With an empty document it returns empty text and no tables; an
ADE request failure is logged and re-raised (a proxy refusal, an ADE answer or
a connection failure as the sentences under Authentication). Extract joins all received text
with blank lines. Empty input produces an empty extraction, while an invalid
schema or ADE failure is logged and re-raised. If the upstream response includes extraction warnings, the node
logs them but returns the response extraction.

### Extract document output

When `documents` is connected, Extract turns an object result into one JSON
document. If the extracted value is a list, it emits one JSON document per
item, numbering their chunk IDs from zero for each input object.

## Upstream docs

- [Landing.ai ADE Python documentation](https://docs.landing.ai/ade/ade-python)

<!-- ROCKETRIDE:GENERATED:PARAMS START -->
<!-- Generated by nodes:docs-generate. Do not edit by hand. -->

## Schema

### Landing.ai Extract (`services.extract.json`)

| Field | Type | Description | Default |
|---|---|---|---|
| `landing_ai_extract.api_key` | `string` | **API Key**<br/>Your Landing.ai ADE API key. Falls back to the ROCKETRIDE_LANDING_AI_KEY environment variable when left blank. |  |
| `landing_ai_extract.region` | `string` | **Region**<br/>Which Landing.ai deployment to call. Use EU for the eu-west-1 data-residency endpoint. | `"production"` |
| `landing_ai_extract.schema_file` | `string` | **Extraction Schema (JSON Schema file)**<br/>Upload a .json file describing the fields to extract. Supports the ADE x-alternativeNames and format keywords. |  |
| `landing_ai_extract.strict` | `boolean` | **Strict**<br/>Fail the extraction when the document does not match the schema, instead of returning partial results. | `false` |

### Landing.ai Parse (`services.parse.json`)

| Field | Type | Description | Default |
|---|---|---|---|
| `landing_ai_parse.api_key` | `string` | **API Key**<br/>Your Landing.ai ADE API key. Falls back to the ROCKETRIDE_LANDING_AI_KEY environment variable when left blank. |  |
| `landing_ai_parse.model` | `string` | **Model**<br/>ADE parse model to use. | `"dpt-2-latest"` |
| `landing_ai_parse.region` | `string` | **Region**<br/>Which Landing.ai deployment to call. Use EU for the eu-west-1 data-residency endpoint. | `"production"` |

## Dependencies

- `landingai-ade`

## Source

[<svg viewBox="0 0 16 16" width="15" height="15" fill="currentColor" aria-hidden="true" style="vertical-align:-0.15em;margin-right:0.35em"><path d="M8 0C3.58 0 0 3.58 0 8c0 3.54 2.29 6.53 5.47 7.59.4.07.55-.17.55-.38 0-.19-.01-.82-.01-1.49-2.01.37-2.53-.49-2.69-.94-.09-.23-.48-.94-.82-1.13-.28-.15-.68-.52-.01-.53.63-.01 1.08.58 1.23.82.72 1.21 1.87.87 2.33.66.07-.52.28-.87.51-1.07-1.78-.2-3.64-.89-3.64-3.95 0-.87.31-1.59.82-2.15-.08-.2-.36-1.02.08-2.12 0 0 .67-.21 2.2.82.64-.18 1.32-.27 2-.27.68 0 1.36.09 2 .27 1.53-1.04 2.2-.82 2.2-.82.44 1.1.16 1.92.08 2.12.51.56.82 1.27.82 2.15 0 3.07-1.87 3.75-3.65 3.95.29.25.54.73.54 1.48 0 1.07-.01 1.93-.01 2.2 0 .21.15.46.55.38A8.013 8.013 0 0016 8c0-4.42-3.58-8-8-8z"/></svg> View source](https://github.com/rocketride-org/rocketride-server/tree/develop/nodes/src/nodes/landing_ai)
<!-- ROCKETRIDE:GENERATED:PARAMS END -->
