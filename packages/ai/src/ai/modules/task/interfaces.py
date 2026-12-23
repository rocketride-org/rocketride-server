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
# =============================================================================
# INTERFACES — what a pipeline offers a front end, by address and node (plan 3.6)
#
# A front end (the chat app, the dropper, the SQL explorer) needs two facts
# to talk to a pipeline: the ADDRESS to start and the NODE to call. This
# module derives both from a pipeline spec and the node catalog, nothing
# else — no engine, no hold, no deploy-time stamp. The map it answers is
#
#     { "<address>": { "<classType>": [ {nodeId, name}, ... ] } }
#
# Every source component sits under its own address (``dev.pipe.source``)
# with its catalog classTypes; every other component sits under the PIPE
# address (``dev.pipe`` — the default source) under each classType it
# carries. Interface names are the catalog's ``classType`` words, so a front
# end filters with plain equality (``database``, ``chat``, ``dropper``).
# ``name`` is always present: the author's display name, else the node id.
#
# Which nodes a source can CALL is NOT computed here: the engine is the
# arbiter. A tool borrow of a node the entry source did not load fails at
# the engine and the front end shows that error (decided 2026-11-16).
#
# SOURCES. The classType words cannot tell sources apart: Telegram, Discord
# and the local file system all carry ``source`` alone, yet one is a
# listener and one a scan. ``pipe_sources`` answers what each source IS,
# from its provider's own declaration, under the same address the map uses:
#
#     { "<source address>": { nodeId, name, title, kind, entry, lanes, stores? } }
#
# ``kind`` is the service's ``sourceKind`` (``request``, ``listener`` or
# ``scan``; a service that declares none is a scan, ``source_kind``); ``entry``
# is how a request reaches it (``tool`` for a source that hosts tools or is
# one, else ``data``); ``lanes`` are the lanes it declares on ``_source``.
# ``stores`` is the one fact read from the wiring: the stores what is sent
# to the source ends up in. A file sent to a source that feeds no store
# completes like any other and is stored nowhere, with no error to show, so
# a front end that offers an upload has to know before (``_stores_reached``).
# The same kind decides what takes a schedule or a run-now
# (``schedule_refusal``): never a request source, a listener's schedule only
# with a run window, and never a component that is no source at all.
#
# PURE MODULE: the catalog lookup is injected so the derivation is testable
# without a server and reusable from any door. The wiring is followed by the
# engine's own walk (``component_checks.reached_ids``); a process with no
# engine to walk with leaves ``stores`` out.
# =============================================================================

from typing import Any, Awaitable, Callable, Dict, List, Mapping, Optional

from .address import build_address

# ==== Types ====================================================================

#: One catalog lookup: provider name -> the catalog entry (or None when unknown).
CatalogLookup = Callable[[str], Awaitable[Optional[Mapping[str, Any]]]]

#: The answer: address -> classType -> [{nodeId, name}].
InterfaceMap = Dict[str, Dict[str, List[Dict[str, str]]]]

#: One source, as ``pipe_sources`` describes it.
SourceInfo = Dict[str, Any]

#: The sources answer: source address -> its description.
SourceMap = Dict[str, SourceInfo]

#: The classType word that marks a source component in the catalog.
CONST_SOURCE_CLASS_TYPE = 'source'

#: The classType word of a tool (a node an agent, or a caller, calls).
CONST_TOOL_CLASS_TYPE = 'tool'

#: The classType word of a store (a node that keeps documents).
CONST_STORE_CLASS_TYPE = 'store'

#: The ways work reaches a source, as a service declares them.
SOURCE_KINDS = ('request', 'listener', 'scan')

#: The kind of a source whose service declares none (it reads on its own).
CONST_DEFAULT_SOURCE_KIND = 'scan'


# ==== The derivation ===========================================================


def _class_types(entry: Optional[Mapping[str, Any]]) -> List[str]:
    """
    The classType words of one catalog entry, in the catalog's order.

    Args:
        entry: The catalog entry for a provider, or None when unknown.

    Returns:
        The classTypes as strings; empty for an unknown provider or a
        malformed entry.
    """
    if not isinstance(entry, Mapping):
        return []
    raw = entry.get('classType')
    if isinstance(raw, str):
        return [raw]
    if not isinstance(raw, (list, tuple)):
        return []
    return [str(value) for value in raw if isinstance(value, str) and value]


