---
title: Landing.ai Extract
description: "Landing.ai Extract pulls structured fields out of parsed Markdown using Landing.ai ADE and a JSON Schema you upload, and runs downstream of Parse."
---

# Landing.ai Extract

Extracts structured fields from parsed Markdown with Landing.ai ADE
(`client.extract`), using a JSON Schema you upload.

- **Protocol:** `landing_ai_extract://`
- **Lanes:** `text` (parsed Markdown) → `answers`, `documents`
- **Config:** Extraction Schema (`.json` upload), Strict; the key and the region are the node's Landing.ai connection's (Settings > Agent Connections)

ADE Extract consumes the **Markdown produced by Parse**, not the raw document,
so this node runs **downstream of Landing.ai Parse**:
`Parse (tags → text) → Extract (text → answers)`.

The uploaded schema is a JSON Schema document; it supports ADE's `format` and
`x-alternativeNames` keywords. The Markdown received on the `text` lane is
accumulated and passed directly to the SDK — ADE Extract accepts the Markdown
content directly. The response's `extraction` (key-value data) is written to
`answers` and `documents`.

## Configuration

| Field | Values | Notes |
| ----- | ------ | ----- |
| API Key | Your Landing.ai ADE key | When left blank, the node reads the `ROCKETRIDE_LANDING_AI_KEY` environment variable. |
| Extraction Schema | A `.json` file | Required. Describes the fields to extract. The default profile ships a one-field schema with a `summary` string. |
| Strict | Yes or No (default No) | Yes fails the extraction when the document does not match the schema, instead of returning partial results. |
| Region | `production` (US) or `eu` (eu-west-1) | Pick `eu` for the eu-west-1 data-residency endpoint. |

## Example

A schema that asks for an invoice number and a total:

```json
{
  "type": "object",
  "properties": {
    "invoice_number": { "type": "string" },
    "total": { "type": "number" }
  }
}
```

Wire the node after Parse on the `text` lane:

```json
{
  "id": "extract_1",
  "provider": "landing_ai_extract",
  "config": { "schema_file": "{\"type\":\"object\",\"properties\":{\"invoice_number\":{\"type\":\"string\"},\"total\":{\"type\":\"number\"}}}" },
  "input": [{ "lane": "text", "from": "parse_1" }]
}
```

## Next steps

- Start with [Landing.ai Parse](/nodes/landing_ai/parse), which produces the Markdown this node reads.
- See the [landing_ai overview](/nodes/landing_ai) for both services side by side.
