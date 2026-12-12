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
The node packages EaaS serves: the nodes the server's index lists and its
nodes/ folder does not hold. Their definitions travel with each catalogue,
validation and stack call as the engine's custom services; before a run starts,
the ones its pipeline names are unpacked into nodes/, so the run's start-up
scan loads them.
"""

import base64
import contextvars
import copy
import json
import os
import tempfile
import threading
from typing import Any, Dict, Iterable, List, Optional, Set, Tuple

from rocketlib import IJson, getServiceDefinition, getServiceDefinitions, warning

from ai.account import account
from ai.common import node_packages, node_release
from ai.constants import CONST_NODES_CONTRACT

# name -> index entry, provider (logical type) -> name, provider -> definition with its icon inline, and
# provider -> the schema the engine resolved from that definition; providers are keyed in lower case, as
# the engine ignores case when it looks one up
_nodes: Dict[str, Dict[str, Any]] = {}
_providers: Dict[str, str] = {}
_definitions: Dict[str, Dict[str, Any]] = {}
_schemas: Dict[str, Dict[str, Any]] = {}

# What `rocketlib.resolveConfig` consumes of a service the engine lists
_SCHEMA_KEYS = ('properties', 'params', 'capabilities')

# Every node the index lists that start() did not refuse, and provider -> name of those the engine found on disk
# at start: a copy an earlier run unpacked is the engine's own from then on, yet a run in a container of its own
# needs it as much
_index: Dict[str, Dict[str, Any]] = {}
_on_disk: Dict[str, str] = {}

# Two runs naming the same node must not unpack it at once
_unpacking = threading.Lock()

# Whether start() has run in this process: until it has, what the server serves is not known, so nothing
# built from the engine's answer for this process's custom services may be kept (credential_types)
_started = False

# Why this process serves none of the index's nodes, as a caller may read it, or None: a fixed sentence per
# case with its code, never the logged text (which can hold an exception, a path or the node names). A
# credential refusal names it: a type only a served node declares is otherwise just unknown, with no reason
_unavailable: Optional[str] = None


def started() -> bool:
    """Whether this process has read the node index (start), so `custom()` is what it serves."""
    return _started


def unavailable() -> Optional[str]:
    """Why this process serves none of the index's nodes, in words fit for a caller (no server detail), or None."""
    return _unavailable


# The published nodes the control being built or started resolved: provider -> node (``use``)
_published: contextvars.ContextVar[Dict[str, Dict[str, Any]]] = contextvars.ContextVar('published_nodes', default={})


def start() -> None:
    """Keep what the index lists and nodes/ does not hold; an index it cannot use serves nothing."""
    global _started, _unavailable
    _unavailable = None
    try:
        _start()
    finally:
        _started = True
        # Nothing built before now, for this process's served nodes, may stand: the engine's credential
        # types and the services catalogue are built again at their next use, with them
        from ai.egress.credential_types import forget_credential_types

        from . import services_catalog

        forget_credential_types()
        services_catalog.invalidate()


#: What a caller is told for each way the store serves nothing: its code and a fixed sentence, no server detail.
_AFTER = "; see the server's log, and restart the server once it is fixed"
VERSION_MISMATCH = f"NODE_VERSION_MISMATCH: the server's node index is for another engine version{_AFTER}"
INDEX_UNREADABLE = f'NODE_REGISTRY_UNAVAILABLE: the server could not read its node index{_AFTER}'
NODES_READ_ONLY = f"NODE_REGISTRY_UNAVAILABLE: the server's nodes folder cannot be written{_AFTER}"


def _serve_nothing(logged: str, said: str) -> None:
    """
    Log why the index's nodes are not served, and keep the caller's sentence for a credential refusal to name.

    Args:
        logged: The full reason, for the server's log only.
        said: The fixed sentence a caller may read (:data:`VERSION_MISMATCH` and the others).
    """
    global _unavailable
    _unavailable = said
    warning(logged)