def _is_source(component: Mapping[str, Any], class_types: List[str]) -> bool:
    """
    Whether a component is a source: the catalog says so, or the spec marks it.

    The spec's ``config.mode == 'Source'`` is what the engine reads when it
    infers the entry component; a node the catalog does not know (a custom
    node) still counts as a source when the author marked it one.

    Args:
        component: One entry of the pipeline's ``components``.
        class_types: The component's catalog classTypes.

    Returns:
        True for a source component.
    """
    if CONST_SOURCE_CLASS_TYPE in class_types:
        return True
    config = component.get('config')
    return isinstance(config, Mapping) and config.get('mode') == 'Source'


async def pipe_interfaces(
    pipeline: Mapping[str, Any],
    developer_id: str,
    pipe_id: str,
    lookup: CatalogLookup,
) -> InterfaceMap:
    """
    The interface map of one pipeline spec (plan 3.6).

    Args:
        pipeline: The pipeline spec (the deployed artifact, or a workspace
            spec): its ``components`` list is read, nothing else.
        developer_id: The namespace segment of the pipe's address.
        pipe_id: The pipe's short id.
        lookup: One async catalog lookup, provider -> entry.

    Returns:
        ``{address: {classType: [{nodeId, name}, ...]}}`` in the order the
        components appear in the spec. A component without an id or a
        provider is skipped; a component whose provider the catalog does not
        know contributes nothing unless the spec marks it a source, in which
        case it appears under its address with the ``source`` classType only.
    """
    pipe_address = build_address(developer_id, pipe_id)
    interfaces: InterfaceMap = {}
    components = pipeline.get('components') or []

    for component in components:
        # Step 1: the facts the entry needs, skipping what cannot be addressed
        if not isinstance(component, Mapping):
            continue
        node_id = str(component.get('id') or '')
        provider = str(component.get('provider') or '')
        if not node_id or not provider:
            continue
        class_types = _class_types(await lookup(provider))
        is_source = _is_source(component, class_types)
        if is_source and CONST_SOURCE_CLASS_TYPE not in class_types:
            class_types = [CONST_SOURCE_CLASS_TYPE, *class_types]
        if not class_types:
            continue

        # Step 2: a source under its own address, anything else under the pipe's
        address = build_address(developer_id, pipe_id, node_id) if is_source else pipe_address
        name = str(component.get('name') or node_id)
        entry = {'nodeId': node_id, 'name': name}
        by_class = interfaces.setdefault(address, {})
        for class_type in class_types:
            by_class.setdefault(class_type, []).append(dict(entry))

    return interfaces


def source_kind(entry: Optional[Mapping[str, Any]]) -> str:
    """
    How work reaches a source, as its service declares it: the ONE rule for a source's kind.

    ``request`` (its work arrives as calls: webhook, chat, dropper, tools, and
    the Pipeline Tool, which an agent calls), ``listener`` (it waits for
    messages of its own: Telegram, Discord) or ``scan`` (it reads on its own
    and finishes). What takes a schedule or a run-now is decided from it
    (``schedule_refusal``).

    Args:
        entry: The catalog entry for the source's provider, or None.

    Returns:
        The declared ``sourceKind``; ``scan`` for an unknown provider, a
        service that declares none, or a value the engine would refuse, so a
        custom source stays schedulable (whether the component is a source at
        all is ``_declares_source``'s answer).
    """
    # Step 1: the service's own declaration, when it is one of the kinds
    if isinstance(entry, Mapping):
        kind = entry.get('sourceKind')
        if kind in SOURCE_KINDS:
            return kind

    # Step 2: anything else reads on its own
    return CONST_DEFAULT_SOURCE_KIND


def _declares_source(component: Mapping[str, Any], entry: Mapping[str, Any]) -> bool:
    """
    Whether anything calls a component of a known provider a source, for what may take a schedule or a run-now.

    Wider than the ``source`` classType word the interface map reads: Azure
    and SharePoint carry no classType at all, and say what they are by their
    ``sourceKind`` and their ``_source`` lanes. The pipeline's own mark
    (``config.mode``) counts in any letter case, as the engine reads it.

    Not whether a run can START from the component. No run can from the
    Pipeline Tool (a filter: an agent's calls enter it), but it declares a
    ``sourceKind``, so ``schedule_refusal`` judges it by that kind and it
    gets the request source's sentence, not "is not a source".

    Args:
        component: One entry of the pipeline's ``components``.
        entry: The catalog entry for its provider.

    Returns:
        True when the service or the pipeline calls it a source.
    """
    if CONST_SOURCE_CLASS_TYPE in _class_types(entry) or entry.get('sourceKind') in SOURCE_KINDS:
        return True
    lanes = entry.get('lanes')
    if isinstance(lanes, Mapping) and '_source' in lanes:
        return True
    config = component.get('config')
    return isinstance(config, Mapping) and str(config.get('mode')).lower() == 'source'


