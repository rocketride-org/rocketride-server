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

ELASTICSEARCH_CONNECTION_TYPE = 'elasticsearch'
"""The credential type every Elasticsearch node asks the server for.

The ``credentials`` of services.elasticsearch.json declares it with no
``when``: whatever the deployment, the cluster's URL, CA and API key are the
connection's, and the node holds none of them.
"""

OPENSEARCH_CONNECTION_TYPE = 'opensearch'
"""The credential type every OpenSearch node asks the server for.

The ``credentials`` of services.opensearch.json declares it with no ``when``:
the server's URL, its CA and how the node signs in are the connection's, and
the node holds none of them.
"""

OPENSEARCH_MODE_BASIC = 'basic'
"""The OpenSearch connection's credential mode that signs in with its user and password, over HTTPS."""

OPENSEARCH_MODE_NONE = 'none'
"""The OpenSearch connection's credential mode that sends no login, for a server that takes none."""

# -----------------------------------------------------------------------------
# Validation
# -----------------------------------------------------------------------------
VALID_MATCH_OPERATORS = ('and', 'or', 'exact')
"""Allowed values for text search match operator (and/or/exact phrase)."""
