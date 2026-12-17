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
The service catalogue a client reads: the list of the nodes a caller is served, and one node.

Two questions, and no other:

  the list — every node the rail serves the caller, as SUMMARIES, built from
            the publish rows alone (``node_deploy.list_nodes``: each row
            carries its version's summary). No definition is read. Returned
            by ``rrext_services`` with no argument as::

                {
                  "services": { "<name>": { ..., "icon": "3" }, ... },
                  "icons":    { "3": "<svg .../>", ... },
                  "version":  N
                }

            Each summary holds the node's display fields, and ``credentials``
            (its credential type, label and scopes) or ``secrets`` (each
            setting flagged secret, by path). Every summary also carries
            ``sha256``, the digest of the node version the caller is served,
            so a client that keeps definitions asks again only for nodes
            whose digest changed: a rail node's is its row's
            ``content_digest``, computed at publish; an engine's own node has
            no row, and its digest is of its full entry as ``get_service``
            answers it, computed once per process.
            Many nodes share an icon, so each distinct SVG is stored once in
            ``icons`` and referenced by an opaque id keyed by CONTENT; ids
            hold within one answer only.
  one node — the node's full entry (configuration schema included), for the
            caller, as the rail serves it (``node_store.resolve``): read and
            expanded once per version (``node_store.expanded``). Returned by
            ``rrext_services`` with ``service`` (:func:`get_served`), with
            ``sha256`` beside it: the digest of the version this answer is,
            which a node published between the list and this request makes
            newer than the list's. It describes the answer and is not part of
            the entry: the entry the server keeps is never changed, and a
            lookup (:func:`get_service`) gets the entry alone. It carries no
            icon: the client has it from the list.

A server started ``--nodes=<folder>`` has that folder's nodes in its engine:
such a node is the engine's own, listed and answered from the engine, and it
wins over a rail node of the same name. The engine resolves each of its
definitions' ``icon`` to the icon file's absolute path; the SVG text is read
into the icon table and the path never reaches a client.
"""

import asyncio
import contextlib
import functools
import hashlib
import json
from typing import Any, Awaitable, Callable, Dict, Optional, Tuple

from rocketlib import PROTOCOL_CAPS, debug, getServiceDefinition, getServiceDefinitions, warning

from ai.common.node_summary import as_dict, summary_of
from ai.common.utils import decode_data_url

from . import node_store

# The engine's own nodes (a server started --nodes=<folder>): (lower-case name -> full entry with no icon,
# name -> summary with its icon SVG under 'iconSvg' and its entry's digest under 'sha256', the engine's version).
# The engine's registered services never change in a process, so they are read once, at the first call that
# needs them
_engine_listing: Optional[Tuple[Dict[str, Dict[str, Any]], Dict[str, Dict[str, Any]], Any]] = None
_engine_lock = asyncio.Lock()


def _read_icon(icon_path: Any) -> Optional[str]:
    """
    Read one icon file's SVG text, tolerating every failure.

    Args:
        icon_path: Absolute path from the engine's resolved ``icon`` field, or a data: URL.

    Returns:
        The SVG text, or None when the path is unset/unreadable — a missing
        icon must never break the catalogue (clients fall back to their
        built-in unknown icon). utf-8-sig strips a BOM if an icon file
        carries one.
    """
    if not icon_path or not isinstance(icon_path, str):
        return None
    if icon_path.startswith('data:'):
        with contextlib.suppress(ValueError):
            return decode_data_url(icon_path)[0].decode('utf-8-sig')
        return None
    try:
        with open(icon_path, 'r', encoding='utf-8-sig') as fh:
            return fh.read()
    except (OSError, UnicodeDecodeError) as exc:
        # A file that is not UTF-8 text is no icon either: the node is listed with the fallback icon
        warning(f'Service icon unreadable: {icon_path} ({exc})')
        return None


def _internal(summary: Dict[str, Any]) -> bool:
    """Whether a node is internal: a pipeline names it, and the list a client gets leaves it out."""
    capabilities = summary.get('capabilities')
    return isinstance(capabilities, int) and bool(capabilities & PROTOCOL_CAPS.INTERNAL)


def _entry_digest(entry: Dict[str, Any]) -> str:
    """
    The digest of an engine's own node: SHA-256 of its full entry as ``get_service`` answers it.

    An engine's own node has no publish row to carry a digest, so one is computed from what a client would
    fetch: the same entry gives the same digest in every process, and an edited definition gives another.

    Args:
        entry: The node's full entry, without its icon.

    Returns:
        The hex digest of the entry serialised canonically (sorted keys, no whitespace, UTF-8).
    """
    canonical = json.dumps(entry, sort_keys=True, separators=(',', ':'), ensure_ascii=False, default=str)
    return hashlib.sha256(canonical.encode('utf-8')).hexdigest()


def _read_engine_listing() -> Tuple[Dict[str, Dict[str, Any]], Dict[str, Dict[str, Any]], Any]:
    """
    The engine's own nodes, its internal ones included: their full entries, their summaries, and the engine's version.

    A blocking read: every icon file is read once, and every entry's digest is computed once.

    Returns:
        ``(lower-case name -> full entry with no icon, name -> summary with 'iconSvg' and 'sha256', version)``.
    """
    listed = as_dict(getServiceDefinitions([], True))
    entries: Dict[str, Dict[str, Any]] = {}
    summaries: Dict[str, Dict[str, Any]] = {}
    svg_by_path: Dict[Any, Optional[str]] = {}
    for name, entry in (listed.get('services') or {}).items():
        if not isinstance(entry, dict):
            continue
        icon_path = entry.get('icon')
        if icon_path not in svg_by_path:
            svg_by_path[icon_path] = _read_icon(icon_path)
        full = _entry_without_icon(entry)
        entries[str(name).lower()] = full
        summaries[str(name)] = {**summary_of(entry, svg_by_path[icon_path]), 'sha256': _entry_digest(full)}
    return entries, summaries, listed.get('version')


async def _engine_own() -> Tuple[Dict[str, Dict[str, Any]], Dict[str, Dict[str, Any]], Any]:
    """The engine's own nodes, read once per process (``_read_engine_listing``)."""
    global _engine_listing
    if _engine_listing is None:
        async with _engine_lock:
            if _engine_listing is None:
                _engine_listing = await asyncio.to_thread(_read_engine_listing)
    return _engine_listing


async def get_summary(account_info: Any) -> Dict[str, Any]:
    """
    The list of the nodes the caller is served: ``{'services': {...}, 'icons': {...}, 'version'}``.

    Built from the rail's rows alone (``node_deploy.list_nodes``), with the engine's own nodes added; an
    engine's node wins over a rail node of the same name. Every summary carries an ``icon`` id into the
    deduplicated ``icons`` table in place of its SVG; the configuration schema is served by
    :func:`get_service`. Every summary carries a ``sha256``: a rail node's is its row's, an engine's own
    node's is the digest of its full entry (``_entry_digest``), and an engine's node that wins over a rail
    node of the same name carries the engine's. The internal nodes are left out.

    Args:
        account_info: The caller, or None for no caller (the platform's public nodes).

    Returns:
        The list.
    """
    from ai.account.node_deploy import list_nodes

    _, engine_summaries, version = await _engine_own()
    summaries: Dict[str, Dict[str, Any]] = {}
    # provider -> the digest of the version its row serves the caller. Added here, not to the stored summary:
    # the row already holds it. An engine's own node carries its own digest in its summary, so a rail node it
    # wins over loses the row's
    digests: Dict[str, str] = {}
    for provider, node in (await list_nodes(account_info)).items():
        summary = node.get('summary')
        if isinstance(summary, dict) and not _internal(summary):
            summaries[provider] = summary
            digest = node.get('sha256')
            if isinstance(digest, str) and digest:
                digests[provider] = digest
    for name, summary in engine_summaries.items():
        summaries.pop(name.lower(), None)
        digests.pop(name.lower(), None)
        if not _internal(summary):
            summaries[name] = summary

    services: Dict[str, Any] = {}
    icons: Dict[str, str] = {}  # icon id -> SVG text
    id_by_content: Dict[str, str] = {}  # SVG text -> icon id (content dedup)
    for name, summary in summaries.items():
        brief = {key: value for key, value in summary.items() if key != 'iconSvg'}
        svg = summary.get('iconSvg')
        if isinstance(svg, str) and svg:
            icon_id = id_by_content.get(svg)
            if icon_id is None:
                icon_id = str(len(icons))
                id_by_content[svg] = icon_id
                icons[icon_id] = svg
            brief['icon'] = icon_id
        if name in digests:
            brief['sha256'] = digests[name]
        services[name] = brief
    debug(f'Service list: {len(services)} services, {len(icons)} distinct icons')
    return {'services': services, 'icons': icons, 'version': version}


def _entry_without_icon(entry: Any) -> Optional[Dict[str, Any]]:
    """A full entry as a client gets it: everything but its icon (a server path, or the inline SVG)."""
    if not isinstance(entry, dict):
        return None
    return {key: value for key, value in entry.items() if key != 'icon'}


async def entry_in(name: str, nodes: Dict[str, Dict[str, Any]]) -> Optional[Dict[str, Any]]:
    """
    One node's full entry: the engine's when the engine has the node, else the one of nodes already resolved.

    Args:
        name: The node's provider.
        nodes: Resolved nodes (``node_store.resolve``), provider -> node.

    Returns:
        The full entry with no icon, or None when neither has the node.
    """
    from ai.account.node_deploy import pipeline_node_name

    # A platform node's rail id (`rocketride.<type>`) names its type
    name = str(pipeline_node_name(name))
    if getServiceDefinition(name) is not None:
        entries, _, _ = await _engine_own()
        return entries.get(name.lower())
    node = (nodes or {}).get(name.lower())
    return _entry_without_icon(node.get('entry')) if isinstance(node, dict) else None


async def get_service(name: str, account_info: Any) -> Optional[Dict[str, Any]]:
    """
    One node's full entry (configuration schema included), for the caller.

    Args:
        name: The node's provider (``ocr``, ``acme.my_node``).
        account_info: The caller, or None for no caller (the platform's public nodes).

    Returns:
        The full entry with no icon: the engine's when the engine has the node, else the rail's version the
        caller is served. None when the node is unknown or not served to the caller (a definition the
        engine refuses is logged).
    """
    entry, _ = await _served(name, account_info)
    return entry


async def get_served(name: str, account_info: Any) -> Optional[Dict[str, Any]]:
    """
    The single-node answer of ``rrext_services``: one node's full entry with the digest of the version it is.

    The digest rides beside the entry as ``sha256``. The list's digest can be older: a node published between
    the list and this request is answered at its new version, and a client that keeps definitions records the
    digest of what it was actually given. The entry is a copy; the one kept (``_engine_listing``,
    ``node_store``'s expansions) is never changed, and its own digest is computed without this key.

    Args:
        name: The node's provider (``ocr``, ``acme.my_node``).
        account_info: The caller, or None for no caller (the platform's public nodes).

    Returns:
        As :func:`get_service`, with ``sha256`` added when the version has a digest; None when the node is
        unknown or not served to the caller.
    """
    entry, digest = await _served(name, account_info)
    if entry is None or not digest:
        return entry
    return {**entry, 'sha256': digest}


async def _served(name: str, account_info: Any) -> Tuple[Optional[Dict[str, Any]], Optional[str]]:
    """
    One node's full entry for the caller, and the digest of the version it is.

    Args:
        name: The node's provider.
        account_info: The caller, or None for no caller.

    Returns:
        ``(entry, digest)``: the engine's entry and the digest its listing computed when the engine has the
        node, else the rail's version the caller is served and its row's digest. ``(None, None)`` for a node
        unknown or not served to the caller.
    """
    from ai.account.node_deploy import pipeline_node_name

    if not isinstance(name, str) or not name:
        return None, None
    provider = str(pipeline_node_name(name))
    if getServiceDefinition(provider) is not None:
        _, summaries, _ = await _engine_own()
        key = provider.lower()
        digest = next((summary.get('sha256') for listed, summary in summaries.items() if listed.lower() == key), None)
        return await entry_in(name, {}), digest
    nodes = await node_store.resolve(account_info, {'component': {'provider': name}}, strict=False)
    node = nodes.get(provider.lower())
    digest = node.get('sha256') if isinstance(node, dict) else None
    return await entry_in(name, nodes), digest if isinstance(digest, str) and digest else None


def lookup_for(account_info: Any) -> Callable[[str], Awaitable[Optional[Dict[str, Any]]]]:
    """The async catalogue lookup a caller's interfaces and schedule checks take: provider -> full entry."""
    return functools.partial(get_service, account_info=account_info)


def lookup_in(nodes: Dict[str, Dict[str, Any]]) -> Callable[[str], Awaitable[Optional[Dict[str, Any]]]]:
    """The async catalogue lookup over nodes already resolved (a control's own): provider -> full entry."""
    return functools.partial(entry_in, nodes=nodes)
