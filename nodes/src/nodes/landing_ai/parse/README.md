---
title: Landing.ai Parse
description: "Landing.ai Parse converts PDFs, images and spreadsheets into Markdown text and tables with Landing.ai Agentic Document Extraction (ADE), the DPT-2 model."
---

# Landing.ai Parse

Parses documents with Landing.ai ADE (`client.parse`), emitting Markdown text
and tables.

- **Protocol:** `rocketride.landing_ai_parse://`
- **Lanes:** `tags` → `text` (Markdown), `table`
- **Inputs:** PDF, images, spreadsheets (XLSX/CSV)
- **Config:** Model (`dpt-2-latest`); the key and the region are the node's Landing.ai connection's (Settings > Agent Connections)

The document arrives on the `tags` lane as a byte stream (handled by the
tag-stream state machine in `IInstance.py`) and is passed to the ADE SDK as a
`(filename, bytes)` tuple. The response's `markdown` goes to the `text` lane;
chunks of type `table` go to the `table` lane.

## Configuration

| Field | Values | Notes |
| ----- | ------ | ----- |
| Model | `dpt-2-latest` (DPT-2 latest) | The only model offered today. |

## Example

Send documents in from a source, parse them, then hand the Markdown to a
downstream node. This sketch assumes the source emits the `tags` lane; use the
source node that matches how your files arrive.

```json
{
  "id": "parse_1",
  "provider": "rocketride.landing_ai_parse",
  "config": { "connection": "Landing.ai" },
  "input": [{ "lane": "tags", "from": "source_1" }]
}
```

An error while parsing is reported through the object's completion code.

## Next steps

- Pair it with [Landing.ai Extract](/nodes/landing_ai/extract) downstream for
  schema-based field extraction.
- See the [landing_ai overview](/nodes/landing_ai) for both services side by side.