def _start() -> None:
    """The work of :func:`start`."""
    try:
        index = account.node_index()
        if index.get('contract') != CONST_NODES_CONTRACT:
            _serve_nothing(
                f'NODE_VERSION_MISMATCH: node index contract {index.get("contract")}, engine reads '
                f'{CONST_NODES_CONTRACT}; only the nodes the server carries are available until the server is restarted',
                VERSION_MISMATCH,
            )
            return
        nodes, providers, definitions, on_disk = _served(index)
        offered = set(nodes)
        # A node that only references a type is refused before the engine is asked: once a run places
        # it, the engine walks its folder, and with no declarer of the type on disk no engine starts
        _drop_reference_only(nodes, providers, definitions)
        # The engine parses them now: a definition it refuses would fail every catalogue call. A
        # definition in the old node format is refused here, like one on disk, and so is a connection
        # form that differs from the one the server's own nodes register for its type. A refused node
        # is left out, named, and the others are served. What the engine lists for each is the
        # resolved schema a server-side lookup needs before the node is unpacked. The internal ones
        # are asked for too: a pipeline names them like any other (`response`), and the listing a UI
        # gets leaves them out. A node that imports a refused one cannot run either: it is left out
        # too, naming why, and the set left is asked again, until a call takes it as it stands
        while True:
            listing = _listed(nodes, providers, definitions)
            refused = offered - set(nodes)
            if not _drop_dependents(index, nodes, providers, definitions, refused):
                break
        schemas = _schemas_of(listing, definitions)
        # A refused node's package never replaces a copy on disk: the next start would load what this one refused
        _replace_stale(index, refused)
    except Exception as e:
        _serve_nothing(
            f'NODE_REGISTRY_UNAVAILABLE: the node index could not be used ({e}); only the nodes the server carries are '
            'available until the server is restarted',
            INDEX_UNREADABLE,
        )
        return
    # The copies on disk load in every run, whether or not more can be unpacked. A node refused here is never
    # placed, so what a copy on disk imports is followed only through the others
    _index.update({name: entry for name, entry in index['nodes'].items() if name not in refused})
    _on_disk.update(on_disk)
    problem = _unwritable(node_release.nodes_dir()) if nodes else None
    if problem:
        # A read-only install: say so once, rather than refuse every run that names one
        _serve_nothing(
            f'NODE_REGISTRY_UNAVAILABLE: {problem}; not available until the server is restarted: {", ".join(sorted(nodes))}',
            NODES_READ_ONLY,
        )
        return
    _nodes.update(nodes)
    _providers.update(providers)
    _definitions.update(definitions)
    _schemas.update(schemas)
    # A credentials block the engine took but that breaks a rule needing the node's schema (its
    # "when" keys and values): said once, here, as the engine says a block it refuses. Imported
    # here: the credentials module reads this store lazily
    from .task_credentials import declaration_problems

    for problem in declaration_problems(definitions, schemas.get):
        warning(f'NODE_CREDENTIALS_INVALID: {problem}')


def _listed(nodes: Dict[str, Any], providers: Dict[str, str], definitions: Dict[str, Any]) -> Any:
    """
    The engine's listing with the served definitions, leaving out each node the engine refuses.

    One call lists them all. Only when the engine refuses that call is the served set built again,
    a node at a time in name order: the set accepted so far plus the next node, in ONE call; a node
    whose call is refused waits, the set stays, and the nodes that waited are asked again, against
    the grown set, until a pass accepts none of them (a node that references a type another served
    node declares is so taken once its declarer is in). Each node still refused then is dropped from
    nodes, providers and definitions (in place) with a warning naming it and giving the
    engine's sentence. The set served is by construction one the engine accepted together. The
    node's publisher has no channel from here: the warning, in the server's log, is what says it.

    On the failure path only: about one call per served node, each listing the set accepted so far
    (about 60 ms for every node of a release, so a few seconds in all, once, at the start).

    Args:
        nodes: The served nodes, name -> index entry; a refused one is removed.
        providers: Provider -> node name; a refused node's providers are removed.
        definitions: Provider -> definition; a refused node's definitions are removed.

    Returns:
        What getServiceDefinitions listed for the nodes left; None when none is left.
    """
    try:
        return getServiceDefinitions(list(definitions.values()), True)
    except Exception:  # noqa: BLE001 - the set is built again a node at a time, and each refusal named
        pass

    def own(name: str) -> List[Any]:
        return [definitions[p] for p, owner in providers.items() if owner == name and p in definitions]

    accepted: List[Any] = []
    listing: Any = None
    refused: Dict[str, str] = {}
    waiting = [name for name in sorted(nodes) if own(name)]
    while waiting:
        still: List[str] = []
        for name in waiting:
            try:
                listing = getServiceDefinitions(accepted + own(name), True)
            except Exception as e:  # noqa: BLE001 - the engine's sentence is the refusal; the node waits
                refused[name] = str(e)
                still.append(name)
                continue
            accepted.extend(own(name))
            refused.pop(name, None)
        if len(still) == len(waiting):
            break
        waiting = still
    for name in sorted(refused):
        warning(f'NODE_REFUSED: {name} is not served: {refused[name]}')
        _leave_out(name, nodes, providers, definitions)
    return listing if accepted else None


