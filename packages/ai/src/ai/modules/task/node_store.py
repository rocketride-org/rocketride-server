# MIT License
#
# Copyright (c) 2026 Aparavi Software AG
#
# Permission is hereby granted, free of charge, to any person obtaining a copy
# of this software and associated documentation files (the "Software"), to deal
# in the Software without restriction, including without limitation the rights
# to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
# copies of the Software, and to permit persons to whom the Software is
# furnished to do so, subject to the following conditions:
#
# The above copyright notice and this permission notice shall be included in all
# copies or substantial portions of the Software.
#
# THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
# IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
# FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
# AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
# LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
# OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
# SOFTWARE.

"""
The nodes one request resolved from the rail, and one node version's definition as the engine expands it.

The server knows no node when it starts. A request that needs nodes resolves
the ones its pipeline names, for the pipeline's owner, as the rail serves them
(:func:`resolve`): a seeded node (``rocketride.<type>``, named by its type) and
a published one (``<developerId>.<name>``) alike. The request then serves them
to its own lookups (:func:`use`): a validation, a start, one node's settings
form. Their definitions travel with each engine call of that request as the
engine's custom services (:func:`custom`).

A node version's definition is read once: a seeded node's from its version's
``dist/`` files in the store, an uploaded node's from its row. The engine
expands it, and the result is kept by the version's content digest
(:func:`expanded`): a version never changes, so nothing is ever dropped but by
the bound. A node the engine has itself (a server started
``--nodes=<folder>``) is the engine's own, and is left to it.

The credential types are settled, process-wide, from the declarations the
platform's public node versions record (:func:`refresh_declarations`,
:func:`declarations`), read from the rows alone.

The server installs no node: a run downloads the ones its pipeline names once
it has started (``node_fetch``, ``ai/node.py``).
"""

import asyncio
import base64
import contextlib
import contextvars
import copy
from collections import OrderedDict
from typing import Any, Dict, Iterable, Iterator, List, Optional, Set, Tuple

from rocketlib import warning

from ai.account import account
from ai.common.node_summary import engine_entry

#: How many expanded node versions are kept in this process, the least recently used dropped first
EXPANDED_CACHE_SIZE = 512

# What `rocketlib.resolveConfig` consumes of a service the engine lists
_SCHEMA_KEYS = ('properties', 'params', 'capabilities')

# (content digest, node id) -> {definition, entry, schema}: one node version as the engine expanded it. The
# digest is the node folder's, which several ids of one folder share (a folder may define several nodes),
# so the id is part of the key
_expanded: 'OrderedDict[Tuple[str, str], Dict[str, Any]]' = OrderedDict()

# The nodes the request being served resolved: provider -> node (``use``)
_resolved: contextvars.ContextVar[Dict[str, Dict[str, Any]]] = contextvars.ContextVar('resolved_nodes', default={})

# The credential declarations of the platform's public node versions, or None until they have been read
_declarations: Optional[List[Dict[str, Any]]] = None

# Whether the last read of the declarations failed
_declarations_unreadable = False

# How many reads of the declarations have begun, and which of them the declarations kept came from
_refreshes_begun = 0
_refresh_kept = 0

#: What a caller is told when the declarations could not be read: its code and a fixed sentence, no server detail
DECLARATIONS_UNREADABLE = (
    "NODE_REGISTRY_UNAVAILABLE: the server could not read its nodes' credential types from the rail; see the "
    "server's log"
)


# ==== One node version ===========================================================


def _inline_icon(definition: Dict[str, Any], svg: Optional[str]) -> Dict[str, Any]:
    """A definition passed as JSON has no folder, so its icon travels as a data: URL (or not at all)."""
    definition = copy.deepcopy(definition)
    icon = definition.get('icon')
    if isinstance(icon, str) and icon.startswith('data:'):
        return definition
    if svg is None:
        definition.pop('icon', None)
    else:
        definition['icon'] = 'data:image/svg+xml;base64,' + base64.b64encode(svg.encode('utf-8')).decode('ascii')
    return definition


