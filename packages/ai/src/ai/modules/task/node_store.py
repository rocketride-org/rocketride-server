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
:func:`declarations`), read from the rows alone: as the server starts, each
time a public binding of the platform's moves through this server, and when a
request resolves a node whose credential type is not among them (the rail was
written by another process: a seed, another server).

The server installs no node: a run downloads the ones its pipeline names once
it has started (``node_fetch``, ``ai/node.py``).
"""

import asyncio
import base64
import contextlib
import contextvars
import copy
import io
import os
import re
import time
import zipfile
from collections import OrderedDict
from typing import Any, Dict, Iterable, Iterator, List, Optional, Set, Tuple

from rocketlib import debug, warning
from rocketlib.config import _CachedSchema

from ai.account import account
from ai.common.node_summary import ScanResistantCacheIndex, engine_entry

#: How many expanded node versions are kept in this process, the least recently used dropped first. Workspaces
#: fetch one node at a time where its digest changed, so the bound holds every version the active callers are served
EXPANDED_CACHE_SIZE = 2048

# What `rocketlib.resolveConfig` consumes of a service the engine lists
_SCHEMA_KEYS = ('properties', 'params', 'capabilities')

# (content digest, node id) -> {definition, entry, schema}: one node version as the engine expanded it. The
# digest is the node folder's, which several ids of one folder share (a folder may define several nodes),
# so the id is part of the key
_expanded: 'OrderedDict[Tuple[str, str], Dict[str, Any]]' = OrderedDict()
_expanded_index: 'ScanResistantCacheIndex[Tuple[str, str], Dict[str, Any]]' = ScanResistantCacheIndex()

# The nodes the request being served resolved: provider -> node (``use``)
_resolved: contextvars.ContextVar[Dict[str, Dict[str, Any]]] = contextvars.ContextVar('resolved_nodes', default={})

# The credential declarations of the platform's public node versions, or None until they have been read
_declarations: Optional[List[Dict[str, Any]]] = None

# Whether the last read of the declarations failed
_declarations_unreadable = False

# How many reads of the declarations have begun, and which of them the declarations kept came from
_refreshes_begun = 0
_refresh_kept = 0

#: The least time between two reads of the declarations that an unknown credential type, or an uploaded form that
#: differs from the one held, asks for, in seconds (:func:`read_again`): one read, not one on each request
UNKNOWN_TYPE_READ_SECONDS = 30.0

# The read an unknown credential type asked for, while it is under way, and when the last one began
_unknown_type_read: Optional['asyncio.Future[None]'] = None
_unknown_type_read_at: Optional[float] = None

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
        node: The version's ``metadata.node`` with its ``artifactPath`` (``resolve_nodes``, ``list_nodes``).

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
    found = _expanded_index.get(_expanded, key, EXPANDED_CACHE_SIZE)
    if found is not None:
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
    _expanded_index.put(_expanded, key, done.result(), EXPANDED_CACHE_SIZE)


async def _expand(node: Dict[str, Any]) -> Dict[str, Any]:
    """Read a node version's definition and have the engine expand it (:func:`expanded` keeps the result)."""
    authored = await definition_of(node)
    definition = _inline_icon(authored, _icon_of(node, authored))
    entry = await asyncio.to_thread(engine_entry, definition)
    result = {
        'definition': definition,
        'entry': entry,
        'schema': _CachedSchema({name: entry[name] for name in _SCHEMA_KEYS if name in entry}),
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


# ==== One node version's requirement files =======================================

#: How many node versions' requirement files are kept in this process, the least recently used dropped first
REQUIREMENTS_CACHE_SIZE = 2048

# (content digest, node id) -> {path inside the node: text}: one node version's requirement and override
# files. A version never changes, so an entry is never stale
_requirements: 'OrderedDict[Tuple[str, str], Dict[str, str]]' = OrderedDict()
_requirements_index: 'ScanResistantCacheIndex[Tuple[str, str], Dict[str, str]]' = ScanResistantCacheIndex()


async def requirement_files(node: Dict[str, Any]) -> Dict[str, str]:
    """
    The requirement and override files of one node version, as text.

    A run installs its Python packages before it has any node, so the server writes these into its task
    file. They are read from the version's ``dist/`` folder in the store, where a seed and an upload put
    them apart from the package (``seed_nodes.served_files``, ``node_deploy.write_requirement_files``). A
    version stored before they were kept there has none in ``dist/``: its package is read instead. The
    result is kept by the version's content digest and id, so a version is read once.

    Args:
        node: The version's row as ``resolve_kinds`` returns it (``artifactPath``, ``sha256``, ``nodeId``,
            ``module``, ``orgId``).

    Returns:
        ``{path inside the node: text}`` of every ``requirement*.txt`` and ``overrides.txt``, each exactly
        as stored; ``{}`` for a node with none. The caller's own copy.

    Raises:
        UnicodeDecodeError: One of the files is not UTF-8 text.
        Exception: The store cannot list or read the files, or the package cannot be read.
    """
    key = _expansion_key(node)
    found = _requirements_index.get(_requirements, key, REQUIREMENTS_CACHE_SIZE) if key[0] else None
    if found is not None:
        return dict(found)
    files = await _read_requirement_files(node)
    if key[0]:
        _requirements_index.put(_requirements, key, files, REQUIREMENTS_CACHE_SIZE)
    return dict(files)


async def _read_requirement_files(node: Dict[str, Any]) -> Dict[str, str]:
    """Read a node version's requirement files: its ``dist/`` folder's, else its package's."""
    from ai.account.deployment_backend import artifact_content_dir
    from ai.account.node_deploy import read_package
    from ai.account.store import Store
    from ai.common.node_packages import is_requirement_file, node_files

    # Step 1: the files kept apart from the package. The listing names every file under the folder by its
    # path in the store
    store = Store.instance()._store
    root = f'{artifact_content_dir(str(node.get("artifactPath") or ""))}/dist/'
    found: Dict[str, bytes] = {}
    for path in await store.list_files(root):
        if path.startswith(root) and is_requirement_file(path[len(root) :]):
            found[path[len(root) :]] = await store.read_bytes(path)

    # Step 2: none there: a version stored before they were kept apart, or a node that has none. The
    # package holds the whole node folder, so it answers both
    if not found:
        with zipfile.ZipFile(io.BytesIO(await read_package(node))) as archive:
            files = node_files(archive, str(node.get('module') or ''))
        found = {rel: data for rel, data in files.items() if is_requirement_file(rel)}

    # As stored: a file that is not UTF-8 raises, never a guess at its text
    return {rel: found[rel].decode('utf-8') for rel in sorted(found)}


# ==== The node sources' requirement files ========================================

# The engine's definition of a node does not say which folder it came from, so the folders of the node
# sources are read here, once per process:
# node sources folder -> {provider: [(folder name, definition file)]}: the definition files whose text
# names the provider as a protocol (``_scan_source_definitions``)
_source_definitions: Dict[str, Dict[str, List[Tuple[str, str]]]] = {}
# node sources folder -> {provider: folder name, or None}: each provider asked for, as its definition
# file, parsed, settled it (``_source_module``)
_source_modules: Dict[str, Dict[str, Optional[str]]] = {}

# A protocol member in a definition's text, quoted either way or not at all: its scheme is a provider
_PROTOCOL_MEMBER = re.compile(r"""["']?protocol["']?\s*:\s*["']([^"':/\s]+):""")


def _scan_source_definitions(sources: str) -> Dict[str, List[Tuple[str, str]]]:
    """
    The definition files of a folder of node sources, by the provider each one's text names.

    The files the engine's scan reads: ``<sources>/<folder>/services*.json``. Each is searched as text, not
    parsed: a start waits for this, and parsing every definition takes seconds. What the text names is
    settled by parsing the one file a provider needs (:func:`_source_module`). A compiled node's folder
    (it holds a ``CMakeLists.txt``) is left out: what runs of it is the library its package carries, never
    its sources. A file that cannot be read is left out too: the engine reports it when it scans.

    Args:
        sources: The folder of node sources.

    Returns:
        ``{provider in lower case: [(folder name, definition file path)]}``, in folder and file order.
    """
    found: Dict[str, List[Tuple[str, str]]] = {}
    for folder in sorted(os.listdir(sources)):
        root = os.path.join(sources, folder)
        if not os.path.isdir(root) or os.path.isfile(os.path.join(root, 'CMakeLists.txt')):
            continue
        for name in sorted(os.listdir(root)):
            if not re.fullmatch(r'services\..*\.json|services\.json', name):
                continue
            try:
                with open(os.path.join(root, name), encoding='utf-8') as file:
                    text = file.read()
            except (OSError, ValueError):
                continue
            for provider in {match.lower() for match in _PROTOCOL_MEMBER.findall(text)}:
                found.setdefault(provider, []).append((folder, os.path.join(root, name)))
    return found


def _source_module(sources: str, provider: str) -> Optional[str]:
    """
    The folder of the node sources that defines ``provider`` as a Python node, or None.

    Args:
        sources: The folder of node sources.
        provider: A provider a pipeline names, in lower case.

    Returns:
        The folder's name: the first whose definition, parsed, has ``provider`` as its protocol. None when
        the sources define no such node, or only as a compiled one.
    """
    import json5

    if sources not in _source_definitions:
        _source_definitions[sources] = _scan_source_definitions(sources)
    settled = _source_modules.setdefault(sources, {})
    if provider not in settled:
        settled[provider] = None
        for folder, path in _source_definitions[sources].get(provider, []):
            # The text named the provider; the definition as the engine reads it (comments and all) decides
            try:
                with open(path, encoding='utf-8') as file:
                    definition = json5.loads(file.read())
            except (OSError, ValueError):
                continue
            protocol = definition.get('protocol') if isinstance(definition, dict) else None
            if str(protocol or '').split(':')[0].lower() == provider:
                settled[provider] = folder
                break
    return settled[provider]


def _read_source_requirements(sources: str, modules: Iterable[str]) -> Dict[str, Dict[str, str]]:
    """
    The requirement and override files of node folders of the node sources, as they are on disk now.

    Args:
        sources: The folder of node sources.
        modules: The node folders' names.

    Returns:
        ``{folder name: {path inside the folder, with '/': text}}``, an entry for every folder: ``{}`` for
        one that has none.

    Raises:
        OSError: A file cannot be read.
        UnicodeDecodeError: A file is not UTF-8 text.
    """
    from ai.common.node_packages import is_requirement_file

    found: Dict[str, Dict[str, str]] = {}
    for module in modules:
        root = os.path.join(sources, module)
        files: Dict[str, str] = {}
        for folder, _, names in os.walk(root):
            for name in names:
                rel = os.path.relpath(os.path.join(folder, name), root).replace(os.sep, '/')
                if is_requirement_file(rel):
                    # newline='' keeps the file's own line ends: the text is the file's, unchanged
                    with open(os.path.join(folder, name), encoding='utf-8', newline='') as file:
                        files[rel] = file.read()
        found[module] = dict(sorted(files.items()))
    return found


def source_requirement_files(providers: Iterable[str]) -> Dict[str, Dict[str, str]]:
    """
    The requirement files of the nodes among ``providers`` that the server's node sources define.

    A server started ``--nodes=<folder>`` runs a node of that folder from the folder, whatever version the
    rail holds, and may run one the rail does not hold at all. So such a node's requirement files are the
    folder's, read at each start (sources change while a server runs). The keys also tell the run which
    folder each of its nodes is in, before it has loaded anything. A compiled node is not among them: its
    library comes from its package, so its rail version's files stand.

    Args:
        providers: The providers a pipeline names, in their one form and lower case (``_providers_of``).

    Returns:
        ``{folder name: {path inside the folder: text}}`` for each such node, ``{}`` for one with no
        requirement or override file; nothing on a server started with no node sources.

    Raises:
        OSError: A file cannot be read.
        UnicodeDecodeError: A file is not UTF-8 text.
    """
    # Imported here: tests replace the engine's answer on the module
    from rocketlib import nodesSourceDir

    sources = nodesSourceDir()
    if not sources:
        return {}
    # Read in the caller's own turn, with no await: a few small local files, and starts that arrive
    # together keep the order they arrived in
    modules = {_source_module(sources, provider) for provider in sorted(providers)} - {None}
    return _read_source_requirements(sources, sorted(modules))


async def run_requirements(pipeline: Dict[str, Any], nodes: Iterable[Dict[str, Any]]) -> Dict[str, Dict[str, str]]:
    """
    The requirement files a run of ``pipeline`` is handed in its task file, by node folder.

    Each node comes from where the run loads it: a node the server's node sources define, from the sources
    (:func:`source_requirement_files`); every other, from the version the rail serves the run's owner
    (:func:`requirement_files`). The sources' files replace the rail version's of the same folder, and
    name the nodes the rail does not serve at all (a test node, a node only in the sources).

    Args:
        pipeline: The run's pipeline (``components``).
        nodes: The versions the rail serves the run's owner, seeded and published (``resolve_kinds``).

    Returns:
        ``{node folder: {path inside the folder: text}}``. Providers that share a folder share one entry,
        and a node with no requirement file has none.

    Raises:
        Exception: A version's or a source folder's files cannot be read, or one is not UTF-8 text.
    """
    # The sources first: their answer stands for every folder they define, also when it is "none", and
    # the rail's version of such a folder is not read at all
    components = pipeline.get('components')
    read = source_requirement_files(_providers_of(components if isinstance(components, list) else []))
    for node in nodes:
        module = str(node.get('module') or '')
        if module and module not in read:
            read[module] = await requirement_files(node)
    return {module: files for module, files in read.items() if files}


# ==== A request's nodes ==========================================================


def _key(provider: Any) -> str:
    """The provider a lookup is keyed by: the node's id, in lower case."""
    return str(provider or '').lower()


def _providers_of(components: Iterable[Any]) -> Set[str]:
    """Every provider a pipeline names, in lower case. A run loads nothing else."""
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
        ``(published, seeded)``: provider -> the version's row (``resolve_nodes``), the uploaded versions
        apart from the seeded ones, with ``definition``, ``entry`` and ``schema`` for each node the engine
        does not have. A node of the platform's namespace no rung serves is left out (the engine says so
        if it has none).

    Raises:
        PermissionError: ``strict``, and a published node no rung serves the owner (or no owner) that the
            engine does not have itself.
        Exception: ``strict``, and a definition cannot be read or the engine refuses it.
    """
    # Imported here: tests replace the engine's lookup on the module
    from rocketlib import getServiceDefinition

    from ai.account.node_deploy import is_uploaded, resolve_nodes

    components = pipeline.get('components') if 'components' in pipeline else [pipeline.get('component')]
    providers = _providers_of(components if isinstance(components, list) else [])
    if not engine_rows:
        providers = {provider for provider in providers if getServiceDefinition(provider) is None}
    published: Dict[str, Dict[str, Any]] = {}
    seeded: Dict[str, Dict[str, Any]] = {}
    for provider in sorted(providers):
        try:
            served = await resolve_nodes(account_info, [provider])
        except PermissionError:
            # A node the engine has itself (--nodes=<folder>) is the one that runs, published or not: like a
            # seeded node of the node sources, it has no row to hand the run. Any other refuses a run
            if strict and getServiceDefinition(provider) is None:
                raise
            continue
        for name, node in served.items():
            (published if is_uploaded(node) else seeded)[name] = node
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
    # A node whose credential type the server does not hold: the rail may have been written since it was read
    await _learn_types([*published.values(), *seeded.values()])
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
    from ai.credentials.credential_types import forget_credential_types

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
        # The rail is read again only when a public binding moves or a node names a type the server does
        # not hold: dropping what the last read found would refuse every platform node's credential type
        # over one rail error until then
        return
    _declarations = read
    forget_credential_types()


def _unknown_types(nodes: Iterable[Dict[str, Any]]) -> List[str]:
    """
    The credential types the resolved ``nodes`` name that the server does not hold, sorted.

    A type the engine declared and the server cannot read is held (it has a refusal to give), and a node
    left to the engine has no definition here: its type is the engine's own.

    Args:
        nodes: Resolved node versions (``resolve_kinds``).

    Returns:
        The type names, each once.
    """
    from ai.credentials.credential_types import credential_types

    table = credential_types()
    unknown: Set[str] = set()
    for node in nodes:
        definition = node.get('definition') if 'entry' in node else None
        block = definition.get('credentials') if isinstance(definition, dict) else None
        kind = block.get('type') if isinstance(block, dict) else None
        if isinstance(kind, str) and kind and kind not in table and table.refusal(kind) is None:
            unknown.add(kind)
    return sorted(unknown)


def _unknown_type_read_ended(done: 'asyncio.Future[None]') -> None:
    """The read an unknown credential type asked for ended: the next one may begin."""
    global _unknown_type_read
    _unknown_type_read = None
    # A read that raised is answered here, so the loop reports no exception nobody took
    if not done.cancelled():
        done.exception()


async def _learn_types(nodes: Iterable[Dict[str, Any]]) -> None:
    """
    Read the declarations again when a resolved node names a credential type the server does not hold.

    The declarations are a copy of the rail's rows, read as the server starts and each time a public
    binding moves through this server. A seed writes the rows from a process of its own, and so does
    another server: a server that read the rail before them holds none of their types, and would refuse
    every node that runs on a connection until its next start. Requests that meet such a type at the same
    moment share one read; a type no row declares asks for one read in ``UNKNOWN_TYPE_READ_SECONDS``, not
    one on each request. A server that never read the declarations (its start has not) reads none here.
    Never raises: a read that fails leaves the types as they were, and the node is refused as before.

    Args:
        nodes: The node versions a request resolved (``resolve_kinds``).
    """
    if _declarations is None:
        return
    try:
        unknown = _unknown_types(nodes)
    except Exception:  # noqa: BLE001 - the types cannot be asked for: the request's own check says so
        return
    if unknown:
        await read_again(f'credential type(s) {", ".join(unknown)} are not known')


async def read_again(why: str) -> bool:
    """
    Read the declarations again for a caller that met a type the declarations held may be behind on.

    The read :func:`_learn_types` makes, with its bound: callers at the same moment share one read, and at most
    one begins in ``UNKNOWN_TYPE_READ_SECONDS``, whatever asked for it, so no caller can have the rail read on
    each request. A server that never read the declarations (its start has not) reads none here. Never raises.

    Args:
        why: What the caller met, for the log.

    Returns:
        Whether a read was made or joined: False when the server never read the declarations or one began within
        the interval.
    """
    global _unknown_type_read, _unknown_type_read_at
    if _declarations is None:
        return False
    if _unknown_type_read is None:
        now = time.monotonic()
        if _unknown_type_read_at is not None and now - _unknown_type_read_at < UNKNOWN_TYPE_READ_SECONDS:
            return False
        _unknown_type_read_at = now
        debug(f'[node_store] {why}: reading the declarations again')
        _unknown_type_read = asyncio.ensure_future(refresh_declarations())
        _unknown_type_read.add_done_callback(_unknown_type_read_ended)
    # Shielded: a request cancelled while it waits takes the read from no other request
    with contextlib.suppress(Exception):
        await asyncio.shield(_unknown_type_read)
    return True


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
