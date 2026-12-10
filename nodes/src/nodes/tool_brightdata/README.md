# tool_brightdata

A RocketRide tool node that gives an agent two web tools backed by Bright Data: parsed search-engine results, and page fetches that get past sites which block plain requests. Pick it when an agent has to research pages that `tool_firecrawl`, `tool_apify` or `tool_tavily` cannot reach, or needs parsed Google or Bing results rather than a provider's own index.

## About Bright Data

Bright Data is a web-data platform that sells proxy networks and managed scraping products. Its Web Unlocker API returns a page through its proxy and anti-bot network, and its SERP API returns parsed search-engine results. Both are called through one endpoint with one API key.

## What it does

The node has no data lanes; it exists only as an agent tool server, exposing two operations. `brightdata_search` returns parsed results from Google or Bing, and `brightdata_fetch` returns one page as markdown or HTML. Unlike a plain HTTP fetch, a fetch goes through Bright Data's unblocking network, and unlike the other search tools, the results are those of the search engine itself. If you do not need a domain allow-list, a content cap or canvas configuration, Bright Data's own MCP server through `tool_mcp_client` reaches the same products with no node.

## As a tool

The tool server prefix is `brightdata`, so the functions are registered as `brightdata.brightdata_search` and `brightdata.brightdata_fetch`.

| Function | Description |
|---|---|
| `brightdata_search` | Search Google or Bing and return parsed results. Uses the SERP zone. |
| `brightdata_fetch` | Fetch one page through Web Unlocker and return it as markdown or HTML. Uses the Web Unlocker zone. |

Every function returns `success`, plus its own fields on success and `error` on failure. Bright Data failures are returned in that envelope rather than raised.

`brightdata_search` requires `query` and accepts `engine` (`google`, the default, or `bing`), `country` (two letters), `language` (such as `en` or `pt-br`) and `num` (1-20, default from **Max Results**). It returns `query`, `engine`, `num_results` and `results`, a list of `position`, `title`, `url` and `description`. Results whose link is not an http(s) URL are dropped.

`brightdata_fetch` requires `url` (absolute, http or https) and accepts `format` (`markdown`, the default, or `html`), `country` and `render`. It returns `url`, `status`, `content` and `truncated`. `content` is cut to **Max Content Bytes** at a character boundary, and `truncated` is true when it was cut. `render` asks Bright Data to run JavaScript on the page and is refused unless **Allow JavaScript Rendering** is on.

## Configuration

The key, the two zone names and the four guardrails are the whole configuration. Everything an agent varies per call is a tool argument.

### API Key

The Bright Data API key, stored encrypted and masked in the UI. Leave it empty only if you set `ROCKETRIDE_BRIGHTDATA_API_KEY` on the engine host instead; the config field wins when both are present, and startup fails when neither yields a value.

### Zones

A zone is a Bright Data product instance created once in the control panel, under Web Access, as a Web Unlocker API or a SERP API; its name cannot be changed afterwards. **Web Unlocker Zone** is used by `brightdata_fetch` and **SERP Zone** by `brightdata_search`. A node with only one zone set still starts; the other tool returns an error saying its zone is not configured.

### Allowed Domains

A comma-separated list such as `example.com, docs.example.org`. When it is set, `brightdata_fetch` refuses every URL whose host is not one of the domains or a subdomain of one. Empty allows any host. The list applies to every fetch; `brightdata_search` cannot be pointed at a URL, because the node builds the search URL itself.

### Allow JavaScript Rendering

Off by default. When it is on, an agent may pass `render=true` to `brightdata_fetch`, and Bright Data runs the page's JavaScript before returning it, which costs more per request. When it is off, a fetch that asks for `render` is refused before any request is sent.

### Max Content Bytes

Pages are cut to this many UTF-8 bytes (default 200,000) so one fetch cannot fill an agent's context. The cut is reported through `truncated`.

### Default Country

The two-letter country code used when the agent gives none. Leave it empty to let Bright Data choose.

## Authentication

Create an API key in the Bright Data control panel and paste it into **API Key**, or set `ROCKETRIDE_BRIGHTDATA_API_KEY` on the engine host. The key is sent as an `Authorization: Bearer` header. New accounts get a monthly allowance of free credits; each search or fetch uses one credit.

## Notes

### Experimental