def _icon_of(node: Dict[str, Any], definition: Dict[str, Any]) -> Optional[str]:
    """A node version's icon as SVG text: its summary's, else the uploaded row's icon file; None for none."""
    summary = node.get('summary') if isinstance(node.get('summary'), dict) else {}
    svg = summary.get('iconSvg')
    if isinstance(svg, str) and svg:
        return svg
    icons = node.get('icons') if isinstance(node.get('icons'), dict) else {}
    icon = definition.get('icon')
    svg = icons.get(icon) if isinstance(icon, str) else None
    return svg if isinstance(svg, str) else None


async def definition_of(node: Dict[str, Any]) -> Dict[str, Any]:
    """
    The authored definition of a resolved node version.

    An uploaded node's row holds its definitions (``services``): the one of its own protocol is the node's.
    A seeded node's row names its definition file (``definition``), which the version's ``dist/`` tree in the
    store holds (``seed_nodes._write_version_files``); a definition may carry comments, as every
    services.json does.

    Args:
        node: The version's ``metadata.node`` with its ``artifactPath`` (``resolve_nodes``,
            ``resolve_platform_nodes``, ``list_nodes``).

    Returns:
        The definition as authored.

    Raises:
        ValueError: The row names no definition, or the file is not a JSON object.
        Exception: The store cannot read the file.
    """
    import json5

    from ai.account.deployment_backend import artifact_content_dir
    from ai.account.node_deploy import own_definition
    from ai.account.store import Store

    if isinstance(node.get('services'), dict):
        definition = own_definition(node)
        if definition is None:
            raise ValueError(f'{node.get("nodeId")}: its row holds no definition of its own protocol')
        return definition
    name = node.get('definition')
    if isinstance(name, dict):
        # A node already merged with its expansion carries the definition itself
        return name
    if not isinstance(name, str) or not name:
        raise ValueError(f'{node.get("nodeId")}: its row names no definition file')
    path = f'{artifact_content_dir(str(node.get("artifactPath") or ""))}/dist/{name}'
    data = await Store.instance()._store.read_bytes(path)
    definition = json5.loads(data.decode('utf-8-sig'))
    if not isinstance(definition, dict):
        raise ValueError(f'{node.get("nodeId")}/{name} is not a JSON object')
    return definition


def _expansion_key(node: Dict[str, Any]) -> Tuple[str, str]:
    """The key a node version's expansion is kept under: its content digest and its id."""
    return str(node.get('sha256') or ''), str(node.get('nodeId') or '').lower()


async def expanded(node: Dict[str, Any]) -> Dict[str, Any]:
    """
    A node version as the engine expands it: kept by its content digest, so it is read and expanded once.

    Args:
        node: A resolved node version (``definition_of`` reads it).

    Returns:
        ``{definition, entry, schema}``: the authored definition with its icon inline (a data: URL), the
        entry the engine resolved from it, and the schema a config is resolved against (``properties``,
        ``params``, ``capabilities``). Shared: read, never changed.

    Raises:
        Exception: The definition cannot be read, or the engine refuses it (the engine's sentence). The
            caller decides: a run is refused, a single node is answered as not found.
    """
    key = _expansion_key(node)
    if not key[0]:
        return await _expand(node)
    found = _expanded.get(key)
    if found is not None:
        _expanded.move_to_end(key)
        return found
    # Requests that need one version at the same moment share one read and one expansion of it. The
    # expansion is a task of its own that keeps its own result (``_keep``), and every request waits on it
    # shielded: one cancelled while it waits takes neither the expansion nor another request's answer with it
    pending = _expanding.get(key)
    if pending is None:
        pending = asyncio.ensure_future(_expand(node))
        _expanding[key] = pending
        pending.add_done_callback(lambda done: _keep(key, done))
    return await asyncio.shield(pending)


# The expansions under way, by the key they are kept under: a second request for one waits for the first
_expanding: Dict[Tuple[str, str], 'asyncio.Future[Dict[str, Any]]'] = {}