def _services_of(listed: Any) -> Dict[str, Any]:
    """Every service a `getServiceDefinitions` listing holds, by lower-case name."""
    services = (IJson.toDict(listed) if listed is not None else {}).get('services') or {}
    return {str(name).lower(): entry for name, entry in services.items()}


def _schemas_of(listed: Any, providers: Iterable[str]) -> Dict[str, Dict[str, Any]]:
    """The resolved schema the engine made of each served definition: provider -> what `resolveConfig` consumes.

    Args:
        listed: What `getServiceDefinitions(custom, True)` returned: every service the engine knows and the
            custom ones, the internal ones included.
        providers: The providers served, in lower case.

    Returns:
        The schema of each provider the listing holds.
    """
    by_name = _services_of(listed)
    schemas: Dict[str, Dict[str, Any]] = {}
    for provider in providers:
        entry = by_name.get(provider)
        if isinstance(entry, dict):
            schemas[provider] = {key: entry[key] for key in _SCHEMA_KEYS if key in entry}
    return schemas


def _served(index: Dict[str, Any]) -> Tuple[Dict[str, Any], Dict[str, str], Dict[str, Any], Dict[str, str]]:
    """The index's nodes not on disk (name -> entry, provider -> name, provider -> definition), and those on disk.

    The last map is provider -> name of the nodes the engine finds on disk.
    """
    nodes: Dict[str, Any] = {}
    providers: Dict[str, str] = {}
    definitions: Dict[str, Any] = {}
    on_disk: Dict[str, str] = {}
    for name, entry in index['nodes'].items():
        services = {file: json.loads(text) for file, text in entry['services'].items()}
        protocols = [service['protocol'].split(':')[0] for service in services.values() if 'protocol' in service]
        # A node found on disk (a development tree, or the server still carries it) is the engine's own;
        # one with no service, a library others import, is placed only through their `requires`
        if protocols and all(getServiceDefinition(provider) is not None for provider in protocols):
            for provider in protocols:
                on_disk.setdefault(provider.lower(), name)
            continue
        for provider in protocols:
            if providers.setdefault(provider.lower(), name) != name:
                warning(
                    f'Node index: {provider} is in both {providers[provider.lower()]} and {name}; {name} is not served for it'
                )
        nodes[name] = entry
        for service in services.values():
            provider = service.get('protocol', '').split(':')[0].lower()
            if providers.get(provider) == name:
                definitions[provider] = _inline_icon(service, entry['icons'])
    return nodes, providers, definitions, on_disk


def _drop_dependents(
    index: Dict[str, Any],
    nodes: Dict[str, Any],
    providers: Dict[str, str],
    definitions: Dict[str, Any],
    refused: Set[str],
) -> bool:
    """
    Leave out each served node that imports a refused one, directly or through another, with a warning naming it.

    A node's requires are placed with it (place); one that is refused is never placed, so a node that
    imports it would start without its code. refused grows with each node left out here.

    Args:
        index: The node index.
        nodes: The served nodes, name -> index entry; a node left out is removed.
        providers: Provider -> node name; its providers are removed.
        definitions: Provider -> definition; its definitions are removed.
        refused: The names refused so far.

    Returns:
        Whether a node was left out: the set left is then one the engine has not yet taken together.
    """
    dropped = False
    changed = True
    while changed:
        changed = False
        for name in sorted(nodes):
            missing = sorted(set(index['nodes'].get(name, {}).get('requires') or ()) & refused)
            if not missing:
                continue
            warning(f'NODE_REFUSED: {name} is not served: it imports {", ".join(missing)}, which is not served')
            refused.add(name)
            _leave_out(name, nodes, providers, definitions)
            changed = dropped = True
    return dropped


