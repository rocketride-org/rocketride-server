---
title: Drag & Drop
description: "Drag and Drop source node: serves a browser page where users drop files, sends each upload through the pipeline, and shows the results in tabs."
date: 2026-04-09
sidebar_position: 1
---

<head>
  <title>Drag & Drop - RocketRide Documentation</title>
</head>

## What it does

Source node that serves a web-based drag-and-drop file upload interface. Users open the URL in a browser and drop files onto the page; each upload is sent through the pipeline for processing. Results are displayed in the browser across JSON, text, table, and image tabs.

After the pipeline starts, the Project Log displays the dropper URL and public authorization key.

**Lanes:**

| Lane in | Lane out | Description                |
| ------- | -------- | -------------------------- |
| -       | `tags`   | Each uploaded file as data (the canvas labels this lane Data) |

## Example

The source needs no settings. Connect the nodes that should handle each uploaded
file to its `tags` lane, for example a parsing or OCR node.

```json
{
  "id": "source_1",
  "provider": "dropper",
  "config": { "hideForm": true, "mode": "Source", "parameters": {}, "type": "dropper" }
}
```

The `mode` field marks the component as the pipeline's source, which lets the
engine find the entry point when the pipeline has no top-level `source` field.

Start the pipeline, then open the dropper URL that the Project Log shows and drop
a file on the page. Treat that URL and its authorization key as credentials.

## Related

- [Webhook](/nodes/webhook/webhook) accepts the same kind of upload from another program over HTTP.
- [Document extraction example](/examples/document-extraction) shows a pipeline that processes documents.

## Configuration

None. The dropper URL and authorization key are generated automatically when the pipeline starts.