def _keep(key: Tuple[str, str], done: 'asyncio.Future[Dict[str, Any]]') -> None:
    """
    Keep an expansion that ended, and let the next request for a failed one read again.

    Runs when the expansion's task ends, before any request waiting on it goes on.

    Args:
        key: The key the expansion is kept under (``_expansion_key``).
        done: The expansion's task, ended.
    """
    _expanding.pop(key, None)
    if done.cancelled() or done.exception() is not None:
        return
    _expanded[key] = done.result()
    while len(_expanded) > EXPANDED_CACHE_SIZE:
        _expanded.popitem(last=False)


async def _expand(node: Dict[str, Any]) -> Dict[str, Any]:
    """Read a node version's definition and have the engine expand it (:func:`expanded` keeps the result)."""
    authored = await definition_of(node)
    definition = _inline_icon(authored, _icon_of(node, authored))
    entry = await asyncio.to_thread(engine_entry, definition)
    result = {
        'definition': definition,
        'entry': entry,
        'schema': {name: entry[name] for name in _SCHEMA_KEYS if name in entry},
    }
    _report_declaration(definition, result['schema'])
    return result


def _report_declaration(definition: Dict[str, Any], schema: Dict[str, Any]) -> None:
    """Log a credentials block the engine took but that breaks a rule needing the node's schema, once per version."""
    if 'credentials' not in definition:
        return
    # Imported here: the credentials module imports the egress types, which this module's importers need not load
    from .task_credentials import declaration_problems

    provider = str(definition.get('protocol') or '').split(':')[0].lower()
    try:
        problems = declaration_problems({provider: definition}, {provider: schema}.get)
    except Exception:  # noqa: BLE001 - a log line only; a run checks the block again
        return
    for problem in problems:
        warning(f'NODE_CREDENTIALS_INVALID: {problem}')


# ==== A request's nodes ==========================================================


def _key(provider: Any) -> str:
    """The provider a lookup is keyed by: the one form a pipeline names a node in, in lower case."""
    from ai.account.node_deploy import pipeline_node_name

    return str(pipeline_node_name(str(provider or ''))).lower()


def _providers_of(components: Iterable[Any]) -> Set[str]:
    """Every provider a pipeline names, in its one form and in lower case. A run loads nothing else."""
    return {_key(component.get('provider')) for component in components if isinstance(component, dict)} - {''}


def use(nodes: Dict[str, Dict[str, Any]]) -> None:
    """Serve ``nodes`` (``resolve``) to the lookups of the request being served, and to no other request."""
    _resolved.set(dict(nodes or {}))


@contextlib.contextmanager
def using(nodes: Dict[str, Dict[str, Any]]) -> Iterator[None]:
    """Serve ``nodes`` to the lookups made inside the block, then serve again what was served before it."""
    token = _resolved.set(dict(nodes or {}))
    try:
        yield
    finally:
        _resolved.reset(token)


def published_definitions(nodes: Dict[str, Dict[str, Any]]) -> Dict[str, Dict[str, Any]]:
    """Each resolved node's definition, provider -> definition, its icon inline; a node left to the engine has none."""
    return {
        _key(provider): node['definition']
        for provider, node in (nodes or {}).items()
        if isinstance(node, dict) and isinstance(node.get('definition'), dict) and 'entry' in node
    }


def custom() -> List[Dict[str, Any]]:
    """The definitions of the nodes the request being served resolved, for an engine call's ``custom`` argument."""
    return list(published_definitions(_resolved.get()).values())


def _served_node(provider: str) -> Optional[Dict[str, Any]]:
    """The resolved node of ``provider`` the request being served holds, or None."""
    node = _resolved.get().get(_key(provider))
    return node if isinstance(node, dict) and 'entry' in node else None


def served(provider: str) -> Optional[Dict[str, Any]]:
    """The definition of a node the request being served resolved from the rail, for a lookup the engine cannot answer."""
    node = _served_node(provider)
    return node['definition'] if node is not None else None


