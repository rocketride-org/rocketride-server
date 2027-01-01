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
A node's summary and its credential declaration, as a node version's rail row holds them.

The list of the nodes a caller is served is built from the rows alone: each
version's ``metadata.node.summary`` is what the catalogue shows of the node
(its display fields, its icon, what it needs to connect). The credential types
are settled from the rows alone too: each version's
``metadata.node.declaration`` is the least of its definition the engine
settles the type it declares from. Both are computed when the version is
seeded or uploaded (``seed_nodes``, ``cmd_deploy``), from the definition as
the engine expands it.
"""

import copy
import random
from collections import OrderedDict
from typing import Any, Dict, Generic, List, Optional, Tuple, TypeVar

# The display fields that form a node's summary in the catalogue; everything
# else in a definition is configuration schema, served only for one node.
SUMMARY_FIELDS = (
    'title',
    'protocol',
    'prefix',
    'plans',
    'capabilities',
    'classType',
    'actions',
    'description',
    'lanes',
    'input',
    'invoke',
    'tile',
    'documentation',
    'sourceKind',
    # The most the node can do with any settings: read, write or destructive
    'permission',
)

#: The members of a resolved credentials block a summary keeps: the type, its name for people, the node's scopes,
#: the ``when`` under which the block applies and the credential modes the node takes (``credentialModes``)
_CREDENTIAL_SUMMARY_KEYS = ('type', 'label', 'scopes', 'when', 'credentialModes')

#: The members of a credentials block the server reads and the engine does not resolve: a client receives them
#: as the definition authors them (:func:`with_when`)
_AUTHORED_KEYS = ('when', 'credentialModes')

#: The members of a credentials block that declare its connection's form, as the engine reads them
FORM_KEYS = ('label', 'description', 'properties')


def secret_fields(properties: Any) -> List[Dict[str, Any]]:
    """
    Every property flagged ``"secret": true``, however deeply it is nested, by where it is written.

    A secret can sit inside an object-form enum's branch (one auth mode needs a
    token, another does not), inside a group, or be the item of an array. A
    leaf is named by the ``path`` the engine stamps on it, else its bare name;
    a leaf without a string name (or with a path that is not text) is left
    out. A secret read inside an array's item is never required: the node
    reads it in each row.

    Args:
        properties: The resolved ``properties`` list of a node's schema.

    Returns:
        ``[{path, title, required}, ...]`` in the order the walk finds them.
    """
    found: List[Dict[str, Any]] = []
    _walk(properties, found, False)
    return found


def _walk(properties: Any, out: List[Dict[str, Any]], in_item: bool) -> None:
    """Collect the secret leaves of ``properties`` into ``out``; ``in_item`` while walking an array's item."""
    if not isinstance(properties, list):
        return
    for prop in properties:
        if not isinstance(prop, dict):
            continue
        name = prop.get('name')
        path = prop.get('path')
        title = prop.get('title')
        well_typed = isinstance(name, str) and bool(name) and (path is None or isinstance(path, str))
        if prop.get('secret') is True and well_typed:
            out.append(
                {
                    'path': path or name,
                    'title': title if isinstance(title, str) and title else name,
                    'required': bool(prop.get('required', True)) and not in_item,
                }
            )
        # An object-form enum keys its branches by value; each branch may have properties of its own
        branches = prop.get('enum')
        if isinstance(branches, dict):
            for branch in branches.values():
                if isinstance(branch, dict):
                    _walk(branch.get('properties'), out, in_item)
        _walk(prop.get('properties'), out, in_item)
        item = prop.get('item')
        if isinstance(item, dict):
            _walk([item], out, True)