#: The members of a credentials block that declare its connection's form, as the engine reads them
_FORM_KEYS = ('label', 'description', 'properties', 'oneOf')


def _drop_reference_only(nodes: Dict[str, Any], providers: Dict[str, str], definitions: Dict[str, Any]) -> None:
    """
    Leave out each served node whose credentials block only references a type, with a warning naming it.

    A run that names the node places its folder, and the engine walks every folder placed: there its
    block must find a node on disk that declares the type, and a served sibling is not on disk, so no
    engine would start. A node declares the form of the type it uses, as every node does.

    Args:
        nodes: The served nodes, name -> index entry; a node left out is removed.
        providers: Provider -> node name; its providers are removed.
        definitions: Provider -> definition; its definitions are removed.
    """
    for name in sorted(nodes):
        for provider, owner in sorted(providers.items()):
            block = definitions.get(provider, {}).get('credentials') if owner == name else None
            if isinstance(block, dict) and not any(key in block for key in _FORM_KEYS):
                warning(
                    f'NODE_REFUSED: {name} is not served: its credentials block declares no form for the type it '
                    f'uses ({block.get("type")})'
                )
                _leave_out(name, nodes, providers, definitions)
                break


def _leave_out(name: str, nodes: Dict[str, Any], providers: Dict[str, str], definitions: Dict[str, Any]) -> None:
    """Remove a node, its providers and their definitions from the served set (in place)."""
    del nodes[name]
    for provider in [provider for provider, owner in providers.items() if owner == name]:
        providers.pop(provider, None)
        definitions.pop(provider, None)


def _replace_stale(index: Dict[str, Any], refused: Iterable[str] = ()) -> None:
    """Replace the copies an earlier release unpacked into nodes/ with this index's, so the next run loads them.

    The engine's start-up scan does not load a folder whose digest this index does not name: such a node is
    served from this release's definition, and its folder is replaced here, so the engines started from now
    on load this release's code. A copy of a node this index no longer lists is named, so it can be deleted.
    """
    refused = set(refused)
    for name, entry in index['nodes'].items():
        # A node the engine refused in this start is never written over a copy on disk
        if name in refused:
            continue
        folder = os.path.join(node_release.nodes_dir(), name)
        # None: the server's own folder, or nothing there
        old = node_packages.digest_of(folder)
        if old is None or old == entry['sha256']:
            continue
        try:
            with _unpacking:
                # The new copy may import a node not on disk, which no pipeline naming this one would place
                for other in _with_requires([name], index['nodes']):
                    if other in refused:
                        continue
                    sha256 = index['nodes'][other]['sha256']
                    path = os.path.join(node_release.nodes_dir(), other)
                    on_disk = node_packages.digest_of(path)
                    # A folder with no digest is the server's own
                    if other == name or (on_disk != sha256 and (on_disk is not None or not os.path.isdir(path))):
                        node_packages.unpack(
                            other, account.node_package(other, sha256), sha256, node_release.nodes_dir()
                        )
        except Exception as e:
            warning(f"Node {name}: {folder} holds an earlier release's copy and could not be replaced ({e}); delete it")
            continue
        warning(
            f"Node {name}: replaced the copy an earlier release unpacked with this release's; the engines started from now on load it"
        )
    # A folder with a digest is EaaS's own copy: one this release does not list is not loaded (no digest of this
    # index is its own), and is named so it can be deleted
    nodes_dir = node_release.nodes_dir()
    for name in sorted(os.listdir(nodes_dir)) if os.path.isdir(nodes_dir) else []:
        folder = os.path.join(nodes_dir, name)
        if name not in index['nodes'] and node_packages.digest_of(folder) is not None:
            warning(
                f'Node {name}: {folder} holds a node an earlier release unpacked and this release does not list; delete it'
            )


