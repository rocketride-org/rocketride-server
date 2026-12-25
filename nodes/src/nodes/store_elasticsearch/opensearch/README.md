---
title: OpenSearch
date: 2026-04-08
sidebar_position: 1
---

<head>
  <title>OpenSearch - RocketRide Documentation</title>
</head>

## What it does

OpenSearch node with two modes: **Index** (BM25 full-text search) and **Vector Store** (kNN semantic search). Switch between modes with the Store Mode toggle, no pipeline rewiring needed.

**Lanes:**

| Lane in     | Lane out    | Description                                            |
| ----------- | ----------- | ------------------------------------------------------ |
| `text`      | -           | Ingest raw text (index mode only)                      |
| `documents` | -           | Ingest pre-embedded documents (vector store mode only) |
| `questions` | `text`      | Search and return matching text                        |
| `questions` | `documents` | Search and return matching documents                   |
| `questions` | `answers`   | Search and return matching documents as answers        |

Documents must be run through an embedding node before reaching this node (vector store mode only).

## Configuration

| Field               | Required    | Description                                                       |
| ------------------- | ----------- | ----------------------------------------------------------------- |
| Collection          | yes         | Index name (lowercase, max 255 chars)                             |
| Store Mode          | yes         | `Index` (BM25 text search) or `Vector Store` (kNN)                |
| Embedding Dimension | vector only | Must match the dimension of your embedding model                  |
| Retrieval Score     | vector only | Minimum similarity score to include a result (0–1, default `0.5`) |

The server is the node's **OpenSearch** connection's (Settings > Agent Connections): its URL, an optional CA
certificate, and its **Authentication**, `basic` (the default: a username and password, sent only over HTTPS) or `none`
(no login, for a server that takes none). The node holds no host and no login.

## Index mode: search options

| Field                      | Default | Description                                                |
| -------------------------- | ------- | ---------------------------------------------------------- |
| Match Operator             | `or`    | `or`: any term, `and`: all terms, `exact`: phrase match |
| Slop                       | `0`     | Words allowed between terms in exact phrase match          |
| Return contextual snippets | off     | Highlight matching passages in results                     |
| Snippet size               | `250`   | Max characters per highlight snippet                       |

## Upstream docs

- [OpenSearch documentation](https://opensearch.org/docs/latest/)
