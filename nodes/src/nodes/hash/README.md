# hash

A RocketRide filter that fingerprints each document's content as it passes
through the pipeline, for deduplication and identity checks before indexing.

## What it does

Generates a deterministic fingerprint (hash) of each document's content as it
passes through the pipeline. The hash is computed from the raw or normalized
text, so identical content always produces the same fingerprint regardless of
metadata. Use it for deduplication, content tracking, and identity verification
before indexing.

## Lanes

| Lane in | Lane out | Description |
| ------- | -------- | ----------- |
| `tags` | `tags` | Passes each document through, stamped with its fingerprint. |

## Configuration

This node declares no fields of its own.

## Notes

### How the fingerprint is made

The node is a C++ filter (`hash://`, shown as Fingerprinter in the node picker). It
starts a new SHA-512 context when an object opens, feeds the object's content
through it as the content streams past, and writes the finished digest into the
object's tags as a hash tag. Identical content gives an identical digest, so two
copies of a document with different names or metadata can be recognized as the
same document.

The node has no settings. Place it between a source and the nodes that should see
the fingerprint, on the `tags` lane:

```json
{
  "id": "hash_1",
  "provider": "hash",
  "config": {},
  "input": [{ "lane": "tags", "from": "source_1" }]
}
```

The node works only on objects marked for content signing. Uploads through Webhook, Chat and Drag & Drop are always marked. For a file-system source, keep **Content Signature** (`include.signing`) on for each included path. It is on by default. With it off, the node passes nothing downstream for that object.

### What it does not do

The node stamps each signed object with its fingerprint and passes the object on. It does
not drop duplicates itself: a node downstream that reads the hash tag, or your own
code, decides what to do when two objects share a digest.

### Next steps

- [Nodes overview](/concepts/nodes) explains lanes and how nodes connect.
- [Pipelines](/concepts/pipelines) covers how a `.pipe` file wires nodes together.

<!-- ROCKETRIDE:GENERATED:PARAMS START -->
<!-- ROCKETRIDE:GENERATED:PARAMS END -->