def _unwritable(nodes_dir: str) -> Optional[str]:
    """Why a node cannot be unpacked into nodes_dir, or None: it is staged in nodes/ and moved in place."""
    try:
        # A real write: os.access does not see read-only mounts
        with tempfile.NamedTemporaryFile(dir=nodes_dir):
            pass
    except OSError as e:
        return f'{nodes_dir} is not writable ({e})'
    return None


def _inline_icon(service: Dict[str, Any], icons: Dict[str, str]) -> Dict[str, Any]:
    """A definition passed as JSON has no folder, so its icon travels as a data: URL."""
    service = copy.deepcopy(service)
    svg = icons.get(service.get('icon', ''))
    if svg is None:
        service.pop('icon', None)
    else:
        service['icon'] = 'data:image/svg+xml;base64,' + base64.b64encode(svg.encode('utf-8')).decode('ascii')
    return service


def use(nodes: Dict[str, Dict[str, Any]]) -> None:
    """Serve ``nodes`` (``resolve_nodes``) to the lookups of this request alone, as the engine's custom services are."""
    _published.set(nodes)


def published_definitions(nodes: Dict[str, Dict[str, Any]]) -> Dict[str, Dict[str, Any]]:
    """Each resolved node's definitions, provider -> definition, the icon inlined as for an index node."""
    definitions: Dict[str, Dict[str, Any]] = {}
    for node in nodes.values():
        for service in node['services'].values():
            provider = str(service.get('protocol', '')).split(':')[0].lower()
            if provider in nodes:
                definitions[provider] = _inline_icon(service, node['icons'])
    return definitions


def custom() -> List[Dict[str, Any]]:
    """The definitions of the nodes EaaS serves, this request's published ones included, for the engine's `custom` argument."""
    return list({**_definitions, **published_definitions(_published.get())}.values())


def served(provider: str) -> Optional[Dict[str, Any]]:
    """The definition of a node EaaS serves, for a lookup the engine cannot answer."""
    published = _published.get()
    if provider.lower() in published:
        return published_definitions(published).get(provider.lower())
    return _definitions.get(provider.lower())


def schema(provider: str) -> Optional[Dict[str, Any]]:
    """The resolved schema of a node EaaS serves (`properties`, `params`, `capabilities`): what the engine's
    `getServiceSchema` answers for a node it carries. `ai.common.node_config.node_schema` falls back to it.
    """
    published = _published.get()
    if provider.lower() in published:
        return published[provider.lower()]['schema']
    return _schemas.get(provider.lower())


def _providers_of(components: Iterable[Dict[str, Any]]) -> Set[str]:
    """Every provider a pipeline names, in lower case. A run loads nothing else: no node inserts another."""
    return {str(component.get('provider', '')).lower() for component in components if isinstance(component, dict)}


def _with_requires(names: Iterable[str], nodes: Optional[Dict[str, Any]] = None) -> List[str]:
    """The names with the nodes they import (the `requires` of nodes, by default the served ones), each after them.

    A node is unpacked only once what it imports is, so a failed unpack never leaves one on disk without them:
    after a restart the engine loads it as its own and nothing would place them.
    """
    nodes = _nodes if nodes is None else nodes
    order: List[str] = []
    seen: Set[str] = set()

    def visit(name: str) -> None:
        if name in seen:
            return
        seen.add(name)
        for other in sorted(nodes[name].get('requires', [])):
            if other in nodes:
                visit(other)
        order.append(name)

    for name in sorted(names):
        visit(name)
    return order