async def schedule_refusal(
    pipeline: Mapping[str, Any],
    source_id: str,
    lookup: CatalogLookup,
    *,
    run_now: bool = False,
    window: Any = None,
) -> Optional[str]:
    """
    Why one source of a pipeline takes no schedule (or no run-now), or None when it takes one.

    The source's kind is its provider's (``source_kind``, through
    ``lookup``): a ``request`` source has nothing to do at fire time, since
    its work arrives as its callers' requests, so it takes neither a
    schedule nor a run-now; a ``listener`` source never finishes by itself,
    so a schedule of it needs a run window (without one the run never ends
    and the overlap guard skips every later firing), while a run-now of it
    runs until it is stopped. A ``scan`` source takes both. A component of
    a known provider that nothing calls a source (``_declares_source``)
    takes neither. A source the pipeline does not contain, or
    whose provider the catalog does not know, is a ``scan``.

    Args:
        pipeline: The deployed artifact (its ``components`` are read).
        source_id: The source component's id.
        lookup: One async catalog lookup, provider -> entry.
        run_now: True for a run-now, False for a schedule (set, resumed or fired).
        window: The schedule's run window in seconds (its ``ttl``); None or 0
            for none. Read for a schedule only.

    Returns:
        The refusal, naming the source, or None.
    """
    # Step 1: the source component, and the kind its provider declares
    component = next(
        (c for c in pipeline.get('components') or [] if isinstance(c, Mapping) and c.get('id') == source_id),
        None,
    )
    provider = str(component.get('provider') or '') if component is not None else ''
    entry = await lookup(provider) if provider else None
    kind = source_kind(entry)
    name = str(component.get('name') or source_id) if component is not None else str(source_id)

    # Step 2: a node the catalog knows and nothing calls a source takes neither
    if component is not None and isinstance(entry, Mapping) and not _declares_source(component, entry):
        return f'"{name}" is not a source: only a source takes a schedule or a run-now'

    # Step 3: a request source's callers start it; nothing runs at fire time
    if kind == 'request':
        return f'"{name}" is a request source: its callers start it, so it takes no schedule or run-now'

    # Step 4: a listener's schedule ends only when its window closes
    if kind == 'listener' and not run_now and not window:
        return f'"{name}" is a listener source: it runs until its run window closes, so its schedule needs a run window'
    return None


def _source_entry(entry: Optional[Mapping[str, Any]], class_types: List[str]) -> str:
    """
    How a request reaches a source: by tool call, or as data.

    A source that hosts tools (its service declares a ``tool`` invoke
    channel, as the Tools endpoint does) or is itself a tool (``tool`` in
    its classTypes, as the Pipeline Tool is) is entered by tool calls.

    Args:
        entry: The catalog entry for the source's provider, or None.
        class_types: The component's catalog classTypes.

    Returns:
        ``tool`` or ``data``.
    """
    if CONST_TOOL_CLASS_TYPE in class_types:
        return 'tool'
    if isinstance(entry, Mapping):
        invoke = entry.get('invoke')
        if isinstance(invoke, Mapping) and CONST_TOOL_CLASS_TYPE in invoke:
            return 'tool'
    return 'data'


def takes_data(entry: Optional[Mapping[str, Any]]) -> bool:
    """
    Whether a source its caller sends data to (an upload, a ``send``) is what its service declares.

    It must be a ``request`` source (``source_kind``: a listener or a scan
    drives itself and takes no caller's data) entered as data
    (``_source_entry``: a source entered by tool calls, as the Tools endpoint
    and the Pipeline Tool are, transfers none).

    Args:
        entry: The catalog entry for the source's provider, or None.

    Returns:
        True when callers can send the source data; False for an unknown provider.
    """
    return source_kind(entry) == 'request' and _source_entry(entry, _class_types(entry)) == 'data'


def _source_lanes(entry: Optional[Mapping[str, Any]]) -> List[str]:
    """
    The lanes a source's service declares on ``_source``, in its order.

    Args:
        entry: The catalog entry for the source's provider, or None.

    Returns:
        The lane names; empty for an unknown provider or a service that
        declares none.
    """
    if not isinstance(entry, Mapping):
        return []
    lanes = entry.get('lanes')
    if not isinstance(lanes, Mapping):
        return []
    declared = lanes.get('_source')
    if not isinstance(declared, (list, tuple)):
        return []
    return [lane for lane in declared if isinstance(lane, str) and lane]


async def _store_components(components: Any, lookup: CatalogLookup) -> List[Mapping[str, Any]]:
    """
    The components of a pipeline that are stores: ``store`` is among their catalog classTypes.

    Args:
        components: The pipeline's ``components`` list.
        lookup: One async catalog lookup, provider -> entry.

    Returns:
        Those with an id and a provider, in the pipeline's order.
    """
    stores: List[Mapping[str, Any]] = []
    for component in components:
        if not isinstance(component, Mapping) or not component.get('id') or not component.get('provider'):
            continue
        if CONST_STORE_CLASS_TYPE in _class_types(await lookup(str(component['provider']))):
            stores.append(component)
    return stores


