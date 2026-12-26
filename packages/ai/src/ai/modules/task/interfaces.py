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
# ``stores`` is the one fact read from the wiring: the store nodes (catalog
# classType ``store``) its data is wired to. A file sent to a source that is
# wired to none completes like any other, with no error to show, so a front
# end that offers an upload has to know before (``_stores_reached``). It is
# wiring and no promise: a store can take its input and write nothing, and a
# node can pass on what its declared lanes do not say.
# The same kind decides what takes a schedule or a run-now
# (``schedule_refusal``): never a request source, a listener's schedule only
# with a run window, and never a component that is no source at all.
#
# PERMISSION. ``pipe_permission`` answers the most a pipeline can do: the
# most permissive ``permission`` among its nodes (``read`` < ``write`` <
# ``destructive``), each the most its node can do with any settings. A node
# that declares none, one the catalog does not know or does not serve the
# caller, and a node a user published count as ``destructive``: nothing runs
# unasked by mistake, and a publisher cannot mark a deleting node read.
#
# PURE MODULE: the catalog lookup is injected so the derivation is testable
# without a server and reusable from any door. The wiring is followed here,
# by the lanes the catalog declares for each service, with no engine.
# =============================================================================

from typing import Any, Awaitable, Callable, Dict, List, Mapping, Optional, Set, Tuple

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

#: The lane under which a service declares what comes out of it as a source.
CONST_SOURCE_LANE = '_source'

#: The ways work reaches a source, as a service declares them.
SOURCE_KINDS = ('request', 'listener', 'scan')

#: The kind of a source whose service declares none (it reads on its own).
CONST_DEFAULT_SOURCE_KIND = 'scan'

#: What a node can do, least to most permissive: a pipeline takes the most of its nodes'.
PERMISSIONS = ('read', 'write', 'destructive')

#: The permission of a node that declares none, is unknown, or was published by a user.
CONST_UNDECLARED_PERMISSION = 'destructive'

#: The provider of a canvas note: the canvas saves a note as a component, and it runs nothing.
CONST_NOTE_PROVIDER = 'annotation'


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
    if isinstance(lanes, Mapping) and CONST_SOURCE_LANE in lanes:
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
    declared = lanes.get(CONST_SOURCE_LANE)
    if not isinstance(declared, (list, tuple)):
        return []
    return [lane for lane in declared if isinstance(lane, str) and lane]


def _wiring_of(components: Any) -> Optional[Dict[str, List[Tuple[str, str]]]]:
    """
    The data connections of a pipeline, by the component they leave.

    Args:
        components: The pipeline's ``components`` list.

    Returns:
        ``{from: [(lane, to), ...]}``; None when two components have one id,
        since a connection then does not say which of them it means.
    """
    wiring: Dict[str, List[Tuple[str, str]]] = {}
    ids: Set[str] = set()
    for component in components:
        node_id = component.get('id') if isinstance(component, Mapping) else None
        if not node_id:
            continue
        if str(node_id) in ids:
            return None
        ids.add(str(node_id))
        for edge in component.get('input') or []:
            if isinstance(edge, Mapping) and edge.get('from'):
                wiring.setdefault(str(edge['from']), []).append((str(edge.get('lane') or ''), str(node_id)))
    return wiring