The node is marked `experimental` until both tools have passed a live run. Search has: a live Google query against a SERP zone returned parsed results through `brightdata_search`. Fetch has not, because Web Unlocker needs a verified business or school email and a payment method, which a free personal account does not have. A live test, skipped unless `ROCKETRIDE_BRIGHTDATA_API_KEY`, `ROCKETRIDE_BRIGHTDATA_UNLOCKER_ZONE` and `ROCKETRIDE_BRIGHTDATA_SERP_ZONE` are set, spends two credits on one search and one fetch.

### Parsed results

A search sends the request Bright Data's own playground generates for a SERP zone, and a live run confirmed it works: the search URL carries `brd_json=1`, and the body sets `format` to `json` and `data_format` to `parsed`. The results come from the `organic` list of the parsed response. When the response is not JSON, the tool returns an error that names the SERP zone as the first thing to check.

### Credits and retries

Every request that returns a page costs a credit, so the node never sends one again. It retries once only after a 5xx response or a timeout, which Bright Data does not bill. Requests time out after 60 seconds.

### Account restrictions

Some targets need Bright Data's know-your-customer review, which is for registered businesses only, so a personal account may be refused for some sites. A restricted-account or credit-exhausted response is passed through in Bright Data's own words.

### Not included

Bright Data's Web Scraper API (dataset scrapes) is not exposed by this node.

## Upstream docs

- [Bright Data documentation](https://docs.brightdata.com)

<!-- ROCKETRIDE:GENERATED:PARAMS START -->
<!-- Generated by nodes:docs-generate. Do not edit by hand. -->

## Schema

| Field | Type | Description | Default |
|---|---|---|---|
| `tool_brightdata.allowRender` | `boolean` | **Allow JavaScript Rendering**<br/>Let the agent ask for a page to be rendered with JavaScript before it is returned | `false` |
| `tool_brightdata.allowedDomains` | `string` | **Allowed Domains**<br/>Comma-separated domains brightdata_fetch may fetch, subdomains included, e.g. example.com, docs.example.org. Empty allows any domain. | `""` |
| `tool_brightdata.apikey` | `string` | **API Key**<br/>Bright Data API key (from the Bright Data control panel) | `""` |
| `tool_brightdata.defaultCountry` | `string` | **Default Country**<br/>Two-letter country code requests come from when the agent gives none, e.g. us. Leave empty for Bright Data's default. | `""` |
| `tool_brightdata.maxContentBytes` | `integer` | **Max Content Bytes**<br/>Largest page, in UTF-8 bytes, that brightdata_fetch returns; longer pages are cut and flagged truncated | `200000` |
| `tool_brightdata.maxResults` | `integer` | **Max Results**<br/>Number of search results returned when the agent gives none (1-20) | `10` |
| `tool_brightdata.serpZone` | `string` | **SERP Zone**<br/>Name of a SERP API zone. Required for brightdata_search. | `""` |
| `tool_brightdata.unlockerZone` | `string` | **Web Unlocker Zone**<br/>Name of a Web Unlocker API zone. Required for brightdata_fetch. | `""` |

## Dependencies

- `requests` `>=2.34.2`

## Source

[<svg viewBox="0 0 16 16" width="15" height="15" fill="currentColor" aria-hidden="true" style="vertical-align:-0.15em;margin-right:0.35em"><path d="M8 0C3.58 0 0 3.58 0 8c0 3.54 2.29 6.53 5.47 7.59.4.07.55-.17.55-.38 0-.19-.01-.82-.01-1.49-2.01.37-2.53-.49-2.69-.94-.09-.23-.48-.94-.82-1.13-.28-.15-.68-.52-.01-.53.63-.01 1.08.58 1.23.82.72 1.21 1.87.87 2.33.66.07-.52.28-.87.51-1.07-1.78-.2-3.64-.89-3.64-3.95 0-.87.31-1.59.82-2.15-.08-.2-.36-1.02.08-2.12 0 0 .67-.21 2.2.82.64-.18 1.32-.27 2-.27.68 0 1.36.09 2 .27 1.53-1.04 2.2-.82 2.2-.82.44 1.1.16 1.92.08 2.12.51.56.82 1.27.82 2.15 0 3.07-1.87 3.75-3.65 3.95.29.25.54.73.54 1.48 0 1.07-.01 1.93-.01 2.2 0 .21.15.46.55.38A8.013 8.013 0 0016 8c0-4.42-3.58-8-8-8z"/></svg> View source](https://github.com/rocketride-org/rocketride-server/tree/develop/nodes/src/nodes/tool_brightdata)
<!-- ROCKETRIDE:GENERATED:PARAMS END -->
