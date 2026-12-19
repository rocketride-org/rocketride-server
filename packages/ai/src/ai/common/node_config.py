# =============================================================================
# MIT License
# Copyright (c) 2026 Aparavi Software AG
#
# Permission is hereby granted, free of charge, to any person obtaining a copy
# of this software and associated documentation files (the "Software"), to deal
# in the Software without restriction, including without limitation the rights
# to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
# copies of the Software, and to permit persons to whom the Software is
# furnished to do so, subject to the following conditions:
#
# The above copyright notice and this permission notice shall be included in
# all copies or substantial portions of the Software.
#
# THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
# IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
# FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
# AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
# LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
# OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
# SOFTWARE.
# =============================================================================

"""
Server-side resolution of a node's stored config.

The server reads a component's effective config in a few places before a node
starts (validation in the editor, the hosted-engine gate, the DB target check).
Each of them must see exactly what ``IGlobalBase.config`` serves the node at
start, so they all go through ``rocketlib.resolveConfig`` on the engine-resolved
schema, from here.
"""

import sys
from typing import Any, Dict, Optional

from rocketlib import ConfigError, ConfigView, IJson, getServiceSchema, resolveConfig
from rocketlib.config import _CachedSchema

_DEFAULT_GET_SERVICE_SCHEMA = getServiceSchema
_BUILTIN_SCHEMA_CACHE: Dict[str, _CachedSchema] = {}


def node_schema(provider: str) -> Optional[Dict[str, Any]]:
    """Return the engine-resolved schema of ``provider`` as native dicts, or None when unknown.

    Built-in engine schemas (from ``getServiceSchema``) are immutable for the life of the process and are
    cached case-insensitively as ``_CachedSchema`` dicts so repeated resolves across large pipelines skip
    C++ IJson conversion and schema re-indexing. Per-request ``node_store`` schemas and monkeypatched test
    providers are not cached globally.

    The returned dict may be shared across calls and requests; callers must treat it as read-only and must
    not mutate it (top-level or nested).

    Args:
        provider: Component provider, e.g. 'rocketride.tool_mcp_client'.

    Returns:
        The schema ``resolveConfig`` consumes (``properties`` with a ``path`` on
        every leaf, ``params``, ``capabilities``), or None when neither the
        engine nor the node store knows a service of that name.
    """
    use_cache = isinstance(provider, str) and bool(provider) and getServiceSchema is _DEFAULT_GET_SERVICE_SCHEMA
    cache_key = provider.lower() if use_cache else ''
    if use_cache:
        cached = _BUILTIN_SCHEMA_CACHE.get(cache_key)
        if cached is not None:
            return cached
    schema = getServiceSchema(provider)
    if schema is not None:
        converted = _CachedSchema(IJson.toDict(schema))
        if use_cache:
            _BUILTIN_SCHEMA_CACHE[cache_key] = converted
        return converted
    # A node the rail serves is not in the engine's registry: its schema
    # is the one the engine resolved from its definition when the request
    # being served resolved the node (node_store.use). The store is
    # loaded only in the server's process, so it is read where it is
    # loaded and never imported from here.
    store = sys.modules.get('ai.modules.task.node_store')
    schema = store.schema(provider) if store is not None and provider else None
    if schema is None:
        return None
    return schema if isinstance(schema, _CachedSchema) else _CachedSchema(IJson.toDict(schema))


def resolve_node_config(provider: str, config: Dict[str, Any]) -> ConfigView:
    """Resolve a component's stored config exactly as the node does at start.

    Args:
        provider: Component provider, e.g. 'rocketride.tool_mcp_client'.
        config: The component's config block as the pipeline stores it.

    Returns:
        ConfigView: Defaults + stored values, validated and flattened to the
        active branch - what ``IGlobalBase.config`` serves the node.

    Raises:
        ConfigError: The service is unknown, or the config does not fit its schema.
    """
    schema = node_schema(provider)
    if schema is None:
        raise ConfigError(f'The service {provider} was not found')
    return resolveConfig(schema, IJson.toDict(config), provider=provider)