def _stores_reached(
    source_id: str,
    wiring: Mapping[str, List[Tuple[str, str]]],
    entries: Mapping[str, Optional[Mapping[str, Any]]],
) -> Optional[List[Dict[str, Any]]]:
    """
    The store nodes the data of one source is wired to, and the lanes it arrives on.

    Follows lanes, not nodes. A service's ``lanes`` say what comes out for
    each lane that goes in, so what enters a shared node on ``documents``
    does not leave it on ``questions``, and two sources that share a node are
    told apart. (The engine's walk, ``component_checks.reached_ids``, answers
    another question: which nodes a start builds.) Control connections are
    not followed: they are calls, with arguments of their own, and nothing
    the source is sent goes along one.

    Where the catalog does not say what a node on the way does with the data,
    the answer is not known, and it is never given in part: a node of an
    unknown provider may be a store, or feed one. What it does say is taken
    at its word: a node that sends on data its lanes do not declare (``prompt``
    makes a question of ``text``, declared as ``[]``) hides what is behind it,
    so an empty answer means none by the declared lanes.

    Args:
        source_id: The source component's id.
        wiring: The pipeline's data connections (``_wiring_of``).
        entries: Each component's catalog entry by id, in the pipeline's
            order; None for a provider the catalog does not know.

    Returns:
        ``[{nodeId, lanes}]`` in the pipeline's order, the lanes in the order
        the store declares them; None when it is not known.
    """
    arrived: Dict[str, Set[str]] = {}
    pending = [(source_id, CONST_SOURCE_LANE)]
    seen = set(pending)
    while pending:
        node_id, lane = pending.pop()
        edges = wiring.get(node_id, [])
        entry = entries.get(node_id)
        declared = entry.get('lanes') if isinstance(entry, Mapping) else None
        declared = declared if isinstance(declared, Mapping) else {}
        if lane not in declared:
            # A source without connections sends its data nowhere, whatever it is; any other node took it in already
            if lane == CONST_SOURCE_LANE and not edges:
                continue
            return None
        if lane != CONST_SOURCE_LANE:
            arrived.setdefault(node_id, set()).add(lane)
        leaves_on = {out for outs in declared.values() for out in outs or []}
        for out, target in edges:
            if out not in leaves_on:
                return None
            if out in (declared[lane] or []) and (target, out) not in seen:
                seen.add((target, out))
                pending.append((target, out))
    return [
        {'nodeId': node_id, 'lanes': [lane for lane in entry['lanes'] if lane in arrived[node_id]]}
        for node_id, entry in entries.items()
        if node_id in arrived and entry and CONST_STORE_CLASS_TYPE in _class_types(entry)
    ]


async def pipe_sources(
    pipeline: Mapping[str, Any],
    developer_id: str,
    pipe_id: str,
    lookup: CatalogLookup,
) -> SourceMap:
    """
    What each source of one pipeline spec is, from its provider's declaration, and the stores it is wired to.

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
        it is not known.
    """
    sources: SourceMap = {}
    components = pipeline.get('components') or []
    wiring = _wiring_of(components)
    entries = {
        str(component['id']): await lookup(str(component.get('provider') or ''))
        for component in components
        if isinstance(component, Mapping) and component.get('id')
    }

    for component in components:
        # Step 1: only addressable source components
        if not isinstance(component, Mapping):
            continue
        node_id = str(component.get('id') or '')
        provider = str(component.get('provider') or '')
        if not node_id or not provider:
            continue
        entry = entries[node_id]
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

        # Step 3: the stores its data is wired to; left out when that is not known, never reported as none
        reached = None if wiring is None else _stores_reached(node_id, wiring, entries)
        if reached is not None:
            sources[address]['stores'] = reached

    return sources


def node_permission(provider: str, entry: Optional[Mapping[str, Any]]) -> str:
    """
    The most one node can do with any settings, as its service declares it.

    Args:
        provider: The component's ``provider``.
        entry: The catalog entry for the provider, or None when unknown or not served to the caller.

    Returns:
        The declared ``permission``; ``destructive`` for a node outside
        ``PLATFORM_NAMESPACE`` (a user-published or bare-named node), an unknown
        provider, a service that declares none, or a value the engine would
        refuse.
    """
    from ai.account.node_deploy import PLATFORM_NAMESPACE

    # Step 1: a published node's own mark is its author's word, never trusted;
    # every shipped node carries the full rocketride.<name> provider (#4484)
    namespace, sep, _ = str(provider).partition('.')
    if not sep or namespace != PLATFORM_NAMESPACE:
        return CONST_UNDECLARED_PERMISSION

    # Step 2: the service's own declaration, when it is one of the values
    if isinstance(entry, Mapping):
        permission = entry.get('permission')
        if permission in PERMISSIONS:
            return permission
    return CONST_UNDECLARED_PERMISSION


async def pipe_permission(pipeline: Mapping[str, Any], lookup: CatalogLookup) -> str:
    """
    The most one pipeline spec can do: the most permissive of its nodes' permissions.

    Args:
        pipeline: The pipeline spec: its ``components`` list is read, nothing else.
        lookup: One async catalog lookup, provider -> entry.

    Returns:
        ``read``, ``write`` or ``destructive`` (:func:`node_permission` per component). A canvas note
        the catalog does not know is left out; a component without a provider counts as an unknown node,
        and a spec with no other components as ``destructive``.
    """
    permissions: List[str] = []
    for component in pipeline.get('components') or []:
        provider = str(component.get('provider') or '') if isinstance(component, Mapping) else ''
        entry = await lookup(provider) if provider else None
        if entry is None and provider == CONST_NOTE_PROVIDER:
            continue
        permissions.append(node_permission(provider, entry))
    return max(permissions, key=PERMISSIONS.index, default=CONST_UNDECLARED_PERMISSION)