def place(pipeline: Dict[str, Any], isolated: bool = False) -> List[str]:
    """Unpack into nodes/ each node the pipeline names that the server does not carry.

    Args:
        pipeline: The resolved pipeline.
        isolated: The run's task sees only nodes/ (a container or a pod): a node the engine loads
            from a source tree (nodes/src/nodes), which nodes/ has no folder of, is unpacked too.

    Returns:
        The index's nodes the run loads from nodes/: the nodes placed, then the copies an earlier run
        unpacked that the pipeline names or a placed node imports. A folder with no digest is the
        server's own and is not named.

    Raises:
        RuntimeError: For an isolated run while start() could not use the index, with the caller's
            sentence (:func:`unavailable`): nothing then says which nodes the task's image lacks.
    """
    if isolated and _unavailable in (VERSION_MISMATCH, INDEX_UNREADABLE):
        raise RuntimeError(_unavailable)
    providers = _providers_of(pipeline.get('components', []))
    names = _with_requires({_providers[p] for p in providers if p in _providers})
    loaded = _with_requires(set(names) | {_on_disk[p] for p in providers if p in _on_disk}, _index)
    nodes_dir = node_release.nodes_dir()
    with _unpacking:
        for name in names:
            sha256 = _nodes[name]['sha256']
            # Already unpacked: the package is not read, so a launch does not open the node archive
            if node_packages.digest_of(os.path.join(nodes_dir, name)) != sha256:
                node_packages.unpack(name, account.node_package(name, sha256), sha256, nodes_dir)
        # The image of an isolated task holds only the server's own nodes
        for name in loaded if isolated else []:
            if name not in names and not os.path.isdir(os.path.join(nodes_dir, name)):
                sha256 = _index[name]['sha256']
                node_packages.unpack(name, account.node_package(name, sha256), sha256, nodes_dir)
        return names + [
            name
            for name in loaded
            if name not in names and node_packages.digest_of(os.path.join(nodes_dir, name)) is not None
        ]


async def resolve(account_info: Any, pipeline: Optional[Dict[str, Any]] = None) -> Dict[str, Dict[str, Any]]:
    """The published nodes ``pipeline`` names (whole, or one ``component``) as the caller's rungs serve them,
    every one they serve with no pipeline; each with its definition as the engine parsed it and its schema.

    The definitions go through the engine's parser here, as an index node's do at ``start``: one it refuses
    refuses the run, and the catalogue (no pipeline) leaves it out. Empty with the rail off.
    """
    from ai.account.node_deploy import resolve_nodes

    providers = None
    if pipeline is not None:
        providers = _providers_of(pipeline.get('components') or [pipeline.get('component')])
    nodes = await resolve_nodes(account_info, providers)
    if nodes:
        definitions = published_definitions(nodes)
        try:
            listed = getServiceDefinitions(list(definitions.values()), True)
        except Exception:
            if pipeline is not None:
                raise
            # The catalogue leaves out each node the engine refuses alone, as _listed does for index nodes
            for provider in list(nodes):
                try:
                    getServiceDefinitions([definitions[provider]], True)
                except Exception as e:  # noqa: BLE001 - the engine's sentence goes to the warning
                    warning(f'NODE_REFUSED: {provider} is not served: {e}')
                    del nodes[provider], definitions[provider]
            listed = getServiceDefinitions(list(definitions.values()), True) if definitions else None
        schemas = _schemas_of(listed, definitions)
        services = _services_of(listed)
        for provider, node in nodes.items():
            node['schema'] = schemas.get(provider, {})
            node['definition'] = services.get(provider, {})
    return nodes


async def place_published(nodes: Dict[str, Dict[str, Any]], in_use: Iterable[Dict[str, Dict[str, Any]]] = ()) -> None:
    """Unpack into nodes/ the version each resolved published node names, unless it is there already.

    Raises:
        RuntimeError: An engine in ``in_use`` (its ``nodes``) runs another version of one of them.
    """
    import asyncio

    from ai.account.node_deploy import read_package

    in_use = list(in_use)
    for provider, node in nodes.items():
        # Every engine reads the one nodes/: while one runs a version, no other version of that node starts
        running = next(
            (used[provider] for used in in_use if provider in used and used[provider]['sha256'] != node['sha256']), None
        )
        if running is not None:
            raise RuntimeError(
                f'{provider} v{running["version"]} is running on this server; v{node["version"]} runs once it stops'
            )
        folder = os.path.join(node_release.nodes_dir(), node['module'])
        if node_packages.digest_of(folder) == node['sha256']:
            continue
        data = await read_package(node)
        await asyncio.to_thread(_locked_unpack, node['module'], data, node['sha256'])


def _locked_unpack(name: str, data: bytes, sha256: str) -> None:
    """Unpack one package under the lock every placement takes."""
    with _unpacking:
        node_packages.unpack(name, data, sha256, node_release.nodes_dir())