def schema(provider: str) -> Optional[Dict[str, Any]]:
    """
    The resolved schema of a node the request being served resolved from the rail.

    What the engine's ``getServiceSchema`` answers for a node it has itself (``properties``, ``params``,
    ``capabilities``). ``ai.common.node_config.node_schema`` falls back to it.
    """
    node = _served_node(provider)
    return node['schema'] if node is not None else None


async def resolve_kinds(
    account_info: Any, pipeline: Dict[str, Any], *, strict: bool = True, engine_rows: bool = True
) -> Tuple[Dict[str, Dict[str, Any]], Dict[str, Dict[str, Any]]]:
    """
    The nodes ``pipeline`` names, as the rail serves them to ``account_info``: the published ones and the seeded ones.

    Each node the engine does not have itself is merged with its expansion (:func:`expanded`); one the engine
    has (``getServiceDefinition`` answers it: a server started ``--nodes=<folder>``) keeps its row alone, for
    the run to be handed, and is the engine's to list, validate and expand.

    Args:
        account_info: The pipeline's owner, or None for a run with no caller.
        pipeline: The whole pipeline (``components``) or one component (``component``).
        strict: True for a run and a validation: a published node no rung serves the owner raises, unless
            the engine has it itself (it runs from the node sources, with no row), and so does a
            definition the engine refuses. False for a lookup that describes what it can: such a node is
            left out (a refusal is logged).
        engine_rows: Also read the rail's rows of the nodes the engine has (a run is handed them: the
            library of a compiled node comes from its package). False reads none of them.

    Returns:
        ``(published, seeded)``: provider -> the version's row (``resolve_nodes``,
        ``resolve_platform_nodes``), with ``definition``, ``entry`` and ``schema`` for each node the engine
        does not have. A seeded node no rung serves is left out (the engine says so if it has none).

    Raises:
        PermissionError: ``strict``, and a published node no rung serves the owner (or no owner) that the
            engine does not have itself.
        Exception: ``strict``, and a definition cannot be read or the engine refuses it.
    """
    # Imported here: tests replace the engine's lookup on the module
    from rocketlib import getServiceDefinition

    from ai.account.node_deploy import resolve_nodes, resolve_platform_nodes

    components = pipeline.get('components') if 'components' in pipeline else [pipeline.get('component')]
    providers = _providers_of(components if isinstance(components, list) else [])
    if not engine_rows:
        providers = {provider for provider in providers if getServiceDefinition(provider) is None}
    named = sorted(provider for provider in providers if '.' in provider)
    published: Dict[str, Dict[str, Any]] = {}
    for provider in named:
        try:
            published.update(await resolve_nodes(account_info, [provider]))
        except PermissionError:
            # A node the engine has itself (--nodes=<folder>) is the one that runs, published or not: like a
            # seeded node of the node sources, it has no row to hand the run. Any other refuses a run
            if strict and getServiceDefinition(provider) is None:
                raise
    seeded = await resolve_platform_nodes(account_info, providers)
    for nodes in (published, seeded):
        for provider, node in list(nodes.items()):
            if getServiceDefinition(provider) is not None:
                continue
            try:
                nodes[provider] = {**node, **(await expanded(node))}
            except Exception as e:
                if strict:
                    raise
                warning(f'NODE_REFUSED: {provider} v{node.get("version")} is not served: {e}')
                del nodes[provider]
    return published, seeded


async def resolve(account_info: Any, pipeline: Dict[str, Any], *, strict: bool = True) -> Dict[str, Dict[str, Any]]:
    """
    The nodes ``pipeline`` names that the request serves to its lookups, as the rail serves them to ``account_info``.

    Args:
        account_info: The pipeline's owner, or None for a run with no caller.
        pipeline: The whole pipeline (``components``) or one component (``component``).
        strict: As :func:`resolve_kinds` takes it.

    Returns:
        provider -> the node: its row's keys with ``definition``, ``entry`` and ``schema``. A node the engine
        has itself is not among them: the engine answers for it.

    Raises:
        PermissionError: ``strict``, and a published node no rung serves the owner.
        Exception: ``strict``, and a definition cannot be read or the engine refuses it.
    """
    published, seeded = await resolve_kinds(account_info, pipeline, strict=strict, engine_rows=False)
    return {provider: node for provider, node in {**seeded, **published}.items() if 'entry' in node}


