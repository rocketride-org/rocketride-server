# =============================================================================
# MIT License
# Copyright (c) 2026 Aparavi Software AG
# =============================================================================

"""
Shared constants for the index_search node (Elasticsearch and OpenSearch).

Single source of truth for field names, default values, and backend/mode identifiers
so that code stays consistent and easy to change.
"""

# -----------------------------------------------------------------------------
# Field names (Elasticsearch/OpenSearch index mapping and query DSL)
# -----------------------------------------------------------------------------
CONTENT_FIELD = 'content'
"""Document text field name in index mapping and search bodies."""

VECTOR_FIELD = 'vector'
"""Vector field name in OpenSearch k-NN indices (Elasticsearch uses 'embedding')."""

# -----------------------------------------------------------------------------
# Default values
# -----------------------------------------------------------------------------
DEFAULT_INDEX_NAME = 'rocketlib'
"""Default index/collection name when none is configured."""

DEFAULT_HIGHLIGHT_FRAGMENT_SIZE = 250
"""Default character size for search highlight snippets."""

DEFAULT_SCROLL = '1m'
"""Default scroll duration for scan/scroll text search."""

DEFAULT_TEXT_BATCH_SIZE = 500
"""Default batch size for scroll/scan text search."""

# -----------------------------------------------------------------------------
# Backend and mode identifiers (used in config and IGlobal)
# -----------------------------------------------------------------------------
BACKEND_ELASTICSEARCH = 'elasticsearch'
BACKEND_OPENSEARCH = 'opensearch'

MODE_INDEX = 'index'
"""Text-only mode: BM25/index search, no vector store."""

MODE_VSTORE = 'vstore'
"""Vector store mode: embeddings and vector search."""

CONNECTION_PROFILES = ('cloud-hosted', 'cloud-serverless')
"""The Elasticsearch deployment types that reach their cluster on the node's Elasticsearch connection.

The ``credentials.when`` of services.elasticsearch.json lists the same two:
the cluster's URL and API key are the connection's, and the node holds
neither. A self-managed cluster is reached at the node's own host and port.
"""

OPENSEARCH_CONNECTION_TYPE = 'opensearch'
"""The credential type an OpenSearch node on basic authentication asks the server for."""

OPENSEARCH_CONNECTION_AUTH = 'basic'
"""The OpenSearch authentication that signs in with the node's OpenSearch connection.

The ``credentials.when`` of services.opensearch.json names the same one: the
server's URL, user and password are the connection's, and the node holds none.
No authentication (``none``) asks for no connection.
"""

# -----------------------------------------------------------------------------
# Validation
# -----------------------------------------------------------------------------
VALID_MATCH_OPERATORS = ('and', 'or', 'exact')
"""Allowed values for text search match operator (and/or/exact phrase)."""
