---
title: Drag & Drop
description: "Drag and Drop source node: users drop files in the Playground, each upload goes through the pipeline, and the results come back in the Playground."
date: 2026-04-09
sidebar_position: 1
---

<head>
  <title>Drag & Drop - RocketRide Documentation</title>
</head>

## What it does

Source node for file uploads. Users drop files in the Playground; each upload is sent through the pipeline for processing, and the results are shown in the Playground.

The node shows an **Open in Playground** button that opens the Playground on this source. If the pipeline is stopped, pressing it starts the run.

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
  "provider": "rocketride.dropper",
  "config": { "hideForm": true, "mode": "Source", "type": "rocketride.dropper" }
}
```

The `mode` field marks the component as the pipeline's source, which lets the
engine find the entry point when the pipeline has no top-level `source` field.

Start the pipeline, then click **Open in Playground** and drop a file there.

## Related

- [Webhook](/nodes/webhook/webhook) accepts the same kind of upload from another program over HTTP.
- [Document extraction example](/examples/document-extraction) shows a pipeline that processes documents.

## Configuration

None.