def _stores_reached(
    pipeline: Mapping[str, Any], source_id: str, stores: List[Mapping[str, Any]]
) -> Optional[List[Dict[str, Any]]]:
    """
    The stores that the data sent to one source arrives at, and the lanes it arrives on.

    The engine's own walk (``component_checks.reached_ids``) over the data
    connections alone, on any lane. That walk also takes in every node a
    member invokes over a control connection, since a start builds those
    too. A control connection is a call, with arguments of its own: nothing
    the source is sent goes along it, so a store that is only an agent's
    tool is not reached. The walk is therefore given the pipeline without
    its control connections. The lanes are the store's own inputs, so a
    source that adds to a store (``documents``) is told from one that only
    searches it (``questions``).

    Args:
        pipeline: The pipeline spec; left as it is.
        source_id: The source component's id.
        stores: The pipeline's stores (``_store_components``).

    Returns:
        ``[{nodeId, lanes}]`` in the pipeline's order, each lane once in the
        store's order; or None when the wiring could not be followed (no
        engine in this process, or a pipeline the engine refuses), which is
        not the same as reaching none.
    """
    # Step 1: with no store to look for there is nothing to walk
    if not stores:
        return []

    # Step 2: the engine's walk, over the data connections alone. It always holds the source it starts from, so a
    # set without it is the answer for a pipeline the walk refused
    from .component_checks import reached_ids

    data_only = [
        {key: value for key, value in component.items() if key != 'control'}
        if isinstance(component, Mapping)
        else component
        for component in pipeline.get('components') or []
    ]
    reached = reached_ids({**pipeline, 'components': data_only}, [source_id])
    if not reached or source_id not in reached:
        return None

    # Step 3: the lanes on which each reached store is fed by a reached component
    found: List[Dict[str, Any]] = []
    for store in stores:
        if store['id'] not in reached:
            continue
        inputs = [edge for edge in store.get('input') or [] if isinstance(edge, Mapping)]
        lanes = [str(edge.get('lane') or '') for edge in inputs if edge.get('from') in reached]
        found.append({'nodeId': str(store['id']), 'lanes': list(dict.fromkeys(lanes))})
    return found


async def pipe_sources(
    pipeline: Mapping[str, Any],
    developer_id: str,
    pipe_id: str,
    lookup: CatalogLookup,
) -> SourceMap:
    """
    What each source of one pipeline spec is, from its provider's declaration, and the stores it reaches.

    The same components ``pipe_interfaces`` puts under their own address,
    by the same rule (the catalog's ``source`` classType, or the spec's
    ``mode: Source``), keyed by that same address.

    Args:
        pipeline: The pipeline spec: its ``components`` list is read,
            nothing else.
        developer_id: The namespace segment of the pipe's address.
        pipe_id: The pipe's short id.
        lookup: One async catalog lookup, provider -> entry.

    Returns:
        ``{address: {nodeId, name, title, kind, entry, lanes, stores?}}`` in
        the order the components appear in the spec. ``title`` is the service's
        title, else the display name; a source whose provider the catalog
        does not know is a ``scan`` entered by ``data`` with no lanes.
        ``stores`` is ``[{nodeId, lanes}]`` (``_stores_reached``), absent when
        the wiring could not be followed.
    """
    sources: SourceMap = {}
    components = pipeline.get('components') or []
    stores = await _store_components(components, lookup)

    for component in components:
        # Step 1: only addressable source components
        if not isinstance(component, Mapping):
            continue
        node_id = str(component.get('id') or '')
        provider = str(component.get('provider') or '')
        if not node_id or not provider:
            continue
        entry = await lookup(provider)
        class_types = _class_types(entry)
        if not _is_source(component, class_types):
            continue

        # Step 2: what its service declares about it
        name = str(component.get('name') or node_id)
        title = entry.get('title') if isinstance(entry, Mapping) else None
        address = build_address(developer_id, pipe_id, node_id)
        sources[address] = {
            'nodeId': node_id,
            'name': name,
            'title': title if isinstance(title, str) and title else name,
            'kind': source_kind(entry),
            'entry': _source_entry(entry, class_types),
            'lanes': _source_lanes(entry),
        }

        # Step 3: the stores its data arrives at; left out when that is not known, never reported as none
        reached = _stores_reached(pipeline, node_id, stores)
        if reached is not None:
            sources[address]['stores'] = reached

    return sources