def summary_of(entry: Dict[str, Any], icon_svg: Optional[str]) -> Dict[str, Any]:
    """
    A node's summary, from the entry the engine lists for its definition.

    Args:
        entry: One engine-resolved entry (what ``getServiceDefinitions([definition], True)`` lists for it).
        icon_svg: The node's icon as SVG text, or None for a node with none.

    Returns:
        The ``SUMMARY_FIELDS`` the entry has; ``iconSvg`` when there is an icon; ``credentials``
        (``type``, ``label``, ``scopes``, ``when``, each the block has) when the entry has a resolved
        credentials block, otherwise ``secrets`` (:func:`secret_fields`) when the node has any.
    """
    summary: Dict[str, Any] = {key: copy.deepcopy(entry[key]) for key in SUMMARY_FIELDS if key in entry}
    if icon_svg:
        summary['iconSvg'] = icon_svg
    block = entry.get('credentials')
    if isinstance(block, dict):
        summary['credentials'] = {key: copy.deepcopy(block[key]) for key in _CREDENTIAL_SUMMARY_KEYS if key in block}
    else:
        secrets = secret_fields(entry.get('properties'))
        if secrets:
            summary['secrets'] = secrets
    return summary


def declaration_of(definition: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    """
    The least of an authored definition the engine settles the credential type it declares from.

    The engine resolves a declared form from the credentials block, the
    definition's own ``propertyDefinitions`` over the shared ones, and its
    ``title`` (a form with no label takes it); a definition is parsed only
    when it has ``properties`` (an empty list here); ``capabilities`` decide
    whether it is parsed at all (a debug-only node is not, in a release
    engine), so they ride along as authored.

    Args:
        definition: The definition as authored.

    Returns:
        ``{protocol, title, properties: [], propertyDefinitions, capabilities, credentials}`` (the optional
        members only when the definition has them); None for a definition whose credentials block declares
        no form (none at all, or one that references a type another node declares).
    """
    block = definition.get('credentials')
    if not isinstance(block, dict) or not any(key in block for key in FORM_KEYS):
        return None
    declaration: Dict[str, Any] = {'protocol': definition.get('protocol'), 'properties': []}
    for key in ('title', 'propertyDefinitions', 'capabilities'):
        if key in definition:
            declaration[key] = copy.deepcopy(definition[key])
    declaration['credentials'] = copy.deepcopy(block)
    return declaration


def provider_of(definition: Dict[str, Any]) -> str:
    """The provider a definition declares (its protocol's logical type), in lower case."""
    return str(definition.get('protocol') or '').split(':')[0].lower()


def as_dict(listed: Any) -> Dict[str, Any]:
    """A ``getServiceDefinitions`` answer as plain dicts."""
    if listed is None:
        return {}
    if isinstance(listed, dict):
        return listed
    from rocketlib import IJson

    return IJson.toDict(listed)


def engine_entry(definition: Dict[str, Any]) -> Dict[str, Any]:
    """
    The entry the engine lists for one authored definition, passed as its one custom service.

    An engine that has the definition's provider itself (one started ``--nodes=<folder>``, or a tool's
    engine that loaded its installed nodes) refuses a custom service of a registered type: its own entry
    for the provider is the one listed then, as the server serves that node from the engine. A blocking
    engine call: an async caller runs it in a worker thread.

    Args:
        definition: The definition as authored; its ``icon``, if any, a data: URL (a definition passed as
            JSON has no folder to resolve a file name against).

    Returns:
        The resolved entry: the display fields, the expanded ``properties``, ``params``, ``capabilities``
        and the resolved ``credentials`` block, with the ``when`` of the definition it lists
        (:func:`with_when`).

    Raises:
        Exception: The engine refuses the definition; the message is the engine's.
        NotOffered: The engine took the definition and lists no service for it: a node this engine does
            not offer (a release engine leaves out a definition whose capabilities name ``debug``).
    """
    from rocketlib import getServiceDefinition, getServiceDefinitions

    provider = provider_of(definition)
    own = getServiceDefinition(provider)
    custom = [] if own is not None else [definition]
    services = as_dict(getServiceDefinitions(custom, True)).get('services') or {}
    for name, entry in services.items():
        if str(name).lower() == provider and isinstance(entry, dict):
            return with_when(entry, as_dict(own) if own is not None else definition)
    raise NotOffered(f'the engine lists no service {provider!r} for the definition')


def with_when(entry: Dict[str, Any], definition: Any) -> Dict[str, Any]:
    """
    An engine-resolved entry whose ``credentials`` block carries the ``when`` and the ``credentialModes`` its definition authors.

    The engine resolves a node's credentials block to its type, the type's
    form and the node's scopes; the block's ``when`` (the root settings under
    which the node takes a connection) and its ``credentialModes`` (the
    credential modes of the type the node takes a connection in) are the
    server's to read. A client decides from them whether a node needs a
    connection, and which connections it can pick, without a round trip, so
    every entry and summary a client receives carries them.

    Args:
        entry: The entry the engine lists for the definition.
        definition: The definition as authored.

    Returns:
        The entry with ``credentials.when`` and ``credentials.credentialModes`` added, each when both have a
        credentials block and the authored one has it; otherwise the entry as it is. The entry given is not
        changed.
    """
    block = definition.get('credentials') if isinstance(definition, dict) else None
    resolved = entry.get('credentials')
    if not isinstance(block, dict) or not isinstance(resolved, dict):
        return entry
    authored = {key: copy.deepcopy(block[key]) for key in _AUTHORED_KEYS if key in block}
    if not authored:
        return entry
    return {**entry, 'credentials': {**resolved, **authored}}


def entry_of(definition: Dict[str, Any]) -> Dict[str, Any]:
    """The entry the engine lists for an authored definition, its icon left out (:func:`engine_entry`)."""
    return engine_entry({key: value for key, value in definition.items() if key != 'icon'})


def refuse_bad_credentials(definition: Dict[str, Any], entry: Dict[str, Any]) -> None:
    """
    Refuse a credentials block the engine takes but every validate and start of a pipeline naming the node refuses.

    The engine checks the block's shape. The rest is the server's block parser (``task_credentials.credential_decl``),
    which a validation and a start run for every node with a block (``node_credential``), with the node's schema.
    It is called here as they call it, on what they would read for this node once it is on the rail:

    - the schema: the ``properties``, ``params`` and ``capabilities`` of the entry the engine lists for the
      definition (``node_store._expand`` keeps the same members as the node's schema);
    - the credential types: the engine's, settled with this definition's own declaration (:func:`declaration_of`),
      as the server settles the rail's declarations (``credential_types.load_credential_types``). A node the engine
      has itself declares its type in the engine, and the server reads no declaration of it either.

    Args:
        definition: The definition as authored.
        entry: The entry the engine lists for it (:func:`entry_of`).

    Raises:
        ValueError: The parser refuses the block, in the words a validation gives
            (``task_credentials.declared_wrongly``).
    """
    if 'credentials' not in definition:
        return
    # Imported here: the credentials modules import the egress types, which this module's importers need not load
    from rocketlib import getServiceDefinition

    from ai.credentials.credential_types import CredentialTypes, _ask_engine
    from ai.modules.task.task_credentials import credential_decl, declared_wrongly

    provider = provider_of(definition)
    declaration = declaration_of(definition)
    answer = _ask_engine([] if declaration is None or getServiceDefinition(provider) is not None else [declaration])
    schema = {name: entry[name] for name in ('properties', 'params', 'capabilities') if name in entry}
    try:
        credential_decl(definition, schema, CredentialTypes.from_mapping(answer), answer)
    except ValueError as exc:
        raise ValueError(declared_wrongly(provider, exc)) from None


class NotOffered(ValueError):
    """The engine accepted a definition and lists no service for it: this engine does not offer the node."""


def summary_from_definition(definition: Dict[str, Any], icon_svg: Optional[str]) -> Dict[str, Any]:
    """
    A node's summary from its authored definition: the engine expands it, its icon left out (:func:`summary_of`).

    Args:
        definition: The definition as authored.
        icon_svg: The node's icon as SVG text, or None.

    Returns:
        The summary.

    Raises:
        Exception: The engine refuses the definition; the message is the engine's.
    """
    bare = {key: value for key, value in definition.items() if key != 'icon'}
    return summary_of(engine_entry(bare), icon_svg)


_K = TypeVar('_K')
_V = TypeVar('_V')


class ScanResistantCacheIndex(Generic[_K, _V]):
    """
    Scan-resistant 2-sample LRU eviction helper over an external ``OrderedDict``.

    On eviction, samples two random keys (or all keys when ``len <= 2``) and drops the
    one with lower reuse ``(reused, last_access_tick)``. Sequential sweeps past capacity
    degrade gracefully instead of thrashing to a 0% hit rate while working-set shifts
    still converge smoothly. Automatically resyncs if the backing ``OrderedDict`` is
    replaced or cleared.
    """

    _SAMPLES = 2

    def __init__(self) -> None:
        self._cache_ref: Optional['OrderedDict[_K, _V]'] = None
        self._keys: List[_K] = []
        self._pos: Dict[_K, int] = {}
        self._tick: Dict[_K, int] = {}
        self._reused: Dict[_K, int] = {}
        self._clock = 0
        self._rng = random.Random(0)

    def _clear_index(self) -> None:
        self._keys.clear()
        self._pos.clear()
        self._tick.clear()
        self._reused.clear()

    def _sync(self, cache: 'OrderedDict[_K, _V]') -> None:
        if cache is not self._cache_ref:
            self._cache_ref = cache
            self._clear_index()
            self._rng = random.Random(0)
            for key in cache:
                self._clock += 1
                self._track_key(key)
                self._tick[key] = self._clock
                self._reused[key] = 0
        elif not cache and self._keys:
            self._clear_index()

    def _track_key(self, key: _K) -> None:
        if key not in self._pos:
            self._pos[key] = len(self._keys)
            self._keys.append(key)

    def _remove_key(self, key: _K) -> None:
        idx = self._pos.pop(key, None)
        self._tick.pop(key, None)
        self._reused.pop(key, None)
        if idx is None:
            return
        last = self._keys.pop()
        if idx < len(self._keys):
            self._keys[idx] = last
            self._pos[last] = idx

    def _evict_one(self, cache: 'OrderedDict[_K, _V]', exclude: Optional[_K] = None) -> None:
        best: Optional[_K] = None
        best_rank: Optional[Tuple[int, int]] = None
        stale: List[_K] = []
        n = len(self._keys)
        if n > 0:
            if n <= self._SAMPLES:
                indices: Tuple[int, ...] = tuple(range(n))
            else:
                i = self._rng.randrange(n)
                j = self._rng.randrange(n - 1)
                if j >= i:
                    j += 1
                indices = (i, j)
            for idx in indices:
                key = self._keys[idx]
                if key not in cache:
                    stale.append(key)
                    continue
                if exclude is not None and key == exclude:
                    continue
                rank = (self._reused.get(key, 0), self._tick.get(key, 0))
                if best is None or (best_rank is not None and rank < best_rank):
                    best = key
                    best_rank = rank
            for key in stale:
                self._remove_key(key)
        if best is not None:
            cache.pop(best, None)
            self._remove_key(best)
            return
        for key in cache:
            if exclude is not None and key == exclude:
                continue
            cache.pop(key, None)
            self._remove_key(key)
            return

    def get(self, cache: 'OrderedDict[_K, _V]', key: _K, capacity: int) -> Optional[_V]:
        self._sync(cache)
        if capacity <= 0:
            cache.clear()
            self._clear_index()
            return None
        if key not in cache:
            if key in self._pos:
                self._remove_key(key)
            return None
        value = cache[key]
        cache.move_to_end(key)
        self._clock += 1
        self._tick[key] = self._clock
        self._reused[key] = 1
        self._track_key(key)
        return value

    def put(self, cache: 'OrderedDict[_K, _V]', key: _K, value: _V, capacity: int) -> None:
        self._sync(cache)
        if capacity <= 0:
            cache.clear()
            self._clear_index()
            return
        self._clock += 1
        if key in cache:
            cache[key] = value
            cache.move_to_end(key)
            self._track_key(key)
            self._tick[key] = self._clock
            while len(cache) > capacity:
                self._evict_one(cache, exclude=key)
            return
        while len(cache) >= capacity:
            self._evict_one(cache)
        cache[key] = value
        self._track_key(key)
        self._tick[key] = self._clock
        self._reused[key] = 0
