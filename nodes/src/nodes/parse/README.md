# parse

A RocketRide filter that extracts structured content from a wide variety of
document types, routing each kind of embedded content to its own output lane.

## What it does

Extracts structured content from a wide variety of document types. The parser
automatically identifies embedded content and routes it to the appropriate
output lane, making text, tables, images, audio, and video accessible for
downstream processing.

## Lanes

| Lane in | Lane out | Description |
| ------- | -------- | ----------- |
| `tags` | `text` | Extracted plain text. |
| `tags` | `table` | Extracted tables. |
| `tags` | `image` | Extracted images. |
| `tags` | `video` | Extracted video streams. |
| `tags` | `audio` | Extracted audio streams. |

## Configuration

This node declares no fields of its own.

## Notes

**Provenance — not for audit-grade extraction.** Output is flattened to
Markdown: page boundaries, bbox/polygon coordinates, and the table-HTML cell
grid are dropped, so cell-level provenance and coordinate-based review cannot be
reconstructed. Do not use this node where every value must trace back to its
exact source cell, such as financial-table or regulatory extraction. For
structure-preserving parsing that retains table HTML plus page and coordinate
data, use the `datalab_parse` node instead.

**Media is extracted only for connected lanes.** Images, audio and video are
pulled out only when something is connected to the `image`, `audio` or `video`
lane. This covers media embedded in documents parsed by Tika and standalone
image, audio and video files, which still yield their metadata. A pipeline that
uses only `text` or `table` skips them, which keeps PDFs that draw their pages
as thousands of small images as fast to parse as any other. Parsers loaded by
reflection, such as the optional Aspose PDF parser, still extract the images;
only sending them to the lane is skipped. Connect the `image` lane, for example
to an OCR node, to receive them.

### What it says about a stream it sends

A media stream carries a description on its `BEGIN`: one JSON object, chosen by the
node that sends the stream. Nothing in the engine requires any key, so a consumer
reads each one with a default. This is what this node sends.

On `image`, `audio` or `video`, for each media stream it extracts from a document:

- `source_mime` — the emitted stream's own mime type; the embedded stream, as Tika detected it
- `container_mime` — the mime type of the document it was extracted from
- `resource_name` — the name the stream had inside its container; the container's relationship id instead when it names no file, so this may be an id rather than a filename, and absent when it is neither
- `origin` — how the stream came about; `extracted` for media taken out of a document, and `ingested` when the dropped file IS the media (a standalone image, audio or video), which also sends no `container_mime` because there is no container. Absent altogether on the path where a parser calls in with no media detail (the Aspose PDF parser): that `BEGIN` carries the stream's mime and its number and nothing else
- `stream_index` — which stream of this object, on this lane, counting from 0; counted per lane across the whole document, embedded documents included
- `width` — pixel width; as Tika reports it, absent when it does not
- `height` — pixel height; as Tika reports it
- `duration` — playing time in seconds; as Tika reports it
- `fps` — frames per second; only on a host with the external ffmpeg parser, so usually absent
- `sample_rate` — samples per second; as Tika reports it
- `channels` — the channel layout as Tika names it, e.g. `Stereo`; a string, not a count
- `format` — container or codec short name; as Tika reports it

<!-- ROCKETRIDE:GENERATED:PARAMS START -->
<!-- ROCKETRIDE:GENERATED:PARAMS END -->