# ==== The credential declarations ================================================


async def refresh_declarations() -> None:
    """
    Read the credential declarations of the platform's public node versions, and drop the credential types built before.

    One read of the publish rows (each carries its version's node record). A binding that does not serve,
    a row of another org, a version that records no declaration, and a node the engine has itself (its
    sources declare its type) are left out; one declaration per node id. A read that fails is logged and
    reported (:func:`unavailable`) until the next read succeeds. It replaces nothing: a server that has
    read the declarations keeps the ones it read, and one that never has (its start) knows none.

    Reads overlap: every public binding that moves starts one. The one begun last read the rail after
    every change before it, so a read that ends after a later one has been kept changes nothing.
    """
    global _declarations, _declarations_unreadable, _refreshes_begun, _refresh_kept
    from rocketlib import getServiceDefinition

    from ai.account.audience import PUBLIC_AUDIENCE, audience_fields
    from ai.account.deployment_backend import DEFAULT_REVIEW_STATE
    from ai.account.pipe_deploy import pipe_serving_block_of
    from ai.egress.credential_types import forget_credential_types

    _refreshes_begun += 1
    begun = _refreshes_begun
    try:
        platform_org = account.platform_org_id()
        rows = await account.publish_list(platform_org, 'node', [audience_fields(PUBLIC_AUDIENCE)])
        found: Dict[str, Dict[str, Any]] = {}
        for row in rows or []:
            node = row.get('node') if isinstance(row.get('node'), dict) else {}
            declaration = node.get('declaration')
            node_id = str(row.get('projectId') or '').lower()
            if not isinstance(declaration, dict) or not node_id or node_id in found:
                continue
            if str(row.get('orgId') or platform_org) != platform_org:
                continue
            artifact_state = str(row.get('artifactState') or DEFAULT_REVIEW_STATE)
            if pipe_serving_block_of(str(row.get('state') or ''), artifact_state, public=True):
                continue
            provider = str(declaration.get('protocol') or '').split(':')[0]
            if provider and getServiceDefinition(provider) is not None:
                continue
            found[node_id] = declaration
        read: Optional[List[Dict[str, Any]]] = [found[node_id] for node_id in sorted(found)]
    except Exception as e:  # noqa: BLE001 - the types are unknown until the next read; the reason is logged
        warning(f'NODE_REGISTRY_UNAVAILABLE: the credential declarations could not be read from the rail ({e})')
        read = None
    # An older read that ends last would put back what a later one already replaced (a disabled node's type)
    if begun < _refresh_kept:
        return
    _refresh_kept = begun
    _declarations_unreadable = read is None
    if read is None and _declarations is not None:
        # Nothing reads the rail again until the next public binding moves: dropping what the last read
        # found would refuse every platform node's credential type over one rail error until then
        return
    _declarations = read
    forget_credential_types()


async def public_binding_changed(org_id: str) -> None:
    """
    A binding of ``org_id``'s public rung moved: on the platform's org, read the declarations again.

    Called by the deploy doors after a version is published, repointed, enabled, disabled or removed on
    the public rung. Never raises: a door's mutation never fails over it.

    Args:
        org_id: The org whose public binding moved.
    """
    try:
        platform_org = account.platform_org_id()
    except Exception:  # noqa: BLE001 - an account with no platform org has no platform nodes
        return
    if org_id == platform_org:
        await refresh_declarations()


def declarations() -> Tuple[bool, List[Dict[str, Any]]]:
    """
    The credential declarations of the platform's public node versions, as last read.

    Returns:
        ``(known, declarations)``: ``known`` is False until a read has succeeded in this process.
    """
    return _declarations is not None, list(_declarations or [])


def unavailable() -> Optional[str]:
    """Why the last read of the credential declarations failed, in words fit for a caller (no server detail), or None."""
    return DECLARATIONS_UNREADABLE if _declarations_unreadable else None
