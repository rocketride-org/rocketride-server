# Desearch Search

Search the web from a RocketRide pipeline using the Desearch REST API. The node accepts one non-empty question and requests one page from `GET https://api.desearch.ai/web`.

## Configure the node

1. Add **Desearch Search** to your pipeline and connect a node that emits the `questions` lane.
2. Set **API Key** using RocketRide's API key field. On a self-hosted engine, you can leave the field blank and set `ROCKETRIDE_DESEARCH_KEY` in the engine's environment.
3. Leave **Result Offset** at 0 to get the first page. Set it to an integer from 0 to 100 to skip that many results. Desearch returns up to 20 results per request.

## Pipeline output

| Input lane | Output lane | Output |
| --- | --- | --- |
| `questions` | `answers` | A RocketRide answer containing the search results |
| `questions` | `text` | The same results serialized as JSON text |

```json
{
  "results": [
    {
      "title": "Example",
      "url": "https://example.com/",
      "snippet": "A short excerpt from the page."
    }
  ]
}
```

The node preserves result order, skips entries with invalid or non-public URLs, and returns `{"results":[]}` when there are no usable matches. A result without an excerpt has an empty `snippet`. Authentication, rate limit, timeout, and invalid response errors fail the node with a message that omits the key and provider response body.

For endpoint details, see the [Desearch API specification](https://api.desearch.ai/openapi.json).
