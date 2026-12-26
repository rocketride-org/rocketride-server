# =============================================================================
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
Node configuration resolution.

The engine resolves a node's ``services.json`` into a schema whose every leaf
carries a dotted ``path`` and whose ``params`` array lists the leaves a
pipeline may expose as parameters. ``resolveConfig`` takes that schema and the
node's connection config (a tree addressed by those paths) and produces the
one object a node reads: a ``ConfigView``.

The pass is: read selector values -> mark reachable branches -> defaults from
reachable leaves -> merge the connection config by path (non-None wins) ->
validate every leaf against its descriptor -> flatten to the active branch so
the node never sees branches. Unknown keys are hard errors naming the key; a
declared key under a branch that is not selected is tolerated and left alone,
so switching the selector back finds that branch's values intact. Defaults are
never written back anywhere: an unset key means "use the default", so a node
shipping a better default later flows through.

This module is pure Python with no engine dependency, so the same validator
serves the engine subprocess, the editor's validate command, publish, and the
per-call parameter filter.
"""

from __future__ import annotations

import copy
import functools
import json
import math
import re
import threading
from collections import OrderedDict
from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Any, Dict, Iterator, List, NamedTuple, Optional, Tuple

# ==== Constants ==============================================================

#: Root-level keys the editor owns that are not node configuration.
EDITOR_OWNED_KEYS = frozenset({'name'})

# A block AN OLDER ENGINE WROTE, ignored. The engine once sealed a pipeline's
# secret settings into a `secureParameters` section at the config root and
# opened it again before a node ran. It no longer seals or opens one - a secret
# a pipeline holds, it holds in the open, and one that should not be in a
# pipeline belongs in a connection - but a STORED pipeline may still carry the
# section beside its plain values, and such a pipeline must still load.
#
# So the resolver skips the key rather than reporting it. Without this a node
# would refuse to start on `unknown config key "secureParameters"`, which is a
# node that worked yesterday refusing today over something no one reads.
LEGACY_ENGINE_KEYS = frozenset({'secureParameters'})

#: The root key an older engine wrote onto every component's config: the
#: component's provider, or null. A node whose settings declare a root "type"
#: (a source's constant, search_exa's search mode) reads it as that setting.
#: On any other node it is no setting, and a stored pipeline may still carry
#: it, so the resolver skips it when its value is null or the component's own
#: provider - what the engine wrote - and refuses any other value as an unknown
#: key. The stored config is not changed: the key is left out of the walk.
ENGINE_TYPE_KEY = 'type'

#: Written by the server, never by a node author or a pipeline: the root key
#: under which a node whose service declares ``credentials`` finds its
#: credential's resolved value (egress proxy plan §4), read by ``self.server``.
#: The resolver skips it like the engine-owned section; it is no setting, and
#: a services.json that declares a root setting, group or branch by this name
#: is refused, since the server's value would land in it.
CREDENTIAL_KEY = 'credential'

#: Written by the pipeline's author, never by a node: the root key a node
#: whose service declares ``credentials`` names its connection under
#: (``"connection": "Sales DB"``). The server reads it and looks the name up
#: for whoever runs the pipeline; the resolver skips it like
#: ``CREDENTIAL_KEY``, so the node's view never serves it. It is no setting:
#: a services.json that declares a root setting, group or branch by this name
#: is refused, and no parameter can target it.
CONNECTION_KEY = 'connection'

#: The root keys that are the server's to read, never a node setting.
SERVER_KEYS = (CREDENTIAL_KEY, CONNECTION_KEY)

#: Property types whose stored value is not validated against a type: the
#: resolved value of a constant is always its default (a stored value is only
#: compared with it, see _validate_value), and the rest are credential- or
#: upload-shaped placeholders the Phase 2 gateway owns.
UNCHECKED_TYPES = frozenset({'constant', 'oauth2', 'upload', 'secret', 'env', 'null', 'auto', 'semantic'})

#: The most re-resolved views one control keeps for selector parameters (plan
#: 5.1: settings is re-resolved per distinct params map and cached on the
#: control). A call whose map is not cached resolves it again; nothing is lost.
OVERLAY_CACHE_SIZE = 64

#: The longest value a schema's `pattern` is searched over when the leaf names
#: no maxLength of its own. A search costs time in the length of the value, so
#: an unbounded value is time a saved config can take from the resolver; past
#: this the value is refused on its length and never searched. The longest
#: patterned setting this tree ships is 65 characters, so nothing real is near
#: it. A leaf that wants a different bound says so with maxLength.
_PATTERN_SEARCH_LIMIT = 1024

#: The most items an array leaf accepts when the schema names no maxItems of its
#: own. Mirrors ``_PATTERN_SEARCH_LIMIT``: every shipped array leaf's declared
#: maxItems is at most 1000, and an unbounded array of 100k objects would stall
#: validation and deep-copying. A leaf that wants a different bound says so with
#: maxItems.
_MAX_ARRAY_ITEMS = 1024

#: Maximum number of problems collected for one component in ``resolveConfig``.
_MAX_PROBLEMS = 20

#: Maximum character length of a formatted ``ConfigError`` message from ``resolveConfig``.
_MAX_ERROR_CHARS = 4096


class _BoundedProblems(list):
    """Problem list that retains at most ``limit`` entries and records truncation."""

    __slots__ = ('limit', 'truncated')

    def __init__(self, limit: int = _MAX_PROBLEMS) -> None:
        super().__init__()
        self.limit = limit
        self.truncated = False

    def append(self, item: str) -> None:
        if len(self) < self.limit:
            super().append(item)
        else:
            self.truncated = True

    def format(self) -> str:
        text = '; '.join(self)
        omitted = self.truncated
        if len(text) > _MAX_ERROR_CHARS:
            text = text[: _MAX_ERROR_CHARS - 3] + '...'
            omitted = True
        if omitted:
            return f'{text} (additional problems omitted)'
        return text


# ==== Errors =================================================================


class ConfigError(ValueError):
    """
    A node configuration does not fit its schema, or a node read it wrongly.

    Hard error at validate AND execute. Also raised, with a teaching message,
    when a node reads a ``param``-flagged key from ``IGlobal.config``: a
    parameter is per call and lives on ``IInstance.settings``.

    Attributes:
        problems: For a refused parameter overlay, the reason per key the
            caller named (key -> reason), so a per-call filter reports each
            one by name; empty for every other error.
    """

    def __init__(self, message: str, problems: Optional[Dict[str, str]] = None):
        """
        Build the error.

        Args:
            message: The whole message.
            problems: Key -> reason for a refused parameter overlay.
        """
        super().__init__(message)
        self.problems: Dict[str, str] = dict(problems or {})


# ==== The node's identity ====================================================


class NodeInfo(NamedTuple):
    """
    The reserved ``config.node`` record: what a node is, filled by the engine (plan 5.6.4).

    Read-only, present on every ``ConfigView`` (``settings`` included). Later
    framework facts join this record, never a new attribute on the Python
    object.
    """

    id: str  #: The component id in the ``.pipe``; what ``settings`` keys its params by.
    name: str  #: The author's display name, else the id.
    provider: str  #: The logical type: the pipeline's ``provider`` word.
    physicalType: str  #: The factory the engine built: ``python``, ``cpp``, ...
    capabilities: int  #: The node's PROTOCOL_CAPS bitmask.
    controlId: str  #: '' for an IGlobal shared under a global key and for the default slot; else its one control.


#: The one name no schema leaf may take: it is the identity record on every view.
RESERVED_KEY = 'node'

#: The record of a view built without an identity (a test, a bare resolve).
NO_NODE = NodeInfo(id='', name='', provider='', physicalType='', capabilities=0, controlId='')


# ==== Schema walk ============================================================


@dataclass(frozen=True)
class _Leaf:
    """One resolvable value in the schema."""

    path: str
    descriptor: Dict[str, Any]

    @property
    def name(self) -> str:
        """The short name a node reads: the last path segment."""
        return self.path.rsplit('.', 1)[-1]


@dataclass
class _Selector:
    """An enum-with-property-sets: its own leaf plus the branches it reaches."""

    path: str
    prefix: str
    branches: Tuple[str, ...]


@dataclass
class _Schema:
    """The flattened view of a resolved schema the resolver works from."""

    leaves: Dict[str, _Leaf] = field(default_factory=dict)
    selectors: Dict[str, _Selector] = field(default_factory=dict)
    prefixes: set = field(default_factory=set)
    # parent path ('' for the root) -> the OWN names of its children (groups,
    # branches, leaves) as the schema declares them, so a stored key can be
    # checked as a single segment: "gpt-5.2" is a declared branch name while
    # "cloud.apikey" is two segments written flat
    children: Dict[str, set] = field(default_factory=dict)
    has_reserved: bool = False
    # '{selector.prefix}{branch}' (no trailing dot) -> (selector, branch),
    # indexed during _walk so branch_of() is O(path depth) instead of O(branches).
    branch_prefixes: Dict[str, Tuple[_Selector, str]] = field(default_factory=dict)

    def branch_of(self, path: str) -> Optional[Tuple[_Selector, str]]:
        """
        Return the innermost (selector, branch) whose branch holds ``path``, or None.

        A hoisted leaf sits at the selector's own level, so it starts with no
        branch prefix and belongs to no branch: it is reachable for every value
        of the selector.
        """
        if not self.branch_prefixes:
            return None
        idx = path.rfind('.')
        while idx != -1:
            hit = self.branch_prefixes.get(path[:idx])
            if hit is not None:
                return hit
            idx = path.rfind('.', 0, idx)
        return None


def _parent_prefix(path: str) -> str:
    """Return the dotted prefix of a path's parent level ('' at the root)."""
    return path[: path.rindex('.') + 1] if '.' in path else ''


def _walk(properties: Any, prefix: str, schema: _Schema) -> None:
    """
    Record every leaf and selector under ``properties``.

    Step 1: a grouped subsection (``properties`` and no ``enum``) is not a leaf;
    its children resolve at ``prefix + name``.
    Step 2: everything else is a leaf at its emitted ``path`` (or, for a schema
    without paths, at ``prefix + name``). The first emission of a path wins, so
    a leaf hoisted above a selector that is still emitted inside every branch
    is recorded once.
    Step 3: a selector's branches resolve at the selector's own level, so a
    nested selector inside a branch is just a leaf of that level.
    """
    if not isinstance(properties, list):
        return
    for prop in properties:
        if not isinstance(prop, dict):
            continue
        name = prop.get('name')
        children = prop.get('properties')
        enum = prop.get('enum')

        if isinstance(children, list) and not isinstance(enum, dict):
            group_prefix = f'{prefix}{name}.' if name else prefix
            if name:
                schema.children.setdefault(prefix.rstrip('.'), set()).add(name)
                # Declared even when every child is hoisted away, so a stored
                # empty block for it is "nothing set", not an unknown key
                schema.prefixes.add(group_prefix.rstrip('.'))
            _walk(children, group_prefix, schema)
            continue

        if not name and not prop.get('path'):
            continue
        path = prop.get('path') or f'{prefix}{name}'
        if path not in schema.leaves:
            schema.leaves[path] = _Leaf(path, prop)
        own = name or path.rsplit('.', 1)[-1]
        schema.children.setdefault(_parent_prefix(path).rstrip('.'), set()).add(own)

        if isinstance(enum, dict):
            level = _parent_prefix(path)
            selector = schema.selectors.setdefault(path, _Selector(path, level, tuple(enum.keys())))
            for branch, body in enum.items():
                branch_path = f'{level}{branch}'
                schema.branch_prefixes.setdefault(branch_path, (selector, branch))
                if isinstance(body, dict):
                    schema.children.setdefault(level.rstrip('.'), set()).add(branch)
                    # A branch whose leaves are all hoisted still owns a block
                    schema.prefixes.add(branch_path)
                    _walk(body.get('properties'), f'{branch_path}.', schema)


class _CachedSchema(dict):
    """Dict carrying a cached ``_Schema`` index; clears its cache on any top-level mutation."""

    __slots__ = ('_indexed',)

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        self._indexed: Optional[_Schema] = None

    def __setitem__(self, key: Any, value: Any) -> None:
        self._indexed = None
        super().__setitem__(key, value)

    def __delitem__(self, key: Any) -> None:
        self._indexed = None
        super().__delitem__(key)

    def clear(self) -> None:
        self._indexed = None
        super().clear()

    def pop(self, *args: Any) -> Any:
        self._indexed = None
        return super().pop(*args)

    def popitem(self) -> Any:
        self._indexed = None
        return super().popitem()

    def setdefault(self, *args: Any) -> Any:
        self._indexed = None
        return super().setdefault(*args)

    def update(self, *args: Any, **kwargs: Any) -> None:
        self._indexed = None
        super().update(*args, **kwargs)

    def __ior__(self, other: Any) -> '_CachedSchema':
        self._indexed = None
        return super().__ior__(other)


def _index_schema(schema: Dict[str, Any]) -> _Schema:
    """Flatten a resolved schema into leaves, selectors and the prefixes that lead to them."""
    if isinstance(schema, _CachedSchema) and schema._indexed is not None:
        return schema._indexed
    indexed = _Schema()
    _walk(schema.get('properties'), '', indexed)
    # Each ancestor of a leaf, split the way the stored tree is (:func:`_segments`): a declared name holding a dot
    # ("gpt-5.2") is one key, so the text before its dot is no prefix. Each level also knows every key it holds,
    # the levels a leaf's path implies included, so the stored walk can refuse a key its level does not hold even
    # where the dot-joined path happens to spell a declared one ("gpt-5" > "2" beside a branch "gpt-5.2")
    for path in list(indexed.leaves):
        parts = _segments(path, indexed)
        for depth in range(1, len(parts) + 1):
            indexed.children.setdefault('.'.join(parts[: depth - 1]), set()).add(parts[depth - 1])
            if depth < len(parts):
                indexed.prefixes.add('.'.join(parts[:depth]))
    indexed.has_reserved = any(_descriptor_has_reserved(leaf.descriptor) for leaf in indexed.leaves.values())
    if isinstance(schema, _CachedSchema):
        schema._indexed = indexed
    return indexed


def _param_paths(params: Any) -> frozenset:
    """
    Return the leaf paths the ``params`` descriptors name.

    The engine strips the ``param`` flag from the resolved leaves (plan 5.1),
    so the descriptors are the one record of which leaves are parameters: a
    leaf is a parameter when a descriptor's ``field`` is its path.
    """
    if not isinstance(params, list):
        return frozenset()
    return frozenset(
        str(descriptor['field'])
        for descriptor in params
        if isinstance(descriptor, dict) and isinstance(descriptor.get('field'), str) and descriptor['field']
    )


def _segments(path: str, indexed: _Schema) -> List[str]:
    """
    Split a leaf path into the stored tree's keys, level by level.

    A declared child name may itself contain a dot (a branch named
    ``gpt-5.2``), so each level takes the longest name it declares that the
    rest of the path starts with; an undeclared level splits at the dot.
    """
    segments: List[str] = []
    parent, rest = '', path
    while rest:
        names = indexed.children.get(parent)
        match = None
        if names:
            if rest in names:
                match = rest
            else:
                idx = rest.rfind('.')
                while idx != -1:
                    candidate = rest[:idx]
                    if candidate in names:
                        match = candidate
                        break
                    idx = rest.rfind('.', 0, idx)
        if match is None:
            match = rest.split('.', 1)[0]
        segments.append(match)
        parent = f'{parent}.{match}' if parent else match
        rest = rest[len(match) + 1 :]
    return segments


def _set_path(tree: Dict[str, Any], segments: List[str], value: Any) -> None:
    """Write ``value`` into the stored tree at ``segments``, creating the blocks on the way."""
    node = tree
    for segment in segments[:-1]:
        child = node.get(segment)
        if not isinstance(child, dict):
            child = {}
            node[segment] = child
        node = child
    node[segments[-1]] = value


# ==== Value helpers ==========================================================


def _enum_values(enum: Any) -> Optional[List[Any]]:
    """Return the allowed values of an enum member in any of its three forms, or None."""
    if isinstance(enum, dict):
        return list(enum.keys())
    if isinstance(enum, list):
        return [item[0] if isinstance(item, (list, tuple)) and item else item for item in enum]
    return None


def _deprecated(declared: Any) -> bool:
    """Whether a declaration carries ``"deprecated": true``: a property, a group, a branch, or a list entry's flags."""
    return isinstance(declared, Mapping) and declared.get('deprecated') is True


class _Choice(NamedTuple):
    """One choice of a list enum or a selector, as a person picks it."""

    value: Any
    title: str
    deprecated: bool


def _choices(enum: Any) -> List[_Choice]:
    """
    Every choice of an enum member, in declaration order, the deprecated ones included.

    A list entry is a bare value, a ``[value, label]`` pair, or a pair with its
    flags as a third member (``["echo", "Echo", {"deprecated": true}]``). A
    selector's choice is a branch, titled by its ``title`` and flagged beside it.

    Args:
        enum: The member, in any of its three forms.

    Returns:
        The choices; empty when the member is no enum.
    """
    if isinstance(enum, dict):
        return [
            _Choice(
                name,
                branch['title'] if isinstance(branch, dict) and isinstance(branch.get('title'), str) else str(name),
                _deprecated(branch),
            )
            for name, branch in enum.items()
        ]
    if isinstance(enum, list):
        choices = []
        for entry in enum:
            if isinstance(entry, (list, tuple)) and entry:
                label = entry[1] if len(entry) > 1 and entry[1] is not None else entry[0]
                choices.append(_Choice(entry[0], str(label), len(entry) > 2 and _deprecated(entry[2])))
            else:
                choices.append(_Choice(entry, str(entry), False))
        return choices
    return []


def default_of(descriptor: Mapping[str, Any]) -> Any:
    """
    The value a leaf takes when nothing is stored for it.

    Its declared default, unless that is a deprecated choice: then the first
    choice that is not deprecated takes its place, so a deprecated choice is
    never a default. An array's default keeps only its choices that are not
    deprecated. A default that is no choice at all, and one whose choices are
    all deprecated, is left as declared. The settings form applies the same
    rule, so what it shows is what a run uses.

    Args:
        descriptor: The leaf's descriptor.

    Returns:
        The default, or None when the leaf declares none.
    """
    declared = descriptor.get('default')
    if declared is None:
        return declared

    # An array of choices: its default list without the deprecated ones
    item = descriptor.get('item') or descriptor.get('items')
    if descriptor.get('type') == 'array' and isinstance(declared, list) and isinstance(item, Mapping):
        withdrawn = [choice.value for choice in _choices(item.get('enum')) if choice.deprecated]
        return [value for value in declared if value not in withdrawn] if withdrawn else declared

    # A single choice: the first that is not deprecated in place of one that is
    choices = _choices(descriptor.get('enum'))
    if not any(choice.value == declared and choice.deprecated for choice in choices):
        return declared
    return next((choice.value for choice in choices if not choice.deprecated), declared)


def _same_value(one: Any, other: Any) -> bool:
    """Whether two values are the same JSON value: 128000.0 is 128000, but 1 is not true and "1" is not 1."""
    if isinstance(one, bool) or isinstance(other, bool):
        return isinstance(one, bool) and isinstance(other, bool) and one == other
    if isinstance(one, (int, float)) and isinstance(other, (int, float)):
        return one == other
    if isinstance(one, Mapping) and isinstance(other, Mapping):
        return one.keys() == other.keys() and all(_same_value(one[name], other[name]) for name in one)
    if isinstance(one, (list, tuple)) and isinstance(other, (list, tuple)):
        return len(one) == len(other) and all(_same_value(a, b) for a, b in zip(one, other))
    return type(one) is type(other) and one == other


def coerce(value: Any, descriptor: Dict[str, Any]) -> Any:
    """
    Coerce a string to the leaf's declared scalar type.

    For a source that can only send text (the HTTP doors' query string). The
    validator stays the judge: text that does not parse is handed back as it
    is, so the leaf's own check refuses it with its usual message.

    Args:
        value: The value as received.
        descriptor: The leaf's descriptor; its ``type`` decides.

    Returns:
        An ``int`` for an integer leaf; an ``int`` or ``float`` for a number
        leaf (a float when the text has a point or an exponent); ``True`` for
        ``true``/``1``/``yes``/``on`` and ``False`` for
        ``false``/``0``/``no``/``off`` (any case) on a boolean leaf. A value
        that is not a string, a leaf of any other type, and text that does
        not parse are returned unchanged.
    """
    # Step 1: only text aimed at a number, integer or boolean leaf converts
    kind = descriptor.get('type')
    if not isinstance(value, str) or kind not in ('number', 'integer', 'boolean'):
        return value
    text = value.strip()

    # Step 2: a number or an integer, when the text is one
    try:
        if kind == 'integer':
            return int(text)
        if kind == 'number':
            return float(text) if ('.' in text or 'e' in text.lower()) else int(text)
    except ValueError:
        return value

    # Step 3: a boolean, in the forms people write one
    lowered = text.lower()
    if lowered in ('true', '1', 'yes', 'on'):
        return True
    if lowered in ('false', '0', 'no', 'off'):
        return False
    return value


#: The module's own name for ``coerce``.
_coerce = coerce


def _type_error(kind: str, value: Any) -> Optional[str]:
    """Return a message when ``value`` is not of schema type ``kind``, else None."""
    checks = {
        'string': lambda v: isinstance(v, str),
        'boolean': lambda v: isinstance(v, bool),
        # A number with no fraction is an integer, as JSON Schema counts one: Python's json reads 5.0 and 1e1 as
        # float where JavaScript reads the number 5 or 10, so one file must not be invalid to one client only
        'integer': lambda v: (
            (isinstance(v, int) and not isinstance(v, bool)) or (isinstance(v, float) and v.is_integer())
        ),
        'number': lambda v: isinstance(v, (int, float)) and not isinstance(v, bool),
        'array': lambda v: isinstance(v, (list, tuple)),
        'object': lambda v: isinstance(v, dict),
    }
    check = checks.get(kind)
    if check is None or check(value):
        return None
    # The value itself is never quoted: a value of the wrong type may be a secret pasted into the wrong field
    return f'expects {kind}, got {type(value).__name__}'


@functools.lru_cache(maxsize=256)
def _schema_pattern(pattern: str) -> 're.Pattern[str]':
    """
    Compile a schema ``pattern`` so that ``$`` means the end of the value, as it does in JSON Schema.

    JSON Schema reads a pattern as ECMA-262 does, and so does the node panel, where ``$`` (without the ``m`` flag) is
    the end of the text. Python's ``$`` also matches just before one final newline, so ``"rr:\\n"`` met
    ``^[A-Za-z0-9:_-]{0,127}:$`` here while the panel and the node refused it. Each ``$`` that is neither escaped nor
    inside a character class becomes ``\\Z``; nothing else of the pattern changes.

    Raises:
        re.error: The pattern does not compile.
    """
    out: List[str] = []
    index, in_class = 0, False
    while index < len(pattern):
        char = pattern[index]
        if char == '\\':
            out.append(pattern[index : index + 2])
            index += 2
            continue
        if in_class:
            in_class = char != ']'
        elif char == '[':
            # A ']' first in a class (after an optional '^') is one of its characters, not its end
            start = index + 1
            if pattern.startswith('^', start):
                start += 1
            if pattern.startswith(']', start):
                start += 1
            out.append(pattern[index:start])
            index, in_class = start, True
            continue
        elif char == '$':
            out.append('\\Z')
            index += 1
            continue
        out.append(char)
        index += 1
    return re.compile(''.join(out))


def _as_declared(value: Any, descriptor: Dict[str, Any]) -> Any:
    """
    A valid value in the type its leaf declares: a whole-number float on an integer leaf is that int.

    The type check takes ``5.0`` as an integer; the node must still read an int, which ``range`` and indexing need.
    Walks an array's items as the validator does (a scalar item, or the fields of an item that is a group of them).
    Any other value is returned as it is.
    """
    kind = descriptor.get('type')
    if kind == 'integer' and isinstance(value, float) and value.is_integer():
        return int(value)
    if kind != 'array' or not isinstance(value, (list, tuple)):
        return value
    item = descriptor.get('item') or descriptor.get('items')
    if not isinstance(item, dict):
        return value
    fields = _group_fields(item)
    if fields is None:
        return [_as_declared(element, item) for element in value]
    return [_object_as_declared(element, fields) for element in value]


def _object_as_declared(element: Any, fields: List[Dict[str, Any]]) -> Any:
    """
    An array element whose item is a group of fields, each field as it declares (see :func:`_as_declared`).

    Walks what :func:`_validate_object` checks: the declared fields, and a selector's branch block beside it (only
    the selected branch's block can hold a value once the element is valid).
    """
    if not isinstance(element, dict):
        return element
    declared = {str(child['name']): child for child in fields if child.get('name')}
    blocks = {
        branch: branch_fields
        for child in declared.values()
        for branch, branch_fields in (_selector_branches(child) or {}).items()
    }
    out = dict(element)
    for name, member in element.items():
        child = declared.get(name)
        if child is None:
            if name in blocks:
                out[name] = _object_as_declared(member, blocks[name])
            continue
        grouped = _group_fields(child)
        out[name] = _object_as_declared(member, grouped) if grouped is not None else _as_declared(member, child)
    return out


def _blank_is_refused(descriptor: Dict[str, Any]) -> bool:
    """
    Whether empty text in this setting of a node is refused by the setting's own ``minLength`` or ``pattern``.

    The default never stands in for empty text. So where there is a default, and a rule empty text does not meet, the
    node would get a value it may be unable to use. A choice (``enum``) is left to its node, as several read an empty one as
    "none chosen"; a selector is judged by ``resolveConfig``. The whole rule for empty text is in
    ``docs/development/nodes/services-schema.md``.
    """
    if descriptor.get('type') != 'string' or not descriptor.get('default') or descriptor.get('enum') is not None:
        return False
    if (descriptor.get('minLength') or 0) > 0:
        return True
    pattern = descriptor.get('pattern')
    if not isinstance(pattern, str) or not pattern:
        return False
    try:
        return re.search(pattern, '') is None
    except re.error:
        return False


def _validate_value(
    key: str, value: Any, descriptor: Dict[str, Any], problems: List[str], *, setting: bool = False
) -> None:
    """
    Check one value against its leaf descriptor, appending any problem to ``problems``.

    Step 1: required leaves need a value; text of nothing but whitespace is
    none. A deprecated leaf is never required: it is kept where it is in use
    and asked of no one. Step 2: type, enum, bounds, every value as written.

    ``setting`` is True for a setting of the node itself, whose empty text its
    own rule may refuse (``_blank_is_refused``). Inside a list that rule is not
    asked: some nodes skip a half-filled row.
    """
    kind = descriptor.get('type')
    required = bool(descriptor.get('required')) and kind not in UNCHECKED_TYPES and not _deprecated(descriptor)
    # Step 1: a missing value. For a required leaf, text that strips to nothing is missing too: a pasted
    # blank must not stand in for a host, a name or a prompt. An optional leaf keeps it as written, where
    # whitespace may be the value itself (a separator); the value is never rewritten either way
    if value is None or value == '' or (required and isinstance(value, str) and not value.strip()):
        if required:
            problems.append(f'"{key}" is required')
        if required or value is None or not (setting and _blank_is_refused(descriptor)):
            return
    if kind == 'constant':
        # The node reads the constant whatever is stored, so a stored value that is not the constant would be
        # dropped without a word: the author believes a limit is set that is not. It is refused, naming the
        # constant (the schema's) and never the stored value; the constant itself, as an editor may write it, passes
        # (written as JSON.stringify writes it, so the node panel says the same words)
        default = descriptor.get('default')
        if not _same_value(value, default):
            said = json.dumps(default, separators=(',', ':'), ensure_ascii=False)
            problems.append(f'"{key}" is fixed by the node at {said} and cannot be set; remove it')
        return
    if kind in UNCHECKED_TYPES:
        return

    mismatch = _type_error(kind, value)
    if mismatch:
        problems.append(f'"{key}" {mismatch}')
        return

    allowed = _enum_values(descriptor.get('enum'))
    if allowed is not None and value not in allowed:
        # The options are named, never the value: a secret pasted into the wrong field must not print
        problems.append(f'"{key}" must be one of {allowed}')

    if kind in ('number', 'integer'):
        # A number that is not finite defeats every bound below it: every comparison with NaN is
        # False, so nan satisfies all of them at once and inf satisfies any minimum. Refused first,
        # so the bounds are only asked of a number they can answer for.
        if isinstance(value, float) and not math.isfinite(value):
            problems.append(f'"{key}" must be a finite number')
            return
        # The bound is named, never the value: a numeric secret (a PIN) in the wrong field must not print
        if 'minimum' in descriptor and value < descriptor['minimum']:
            problems.append(f'"{key}" must be >= {descriptor["minimum"]}')
        if 'maximum' in descriptor and value > descriptor['maximum']:
            problems.append(f'"{key}" must be <= {descriptor["maximum"]}')
        # The exclusive bounds, written in the draft-6 form the schemas use (a number, not the
        # draft-4 boolean beside `minimum`). tool_redis declares exclusiveMinimum 0 on both of its
        # timeouts, so a connect timeout of 0 reached the client until these were read.
        if 'exclusiveMinimum' in descriptor and value <= descriptor['exclusiveMinimum']:
            problems.append(f'"{key}" must be > {descriptor["exclusiveMinimum"]}')
        if 'exclusiveMaximum' in descriptor and value >= descriptor['exclusiveMaximum']:
            problems.append(f'"{key}" must be < {descriptor["exclusiveMaximum"]}')
    elif kind == 'string':
        if 'minLength' in descriptor and len(value) < descriptor['minLength']:
            problems.append(f'"{key}" must be at least {descriptor["minLength"]} characters')
        if 'maxLength' in descriptor and len(value) > descriptor['maxLength']:
            problems.append(f'"{key}" must be at most {descriptor["maxLength"]} characters')
        # The form the schema asks for. A search, not a full match, because that is what `pattern`
        # means in JSON Schema; the patterns in this tree anchor themselves with ^ and $ where they
        # mean to, and $ is the end of the value (_schema_pattern). The pattern is named, never the
        # value, as the bounds above name theirs.
        pattern = descriptor.get('pattern')
        if isinstance(pattern, str) and pattern:
            # The length is bounded BEFORE the search, because a search costs time in the length of
            # the value and the value arrives from whoever saved the config. The bound is the leaf's
            # own maxLength where it names one, else a limit no patterned setting here comes near;
            # over it the length is the answer, which the line above has already given when the leaf
            # names one.
            limit = descriptor.get('maxLength', _PATTERN_SEARCH_LIMIT)
            if len(value) > limit:
                if 'maxLength' not in descriptor:
                    problems.append(f'"{key}" must be at most {limit} characters')
            else:
                try:
                    matched = _schema_pattern(pattern).search(value) is not None
                except re.error:
                    # A pattern that does not compile is the schema's defect, not this value's, and
                    # refusing every save over it would be worse than checking nothing. It is caught
                    # where it can be fixed instead: a test compiles every pattern every node ships.
                    matched = True
                if not matched:
                    # A leaf says its form in words with `patternDescription`, and that is what the
                    # person is told; the pattern is the fallback, for a form short enough to read.
                    # The scope pattern is 737 characters, which is why the words come first.
                    says = descriptor.get('patternDescription')
                    if isinstance(says, str) and says:
                        problems.append(f'"{key}" {says}')
                    else:
                        problems.append(f'"{key}" must have the form {pattern}')
    elif kind == 'array':
        if 'minItems' in descriptor and len(value) < descriptor['minItems']:
            problems.append(f'"{key}" must have at least {descriptor["minItems"]} items')
        limit = descriptor.get('maxItems', _MAX_ARRAY_ITEMS)
        if len(value) > limit:
            problems.append(f'"{key}" must have at most {limit} items')
            return
        # Each element against the item schema: a scalar or array item
        # directly (an array item recurses into its own item), an item that
        # is a group of resolved fields as an object of them
        item = descriptor.get('item') or descriptor.get('items')
        if not isinstance(item, dict):
            return
        fields = _group_fields(item)
        # A null is no element of any declared kind: a node that reads its list would fail on it, or drop the request
        if fields is not None or (item.get('type') is not None and item['type'] not in UNCHECKED_TYPES):
            missing = [index for index, element in enumerate(value) if element is None]
            if missing:
                # append, not extend: extend would bypass _BoundedProblems' cap
                for index in missing:
                    problems.append(f'"{key}[{index}]" needs a value')
                return
        if fields is not None:
            shape = _object_shape(fields)
            for index, element in enumerate(value):
                if isinstance(problems, _BoundedProblems) and problems.truncated:
                    return
                _validate_object(f'{key}[{index}]', element, fields, problems, _shape=shape)
        elif item.get('type') not in (None, 'object'):
            for index, element in enumerate(value):
                if isinstance(problems, _BoundedProblems) and problems.truncated:
                    return
                _validate_value(f'{key}[{index}]', element, item, problems)


def reserved_problems(view: 'ConfigView') -> List[str]:
    """
    The values a node's ``reserved`` declarations forbid in a resolved configuration, one sentence per declaration.

    A field declares the values it may not take, and the sentence that says so::

        "reserved": {"values": ["metadata", ...], "message": "Result key {keys} is reserved: ... {reserved}."}

    ``{keys}`` names the forbidden values the configuration uses (quoted, sorted, once each), ``{reserved}`` the whole
    list. Fields that carry the same declaration (a top-level field and the same field inside an array's items) are
    answered together, in one sentence. This is not part of ``resolveConfig``: a start's resolve and the shared
    component check pass these values, and the rule is applied where a node is about to be called (the node's own
    validator and binding, and the server's check of the nodes a source reaches).

    Args:
        view: A resolved configuration (``resolveConfig``).

    Returns:
        The sentences, empty when no declared value is used.
    """
    found: Dict[Tuple[str, Tuple[str, ...]], List[str]] = {}
    values = view.to_dict()
    for key, value in values.items():
        try:
            descriptor = view.descriptor_of(key)
        except KeyError:
            continue
        _collect_reserved(value, descriptor, found)
    sentences = []
    for (message, listed), used in found.items():
        keys = ', '.join(repr(value) for value in sorted(set(used)))
        sentences.append(message.replace('{keys}', keys).replace('{reserved}', ', '.join(listed)))
    return sentences


def _descriptor_has_reserved(descriptor: Any) -> bool:
    """Whether ``descriptor`` or any nested item/group descriptor declares a usable ``reserved`` rule."""
    if not isinstance(descriptor, dict):
        return False
    if _reserved_rule(descriptor) is not None:
        return True
    item = descriptor.get('item') or descriptor.get('items')
    if isinstance(item, dict) and _descriptor_has_reserved(item):
        return True
    fields = _group_fields(descriptor)
    if fields is not None and any(_descriptor_has_reserved(child) for child in fields):
        return True
    return False


def _reserved_rule(descriptor: Any) -> Optional[Tuple[str, Tuple[str, ...]]]:
    """A field's ``reserved`` declaration as (sentence, values), or None when it declares none it can use."""
    rule = descriptor.get('reserved') if isinstance(descriptor, dict) else None
    if not isinstance(rule, dict):
        return None
    listed, message = rule.get('values'), rule.get('message')
    if not isinstance(listed, list) or not listed or not isinstance(message, str) or not message:
        return None
    return message, tuple(str(value) for value in listed)


def _collect_reserved(
    value: Any, descriptor: Dict[str, Any], found: Dict[Tuple[str, Tuple[str, ...]], List[str]]
) -> None:
    """Note each declared value ``value`` uses, walking into array items as the resolver validates them."""
    rule = _reserved_rule(descriptor)
    if rule is not None and isinstance(value, str) and value in rule[1]:
        found.setdefault(rule, []).append(value)
    if not isinstance(value, (list, tuple)):
        return
    item = descriptor.get('item') or descriptor.get('items')
    if not isinstance(item, dict):
        return
    fields = _group_fields(item)
    for element in _used_items(value, descriptor.get('itemKey'), fields):
        if fields is None:
            _collect_reserved(element, item, found)
        elif isinstance(element, dict):
            _collect_reserved_object(element, fields, found)


def _used_items(value: Any, item_key: Any, fields: Optional[List[Dict[str, Any]]]) -> List[Any]:
    """
    The elements of an array a node uses: every element, or for a keyed array (``itemKey``) one per key.

    A keyed array's element is used only when every member of its item is set (a non-empty value), and of the used
    elements naming one key only the last counts: the node reads the array as a mapping, last entry wins, and an
    incomplete entry neither counts nor replaces an earlier one (the response node's ``configured_keys``). A rule on
    the items then judges what the node will use, never an entry it ignores.

    Args:
        value: The array as configured.
        item_key: The field's ``itemKey`` declaration (the member that names an element), or None.
        fields: The item's member declarations, or None when the item is a single value.

    Returns:
        The elements to judge, in their order.
    """
    if not isinstance(item_key, str) or not item_key or fields is None:
        return list(value)
    names = [str(child.get('name')) for child in fields if child.get('name')]
    last: Dict[str, Any] = {}
    for element in value:
        if not isinstance(element, dict):
            continue
        if any(element.get(name) in (None, '') for name in names):
            continue
        ident = str(element.get(item_key))
        last.pop(ident, None)
        last[ident] = element
    return list(last.values())


def _collect_reserved_object(
    element: Dict[str, Any], fields: List[Dict[str, Any]], found: Dict[Tuple[str, Tuple[str, ...]], List[str]]
) -> None:
    """Note each declared value an array element whose item is a group of fields uses."""
    for child in fields:
        name = child.get('name')
        if not name:
            continue
        member = element.get(str(name))
        grouped = _group_fields(child)
        if grouped is not None:
            if isinstance(member, dict):
                _collect_reserved_object(member, grouped, found)
        else:
            _collect_reserved(member, child, found)


def deprecation_warnings(view: 'ConfigView') -> List[str]:
    """
    Each deprecated setting a resolved configuration uses, one sentence each, in the schema's order.

    A deprecated field or group is named when a value is stored under it
    (``Legacy mode is deprecated``). A deprecated choice is named when it is
    a leaf's value, or one of an array's values
    (``Model: "Claude Opus 4.1" is deprecated``). Only what the configuration
    reaches is named: a leaf of a branch it does not select is not. A
    deprecated setting is accepted as before, so these are warnings, never a
    refusal. Like :func:`reserved_problems`, this is not part of
    ``resolveConfig``.

    Args:
        view: A resolved configuration (``resolveConfig``).

    Returns:
        The sentences, empty when the configuration uses nothing deprecated or the view has no schema.
    """
    index = view._index()
    if index is None:
        return []
    # The stored tree by leaf path; a key the schema has no place for is the resolver's to report, not this
    stored: Dict[str, Any] = {}
    _flatten_conn_config(view._stored, '', index, stored, [])
    reached = {path: short for short, path in view._paths.items()}
    sentences: List[str] = []
    _collect_deprecated(view._schema.get('properties'), '', reached, stored, view._values, sentences, set())
    return sentences


def _title_of(prop: Dict[str, Any]) -> str:
    """A property's title for a person: its ``title``, else its name."""
    title = prop.get('title')
    return title if isinstance(title, str) and title else str(prop.get('name') or prop.get('path') or '')


def _leaf_paths(properties: Any, prefix: str) -> List[str]:
    """Every leaf path under ``properties``, a selector's branches included, as :func:`_walk` records them."""
    paths: List[str] = []
    for prop in properties if isinstance(properties, list) else []:
        if not isinstance(prop, dict):
            continue
        name, children, enum = prop.get('name'), prop.get('properties'), prop.get('enum')
        if isinstance(children, list) and not isinstance(enum, dict):
            paths += _leaf_paths(children, f'{prefix}{name}.' if name else prefix)
            continue
        if not name and not prop.get('path'):
            continue
        path = prop.get('path') or f'{prefix}{name}'
        paths.append(path)
        if isinstance(enum, dict):
            level = _parent_prefix(path)
            for branch, body in enum.items():
                if isinstance(body, dict):
                    paths += _leaf_paths(body.get('properties'), f'{level}{branch}.')
    return paths


def _collect_deprecated(
    properties: Any,
    prefix: str,
    reached: Dict[str, str],
    stored: Dict[str, Any],
    values: Dict[str, Any],
    out: List[str],
    seen: set,
) -> None:
    """
    Note each deprecated setting the configuration uses under ``properties``, in the schema's order.

    Args:
        properties: The schema's properties at this level.
        prefix: The dotted prefix of this level ('' at the root).
        reached: Each reachable leaf's path -> its short name in the view.
        stored: The stored values by leaf path.
        values: The view's resolved values by short name.
        out: The sentences, appended to.
        seen: The paths already named or checked: a leaf hoisted above a selector is emitted in every branch.
    """
    for prop in properties if isinstance(properties, list) else []:
        if not isinstance(prop, dict):
            continue
        name, children, enum = prop.get('name'), prop.get('properties'), prop.get('enum')
        title = _title_of(prop)

        # A group: named when a value is stored under a leaf of it the configuration reaches
        if isinstance(children, list) and not isinstance(enum, dict):
            group_prefix = f'{prefix}{name}.' if name else prefix
            held = any(path in reached and stored.get(path) is not None for path in _leaf_paths(children, group_prefix))
            if _deprecated(prop) and held and group_prefix not in seen:
                seen.add(group_prefix)
                out.append(f'{title} is deprecated')
            _collect_deprecated(children, group_prefix, reached, stored, values, out, seen)
            continue

        if not name and not prop.get('path'):
            continue
        path = prop.get('path') or f'{prefix}{name}'
        if path in reached and path not in seen:
            seen.add(path)
            value = values.get(reached[path])
            # The field itself, when a value is stored for it
            if _deprecated(prop) and stored.get(path) is not None:
                out.append(f'{title} is deprecated')
            # The choice that is its value
            for choice in _choices(enum):
                if choice.deprecated and choice.value == value:
                    out.append(f'{title}: "{choice.title}" is deprecated')
            # Each choice among an array's values
            item = prop.get('item') or prop.get('items')
            if prop.get('type') == 'array' and isinstance(value, (list, tuple)) and isinstance(item, Mapping):
                for choice in _choices(item.get('enum')):
                    if choice.deprecated and choice.value in value:
                        out.append(f'{title}: "{choice.title}" is deprecated')

        # A selector's branches, each at the selector's own level
        if isinstance(enum, dict):
            level = _parent_prefix(path)
            for branch, body in enum.items():
                if isinstance(body, dict):
                    _collect_deprecated(body.get('properties'), f'{level}{branch}.', reached, stored, values, out, seen)


def _thawed(value: Any) -> Any:
    """A plain copy of a parameter value: read-only mappings become dicts, tuples lists, at every depth."""
    if isinstance(value, Mapping):
        return {str(name): _thawed(member) for name, member in value.items()}
    if isinstance(value, (list, tuple)):
        return [_thawed(member) for member in value]
    return value


def _group_fields(descriptor: Dict[str, Any]) -> Optional[List[Dict[str, Any]]]:
    """The resolved fields of a descriptor that is a group of them, else None."""
    fields = descriptor.get('properties')
    if isinstance(fields, list) and fields and all(isinstance(child, dict) for child in fields):
        return fields
    return None


def _selector_branches(descriptor: Dict[str, Any]) -> Optional[Dict[str, List[Dict[str, Any]]]]:
    """A selector's branches (name -> its resolved fields), else None."""
    enum = descriptor.get('enum')
    if not isinstance(enum, dict) or not any(
        isinstance(branch, dict) and isinstance(branch.get('properties'), list) for branch in enum.values()
    ):
        return None
    return {
        str(name): [child for child in (branch.get('properties') or []) if isinstance(child, dict)]
        if isinstance(branch, dict)
        else []
        for name, branch in enum.items()
    }


def _object_shape(
    fields: List[Dict[str, Any]],
) -> Tuple[Dict[str, Dict[str, Any]], Dict[str, Tuple[str, List[Dict[str, Any]]]]]:
    """Precompute declared field map and selector branch map for an object-item schema."""
    declared = {str(child['name']): child for child in fields if child.get('name')}
    blocks = {
        branch: (name, branch_fields)
        for name, child in declared.items()
        for branch, branch_fields in (_selector_branches(child) or {}).items()
    }
    return declared, blocks


def _validate_object(
    key: str,
    value: Any,
    fields: List[Dict[str, Any]],
    problems: List[str],
    *,
    _shape: Optional[Tuple[Dict[str, Dict[str, Any]], Dict[str, Tuple[str, List[Dict[str, Any]]]]]] = None,
) -> None:
    """
    Check one array element whose item is a group of fields, appending any problem to ``problems``.

    Step 1: the element is an object. Step 2: it names no field the item does
    not declare (a selector's branch blocks sit beside it, named by branch).
    Step 3: every declared field validates (required included); a field that
    is itself a group is an object of its own fields, checked the same way
    (an absent one as an empty object, so its required fields count). Step 4:
    the block of the branch each selector selects is checked like a group; a
    block of a branch it does not select is refused.
    """
    if not isinstance(value, dict):
        problems.append(f'"{key}" expects object, got {type(value).__name__}')
        return
    declared, blocks = _object_shape(fields) if _shape is None else _shape
    for name in value:
        if isinstance(problems, _BoundedProblems) and problems.truncated:
            return
        if name not in declared and name not in blocks:
            problems.append(f'"{key}" has no field "{name}"; declared: {sorted(declared)}')
    for name, child in declared.items():
        if isinstance(problems, _BoundedProblems) and problems.truncated:
            return
        grouped = _group_fields(child)
        if grouped is not None:
            member = value.get(name)
            _validate_object(f'{key}.{name}', {} if member is None else member, grouped, problems)
        else:
            _validate_value(f'{key}.{name}', value.get(name), child, problems)
    for branch, (selector, branch_fields) in blocks.items():
        if isinstance(problems, _BoundedProblems) and problems.truncated:
            return
        member = value.get(branch)
        if branch != value.get(selector, default_of(declared[selector])):
            if member is not None:
                problems.append(f'"{key}.{branch}" is the block of a branch "{selector}" does not select')
            continue
        _validate_object(f'{key}.{branch}', {} if member is None else member, branch_fields, problems)


# ==== Overlay support ========================================================


class _Overlays:
    """
    What a family of views shares: the schema index and the re-resolved views.

    A family is one resolution and every view derived from it (the IGlobal's
    full and restricted views, every call's settings), so a control resolves
    each distinct selector-moving parameter map once for as long as its
    IGlobal lives. Bounded: the oldest entry goes first.
    """

    def __init__(self, index: Optional[_Schema] = None) -> None:
        """
        Start with an empty cache.

        Args:
            index: The schema's index when the resolver already built it.
        """
        self._lock = threading.Lock()
        self._index: Optional[_Schema] = index
        self._views: 'OrderedDict[str, ConfigView]' = OrderedDict()

    def index_of(self, schema: Dict[str, Any]) -> _Schema:
        """Return the schema's index, built on first use."""
        with self._lock:
            if self._index is None:
                self._index = _index_schema(schema)
            return self._index

    def get(self, key: str) -> Optional['ConfigView']:
        """Return the view cached under ``key``, or None."""
        with self._lock:
            view = self._views.get(key)
            if view is not None:
                self._views.move_to_end(key)
            return view

    def put(self, key: str, view: 'ConfigView') -> None:
        """Cache ``view`` under ``key``, dropping the oldest beyond the bound."""
        with self._lock:
            self._views[key] = view
            self._views.move_to_end(key)
            while len(self._views) > OVERLAY_CACHE_SIZE:
                self._views.popitem(last=False)


def _overlay_error(problems: Dict[str, str]) -> ConfigError:
    """
    Build the one error a refused overlay raises, naming every key.

    Args:
        problems: Key -> reason; a validator's reason already opens with the
            quoted name of the setting it checked, any other is a phrase about the key.
    """
    parts = [reason if reason.startswith('"') else f'"{key}" {reason}' for key, reason in problems.items()]
    return ConfigError('parameters: ' + '; '.join(parts), problems=problems)


# ==== Bounds named by another setting ========================================

#: The leaf member that bounds a number by another setting's value: ``"exclusiveMaximumOf": "chunk_size"``
#: means "less than the value of the reachable setting whose short name is chunk_size".
BOUND_OF_KEY = 'exclusiveMaximumOf'


def _is_number(value: Any) -> bool:
    """Whether a value is a finite JSON number (a bool is not one; an int of any size is, compared exactly)."""
    if isinstance(value, bool):
        return False
    if isinstance(value, int):
        # math.isfinite would convert it to a float, which raises OverflowError past 1e308
        return True
    return isinstance(value, float) and math.isfinite(value)


def _named(path: str, names: Optional[Mapping[str, str]]) -> Optional[str]:
    """
    What a refusal calls the setting at ``path``.

    Args:
        path: The setting's schema path.
        names: The names a caller knows the settings by, by path (``ConfigView.overlay``), or None.

    Returns:
        The path itself when ``names`` is None; else the name ``names`` gives it, None when it gives none.
    """
    return path if names is None else names.get(path)


def _bound_problems(
    values: Mapping[str, Any],
    descriptors: Mapping[str, Any],
    paths: Mapping[str, str],
    names: Optional[Mapping[str, str]] = None,
) -> Dict[str, str]:
    """
    Check every reachable leaf's ``exclusiveMaximumOf`` against the value of the setting it names.

    A rule across two settings, so it runs on the resolved values (short name -> value), after each leaf's
    own checks. The other setting is found by its short name among the REACHABLE leaves,
    which are unique by that name, so a selector's branch bounds by its own sibling. A rule whose other
    setting is not reached, or either value not a number (unset, a placeholder, refused by its own
    check), is not judged here. Both settings are named, never a value, as the fixed bounds are.

    Args:
        values: The resolved values, by short name.
        descriptors: The reachable leaves' descriptors, by short name.
        paths: The reachable leaves' schema paths, by short name.
        names: What the problem calls each setting, by path (``ConfigView.overlay``); a setting it
            gives no name is called "another setting". None calls each by its path.

    Returns:
        Short name of the bounded leaf -> the problem, which opens with its quoted name.
    """
    found: Dict[str, str] = {}
    for name, descriptor in descriptors.items():
        other = descriptor.get(BOUND_OF_KEY) if isinstance(descriptor, Mapping) else None
        if not isinstance(other, str) or other not in values or other == name:
            continue
        value, limit = values.get(name), values[other]
        if _is_number(value) and _is_number(limit) and value >= limit:
            bounded, bound = _named(paths[name], names), _named(paths[other], names)
            subject = f'"{bounded}"' if bounded else 'another setting'
            found[name] = f'{subject} must be < the value of ' + (f'"{bound}"' if bound else 'another setting')
    return found


# ==== ConfigView =============================================================


class ConfigView(Mapping):
    """
    The one object a node reads its configuration from.

    Read-only, with attribute and item access (``config.model``,
    ``settings['maxEdge']``), and SCHEMA-ONLY: a key the schema does not declare
    is an ``AttributeError``/``KeyError``, never a silent None. The view knows
    which keys are ``param``-flagged, so ``IGlobal.config`` can refuse them
    with a teaching message while ``settings`` serves them.

    ``config.node`` is the one reserved group: the node's identity as a
    read-only ``NodeInfo`` (plan 5.6.4), served by attribute, item and ``in``
    on every view, derived views included. It is a record, not a declared
    key: it is not iterated and not in ``to_dict()``.

    A view the resolver built also keeps the schema and the stored tree it
    came from, so ``overlay`` can re-resolve when a call's parameters move a
    selector (plan 5.1); the re-resolutions are cached on the view per
    distinct selector-value set and shared by every view derived from it.
    """

    __slots__ = (
        '_values',
        '_descriptors',
        '_paths',
        '_param_keys',
        '_param_paths',
        '_params',
        '_capabilities',
        '_node',
        '_refuse_params',
        '_schema',
        '_stored',
        '_shared',
        '_provider',
    )

    def __init__(
        self,
        values: Dict[str, Any],
        descriptors: Dict[str, Dict[str, Any]],
        paths: Dict[str, str],
        params: List[Dict[str, Any]],
        capabilities: int = 0,
        *,
        node: Optional[NodeInfo] = None,
        refuse_params: bool = False,
        schema: Optional[Dict[str, Any]] = None,
        stored: Optional[Dict[str, Any]] = None,
        shared: Optional['_Overlays'] = None,
        provider: str = '',
    ):
        """
        Build a view. Callers use ``resolveConfig``; this is the resolver's constructor.

        Args:
            values (dict): Flattened short name -> resolved value.
            descriptors (dict): Short name -> the leaf descriptor it came from.
            paths (dict): Short name -> the leaf's dotted path.
            params (list): The node's self-contained ``params`` descriptors;
                a leaf is a parameter when one names its path (the engine
                strips the flag from the leaf itself).
            capabilities (int): The node's PROTOCOL_CAPS bitmask.
            node (NodeInfo): The node's identity record (``config.node``);
                ``NO_NODE`` when the view has none.
            refuse_params (bool): Raise ``ConfigError`` on param-flagged keys.
            schema (dict): The resolved schema the view came from; None for
                a view built without one, which cannot move a selector.
            stored (dict): The stored config tree the view came from.
            shared (_Overlays): The schema index and the re-resolution cache
                of the view this one derives from.
            provider (str): The provider the view was resolved with - the
                argument, or the node's. A re-resolve needs it: the stored
                tree keeps the engine-written root ``type``, and skipping
                that echo is what the provider decides.
        """
        param_paths = _param_paths(params)
        object.__setattr__(self, '_values', dict(values))
        object.__setattr__(self, '_descriptors', dict(descriptors))
        # Short name -> its dot-joined path. A declared name may hold a dot ("gpt-5.2"): split a path with
        # _segments, never at every dot, or a value lands under a key no reader finds
        object.__setattr__(self, '_paths', dict(paths))
        object.__setattr__(self, '_params', list(params))
        object.__setattr__(self, '_capabilities', int(capabilities))
        object.__setattr__(self, '_node', node if node is not None else NO_NODE)
        object.__setattr__(self, '_provider', str(provider or ''))
        object.__setattr__(self, '_refuse_params', refuse_params)
        object.__setattr__(self, '_param_paths', param_paths)
        object.__setattr__(self, '_param_keys', frozenset(key for key, path in paths.items() if path in param_paths))
        object.__setattr__(self, '_schema', schema)
        object.__setattr__(self, '_stored', stored if stored is not None else {})
        object.__setattr__(self, '_shared', shared if shared is not None else _Overlays())

    # ---- Mapping protocol ------------------------------------------------

    def __getitem__(self, key: str) -> Any:
        """Return the resolved value of ``key`` (or the ``node`` record); unknown keys raise ``KeyError``."""
        if key == RESERVED_KEY:
            return self._node
        if key not in self._values:
            raise KeyError(self._unknown_message(key))
        self._refuse(key)
        return self._values[key]

    def __getattr__(self, name: str) -> Any:
        """Return the resolved value of ``name`` (or the ``node`` record); unknown keys raise ``AttributeError``."""
        if name == RESERVED_KEY:
            return self._node
        if name.startswith('_') or name not in self._values:
            raise AttributeError(self._unknown_message(name))
        self._refuse(name)
        return self._values[name]

    def __iter__(self) -> Iterator[str]:
        """Iterate the declared keys."""
        return iter(self._values)

    def __len__(self) -> int:
        """Return the number of declared keys."""
        return len(self._values)

    def __contains__(self, key: object) -> bool:
        """Return True when ``key`` is a declared key of the active branch, or the ``node`` record."""
        return key == RESERVED_KEY or key in self._values

    def __repr__(self) -> str:
        """Show the declared keys without forcing any refusal."""
        return f'ConfigView({sorted(self._values)})'

    # ---- Read-only --------------------------------------------------------

    def __setattr__(self, name: str, value: Any) -> None:
        """Refuse writes: the view is a snapshot the node never edits."""
        raise TypeError(f'ConfigView is read-only; cannot set "{name}"')

    def __delattr__(self, name: str) -> None:
        """Refuse deletes."""
        raise TypeError(f'ConfigView is read-only; cannot delete "{name}"')

    def __setitem__(self, key: str, value: Any) -> None:
        """Refuse writes."""
        raise TypeError(f'ConfigView is read-only; cannot set "{key}"')

    def __delitem__(self, key: str) -> None:
        """Refuse deletes."""
        raise TypeError(f'ConfigView is read-only; cannot delete "{key}"')

    # ---- What the view knows ----------------------------------------------

    @property
    def param_keys(self) -> frozenset:
        """The keys of this view flagged ``param`` in the schema: readable only through ``settings``."""
        return self._param_keys

    @property
    def param_paths(self) -> frozenset:
        """The paths of every ``param``-flagged leaf of the schema, whichever branch holds it."""
        return self._param_paths

    @property
    def params(self) -> List[Dict[str, Any]]:
        """The node's self-contained ``params`` descriptors, as the engine emitted them."""
        return list(self._params)

    @property
    def capabilities(self) -> int:
        """The node's PROTOCOL_CAPS bitmask (test bits with ``caps & PROTOCOL_CAPS.X``)."""
        return self._capabilities

    def path_of(self, key: str) -> str:
        """Return the dotted schema path of a short key."""
        if key not in self._paths:
            raise KeyError(self._unknown_message(key))
        return self._paths[key]

    def descriptor_of(self, key: str) -> Dict[str, Any]:
        """Return the leaf descriptor a short key resolved from."""
        if key not in self._descriptors:
            raise KeyError(self._unknown_message(key))
        return dict(self._descriptors[key])

    def leaf_path(self, key: str) -> Optional[str]:
        """
        Return the schema path of a leaf named by ``key``, whichever branch holds it.

        Args:
            key: A leaf path (``service.customerId``), a short key of this
                view, or a short name exactly one leaf of the schema carries.

        Returns:
            The path, or None when ``key`` names no leaf (or an ambiguous short name).
        """
        index = self._index()
        if index is None:
            return self._paths.get(key) if key in self._paths else (key if key in self._paths.values() else None)
        if key in index.leaves:
            return key
        if key in self._paths:
            return self._paths[key]
        matches = [path for path, leaf in index.leaves.items() if leaf.name == key]
        return matches[0] if len(matches) == 1 else None

    def leaf_default(self, key: str) -> Any:
        """
        Return the default of a leaf named by ``key``, whichever branch holds it (:func:`default_of`).

        Args:
            key: A leaf path, a short key of this view, or a short name exactly one leaf carries.

        Returns:
            The value the leaf takes when nothing is stored for it; None when ``key`` names no leaf or the
            leaf declares no default.
        """
        index = self._index()
        path = self.leaf_path(key)
        if path is None:
            return None
        if index is not None and path in index.leaves:
            return default_of(index.leaves[path].descriptor)
        return default_of(self._descriptors[self._short(path)]) if self._short(path) in self._descriptors else None

    def to_dict(self) -> Dict[str, Any]:
        """Return a plain copy of every value, bypassing refusals (framework use)."""
        return dict(self._values)

    # ---- Derived views ----------------------------------------------------

    def restricted(self, *, refuse_params: bool) -> 'ConfigView':
        """Return the same values behind the node-facing refusal of ``IGlobal.config``."""
        return ConfigView(
            self._values,
            self._descriptors,
            self._paths,
            self._params,
            self._capabilities,
            node=self._node,
            refuse_params=refuse_params,
            schema=self._schema,
            stored=self._stored,
            shared=self._shared,
            provider=self._provider,
        )

    def overlay(self, params: Optional[Mapping[str, Any]], names: Optional[Mapping[str, str]] = None) -> 'ConfigView':
        """
        Return a view with the caller's parameters applied (plan 5.1).

        ``params`` is the server-filtered map for this node, keyed by the leaf
        path (``service.customerId``) or a short name. Only ``param``-flagged
        leaves may be overlaid, each value validated against its leaf (an
        array's elements against its item). Selector parameters apply FIRST:
        a value that is none of the selector's choices is refused by the
        selector's name; otherwise the view is RE-RESOLVED against the schema
        (``resolveConfig(schema, config + selectors)``), cached per distinct
        selector-value set, so the branch leaves a call reaches are the ones its
        selector values select; a leaf no branch of the call reaches is
        refused. Anything the server filter should have refused raises a
        ``ConfigError`` whose ``problems`` name each key.

        Args:
            params: The node's admitted parameters, or None.
            names: What the reasons in ``problems`` call each setting, by its
                schema path: the public names a pipeline's ``parameters`` map
                gives them, for a caller who never sees the paths. A setting
                the caller supplied that it does not name is called by the
                caller's key; any other setting it does not name is not named
                at all, and the resolver's own sentence for a branch that does
                not resolve, which names settings by their paths, is left out.
                None (the node's own view) calls every setting by its path.

        Returns:
            ConfigView: The call's effective configuration, never refusing.

        Raises:
            ConfigError: A key that is not a parameter, a value that does not
                fit, a selector value that is none of its choices or whose
                branch does not resolve, or a leaf the call's branch set does
                not reach.
        """
        if not params:
            return self._with_values(self._values)

        # Step 1: each key names a param-flagged leaf and its value fits the leaf
        index = self._index()
        problems: Dict[str, str] = {}
        values_by_path: Dict[str, Any] = {}
        target_of: Dict[str, str] = {}
        label_of: Dict[str, str] = {}
        for target, value in params.items():
            path = self.leaf_path(str(target))
            if path is None:
                problems[str(target)] = 'is not a config key of this node'
                continue
            if path not in self._param_paths:
                problems[str(target)] = 'is not a parameter of this node'
                continue
            if value is None:
                continue
            # The name a reason gives this setting: its path, or the caller's name for it
            label = _named(path, names) or str(target)
            descriptor = index.leaves[path].descriptor if index is not None else self._descriptors[self._short(path)]
            # Refuse oversized arrays before _thawed() deep-copies their elements
            if descriptor.get('type') == 'array' and isinstance(value, (list, tuple)):
                limit = descriptor.get('maxItems', _MAX_ARRAY_ITEMS)
                if len(value) > limit:
                    problems[str(target)] = f'"{label}" must have at most {limit} items'
                    continue
            # A frozen caller's value arrives as read-only views; the view
            # keeps a plain private copy
            value = _thawed(value)
            found = _BoundedProblems()
            _validate_value(label, value, descriptor, found, setting=True)
            if found:
                problems[str(target)] = found.format()
                continue
            values_by_path[path] = _as_declared(value, descriptor)
            target_of[path] = str(target)
            label_of[path] = label
        if problems:
            raise _overlay_error(problems)

        # Step 2: selector values first. A value that is none of its selector's
        # choices (an empty one passes the leaf's own check) is refused by the
        # selector's name, as the resolver words it; any other re-resolves the
        # view with the call's values, so the branches it reaches are the call's
        selectors = [path for path in values_by_path if index is not None and path in index.selectors]
        for path in selectors:
            branches = index.selectors[path].branches
            if values_by_path[path] not in branches:
                problems[target_of[path]] = (
                    f'"{label_of[path]}" is set to a value that is not one of its options {list(branches)}'
                )
        if problems:
            raise _overlay_error(problems)
        if selectors:
            base = self._reresolved(values_by_path, selectors, [target_of[path] for path in selectors], names)
        else:
            base = self

        # Step 3: every leaf must be reachable under the call's branch set;
        # apply all call values (selector-cached base views do not hold per-call scalars)
        shorts = {path: short for short, path in base._paths.items()}
        values = dict(base._values)
        for path, value in values_by_path.items():
            short = shorts.get(path)
            if short is None:
                problems[target_of[path]] = 'is under a branch this call does not select'
                continue
            values[short] = value
        if problems:
            raise _overlay_error(problems)
        # Step 4: a bound one setting takes from another holds on the call's values too. Each problem is keyed by
        # the parameter the caller supplied, as the checks above key theirs: the bounded one, else the bound
        called = None if names is None else {**names, **label_of}
        for name, reason in _bound_problems(values, base._descriptors, base._paths, called).items():
            path, other = base._paths[name], base._paths.get(base._descriptors[name].get(BOUND_OF_KEY))
            problems[target_of.get(path) or target_of.get(other) or path] = reason
        if problems:
            raise _overlay_error(problems)
        return base._with_values(values)

    # ---- Internals --------------------------------------------------------

    def _with_values(self, values: Dict[str, Any]) -> 'ConfigView':
        """Clone with ``values`` and no refusal (settings never refuses); the node record, the provider and the schema stay."""
        return ConfigView(
            values,
            self._descriptors,
            self._paths,
            self._params,
            self._capabilities,
            node=self._node,
            schema=self._schema,
            stored=self._stored,
            shared=self._shared,
            provider=self._provider,
        )

    def _index(self) -> Optional[_Schema]:
        """Return the schema index, built once per family of views; None without a schema."""
        if self._schema is None:
            return None
        return self._shared.index_of(self._schema)

    def _short(self, path: str) -> str:
        """Return the short key of a path of this view."""
        for short, own in self._paths.items():
            if own == path:
                return short
        return path

    def _reresolved(
        self,
        values_by_path: Dict[str, Any],
        selector_paths: List[str],
        selector_targets: List[str],
        names: Optional[Mapping[str, str]] = None,
    ) -> 'ConfigView':
        """
        Return the view resolved again with the call's selectors in the stored tree (cached).

        Args:
            values_by_path: The validated parameter values by leaf path.
            selector_paths: The selector leaf paths present in ``values_by_path``.
            selector_targets: The caller's keys of the selectors among them,
                named when the branch they select does not resolve.
            names: The overlay's ``names``. Given, the reason for a branch that
                does not resolve leaves out the resolver's sentence, which
                names settings by their paths.

        Returns:
            ConfigView: The re-resolved view, never refusing.

        Raises:
            ConfigError: The selected branch does not resolve (a required
                leaf without a value, for one).
        """
        index = self._index()
        selector_values = {path: values_by_path[path] for path in selector_paths}
        key = json.dumps(sorted(selector_values.items()), default=repr)
        cached = self._shared.get(key)
        if cached is not None:
            return cached

        has_non_selectors = len(values_by_path) > len(selector_values)
        fallback_key: Optional[str] = None
        if has_non_selectors:
            fallback_key = json.dumps(
                [sorted(selector_values.items()), sorted(p for p in values_by_path if p not in selector_values)],
                default=repr,
            )
            cached = self._shared.get(fallback_key)
            if cached is not None:
                return cached

        def _resolve_with(overrides: Dict[str, Any]) -> 'ConfigView':
            # The stored tree with the call's values written at their paths,
            # resolved exactly as the control's own config was
            merged = copy.deepcopy(self._stored)
            for path, value in overrides.items():
                _set_path(merged, _segments(path, index), copy.deepcopy(value))
            # WITH THE PROVIDER THE FIRST RESOLVE HAD. The stored tree keeps the
            # engine-written root "type" (the view holds the caller's config as
            # it is), and whether that echo is skipped or refused as an unknown
            # key is what the provider decides. The server resolves with the
            # provider and NO node, so without it here a call that moves a
            # selector was refused on a node whose own resolution takes the same
            # config and the same value
            view = resolveConfig(
                self._schema,
                merged,
                node=self._node,
                provider=self._provider,
                _indexed=index,
            )
            # The re-resolved view keeps the schema and the stored tree, and shares
            # the cache of the view it derives from
            return ConfigView(
                view._values,
                view._descriptors,
                view._paths,
                view._params,
                view._capabilities,
                node=view._node,
                schema=self._schema,
                stored=self._stored,
                shared=self._shared,
                provider=self._provider,
            )

        def _unresolved(e: ConfigError) -> ConfigError:
            # The resolver's sentence names settings by their paths: told only where paths are the names
            reason = 'selects a branch that does not resolve' + ('' if names is not None else f': {e}')
            return _overlay_error({target: reason for target in selector_targets})

        try:
            derived = _resolve_with(selector_values)
        except ConfigError as e:
            # A newly selected branch may declare a required param leaf with no
            # stored/default value that this call supplies alongside the selector.
            if not has_non_selectors or fallback_key is None:
                raise _unresolved(e)
            try:
                derived = _resolve_with(values_by_path)
            except ConfigError as e2:
                raise _unresolved(e2)
            self._shared.put(fallback_key, derived)
            return derived

        self._shared.put(key, derived)
        return derived

    def _refuse(self, key: str) -> None:
        """Raise the teaching error for a key this view must not serve."""
        if self._refuse_params and key in self._param_keys:
            raise ConfigError(
                f'"{key}" is a parameter; read it from self.settings in IInstance. '
                'IGlobal.config holds only the values of the control, not of one call.'
            )

    def _unknown_message(self, key: str) -> str:
        """Compose the schema-only miss message."""
        return f'"{key}" is not a config key of this node; declared keys: {sorted(self._values)}'


# ==== Resolver ===============================================================


def _flatten_conn_config(
    conn_config: Any, prefix: str, indexed: _Schema, out: Dict[str, Any], problems: List[str]
) -> None:
    """Walk the stored tree, recording leaf values by path and reporting keys the schema has no place for."""
    if not isinstance(conn_config, dict):
        if conn_config is not None:
            problems.append(f'"{prefix.rstrip(".")}" must be a group of settings, got {type(conn_config).__name__}')
        return
    for key, value in conn_config.items():
        if isinstance(problems, _BoundedProblems) and problems.truncated:
            return
        path = f'{prefix}{key}'
        if '.' in key and key not in indexed.children.get(prefix.rstrip('.'), ()):
            # Several segments written as one flat dotted key ("cloud.apikey":
            # ..., or "cloud.auth": {...}) are not what any reader addressed by
            # path descends to: each walks object by object, so the value under
            # a flat key is never reached and the setting reads as missing.
            # Only the nested shape is accepted; a dotted key that IS a declared
            # child name (a branch block such as "gpt-5.2") is a single segment
            # and passes.
            #
            # The sealing walk was the reader this rule was first written for,
            # and a flat key left its secret unsealed in the saved pipeline.
            # That walk is gone; the rule stays, because the resolver below is
            # addressed by path in exactly the same way.
            problems.append(f'config key "{path}" must be written nested, not as one dotted key')
            continue
        if (
            prefix
            and key not in indexed.children.get(prefix.rstrip('.'), ())
            and (path in indexed.leaves or path in indexed.prefixes)
        ):
            # The dot-joined path spells a declared one, but this level holds no such key: the tree is split at a
            # dot inside a declared name ("gpt-5" > "2" for the branch "gpt-5.2"), which no reader by key finds
            problems.append(f'unknown config key "{path}"')
            continue
        if path in indexed.leaves:
            out[path] = value
        elif not prefix and key in SERVER_KEYS:
            # The server's value, or the connection's name the server reads.
            # The schema declares nothing of either name at the root (refused
            # at load), so such a prefix only leads to a dotted name such as
            # "credential.v1", never to this key
            continue
        elif path in indexed.prefixes:
            if value is None:
                continue
            _flatten_conn_config(value, f'{path}.', indexed, out, problems)
        elif not prefix and (key in EDITOR_OWNED_KEYS or key in LEGACY_ENGINE_KEYS):
            continue
        else:
            problems.append(f'unknown config key "{path}"')


def _declares_root_block(properties: Any, name: str) -> bool:
    """
    Whether a schema's root holds a value under ``name``: a setting, a group, or a selector's choice with properties.

    A root selector's choice of that name with no properties stores nothing under its name, so it holds no value
    there.

    Args:
        properties: The resolved schema's root ``properties``.
        name: The root key.

    Returns:
        True when something at the root would be stored under ``name``.
    """
    for prop in properties if isinstance(properties, list) else []:
        if not isinstance(prop, dict):
            continue
        enum = prop.get('enum')
        if prop.get('name') == name or prop.get('path') == name:
            return True
        if isinstance(enum, dict) and isinstance(enum.get(name), dict) and enum[name].get('properties'):
            return True
        # A group with no name keeps its children at the level it sits on
        if not prop.get('name') and isinstance(prop.get('properties'), list) and not isinstance(enum, dict):
            if _declares_root_block(prop['properties'], name):
                return True
    return False


def _secret_settings(properties: Any, prefix: str = '') -> List[str]:
    """
    The path of every setting marked ``"secret": true`` that ``properties`` declare, at any depth.

    Groups, every branch of a selector (selected or not) and an array's item (``item`` or ``items``) are all
    walked: a secret anywhere in a node's settings is one. A leaf is named by its resolved ``path``, or by
    ``prefix`` and its name when it has none.

    Args:
        properties: The resolved schema's ``properties`` (a node's settings, never its connection's fields).
        prefix: The dotted prefix of the level walked.

    Returns:
        The paths, in declaration order, each once.
    """
    found: List[str] = []
    for prop in properties if isinstance(properties, list) else []:
        if not isinstance(prop, dict):
            continue
        name = prop.get('name') or ''
        path = prop.get('path') or f'{prefix}{name}'
        enum = prop.get('enum')
        inner: List[str] = [path] if prop.get('secret') is True else []
        if isinstance(prop.get('properties'), list) and not isinstance(enum, dict):
            inner += _secret_settings(prop['properties'], f'{path}.' if name else prefix)
        if isinstance(enum, dict):
            # A selector's branches resolve at its own level
            for branch, body in enum.items():
                if isinstance(body, dict):
                    inner += _secret_settings(body.get('properties'), f'{_parent_prefix(path)}{branch}.')
        # An array's item: the engine expands "item"; an "items" is passed through as written, flags included
        for member in ('item', 'items'):
            if isinstance(prop.get(member), dict):
                inner += _secret_settings([prop[member]], f'{path}[].')
        # A hoisted leaf is emitted in every branch at one path: named once
        for each in inner:
            if each not in found:
                found.append(each)
    return found


def resolveConfig(
    schema: Dict[str, Any],
    connConfig: Any,
    node: Optional[NodeInfo] = None,
    *,
    provider: str = '',
    _copy_stored: bool = True,
    _indexed: Optional[_Schema] = None,
) -> ConfigView:
    """
    Resolve a node's stored configuration against its engine-resolved schema.

    Args:
        schema (dict): The resolved service schema (``engLib.getServiceSchema``):
            ``properties`` with a ``path`` on every leaf, ``params`` descriptors,
            and the node's ``capabilities`` bitmask.
        connConfig (dict): The node's config as the pipeline stores it, a tree
            addressed by the leaf paths. Native: the owned dict the engine
            hands the control's IGlobal.
        node (NodeInfo): The node's identity, served as ``config.node``.
        provider (str): The component's provider, for a resolve with no ``node`` (the server's): the value of an
            engine-written root ``type`` the resolver skips (``ENGINE_TYPE_KEY``). Defaults to ``node.provider``.

    Returns:
        ConfigView: Defaults + stored values, validated and flattened to the active branch.

    Raises:
        ConfigError: A leaf named ``node`` (the reserved identity record), a
            root setting, group or branch named ``credential`` (the server's
            key), a root setting or group named ``connection`` or a root
            selector's choice of that name declaring properties (the
            connection's name lives there), a setting marked ``secret`` at
            any depth (a secret is a field of the node's connection, never a
            setting), an unknown key, a selector value with no branch, a
            type/range/enum/required/length violation on a reachable leaf, or
            two reachable leaves sharing a short name. Every problem found is
            listed in the one message.
    """
    if not isinstance(schema, dict):
        raise ConfigError('schema must be a dict')
    indexed = _indexed if _indexed is not None else _index_schema(schema)
    problems = _BoundedProblems()

    # Step 0: the reserved names. A leaf called "node" would shadow the identity
    # record on every view, so the services.json that declares one is refused
    # at load, whatever its stored values
    service = (
        schema.get('title')
        or schema.get('type')
        or provider
        or (node.provider if node is not None else '')
        or 'this node'
    )
    for path, leaf in indexed.leaves.items():
        if leaf.name == RESERVED_KEY:
            raise ConfigError(
                f'"{path}" in the services.json of {service!s} declares a leaf named "{RESERVED_KEY}": '
                f'that name is reserved for the node identity record (config.{RESERVED_KEY})'
            )

    # The server's keys. The server writes a credentialed node's value at the
    # root under CREDENTIAL_KEY and refuses a pipeline that stores the key
    # itself, and it reads the connection's name from CONNECTION_KEY, so a
    # root leaf, group or branch block of either name could never hold a value
    # of its own: it would read the server's value or the name as a setting.
    # Refused at load like "node"; the same name deeper down is the node's
    # own. The root's declared children by exact name, never the prefixes: a
    # branch named "credential.v1" is one segment, not a "credential" block.
    # A root selector's choice named "connection" that declares no properties
    # stores nothing under that key, so it is no collision and is allowed
    whose = {
        CREDENTIAL_KEY: "that key is the server's, which puts a node's resolved credential under it",
        CONNECTION_KEY: 'that key names the connection the node runs on, which the server reads',
    }
    for reserved in SERVER_KEYS:
        declared = reserved in indexed.leaves or reserved in indexed.children.get('', ())
        if declared and reserved == CONNECTION_KEY:
            declared = _declares_root_block(schema.get('properties'), reserved)
        if declared:
            raise ConfigError(
                f'The services.json of {service!s} declares "{reserved}" at the root of its settings: {whose[reserved]}'
            )

    # No secret is a node setting: a key, token or password is a field of the
    # node's connection, which the server keeps in the keyring, never a value
    # the pipeline stores. A setting marked "secret" anywhere in the settings
    # (a group, any selector branch, an array item) refuses the service at
    # load, whatever its stored values. The connection's own fields are the
    # schema's "credentials", never its "properties", so none is read here
    secrets = _secret_settings(schema.get('properties'))
    if secrets:
        named = ', '.join(f'"{path}"' for path in secrets)
        settings = 'settings' if len(secrets) > 1 else 'setting'
        raise ConfigError(
            f'The services.json of {service!s} declares the secret {settings} {named}: a secret belongs in the '
            'node\'s connection (a field of its "credentials" block), never in its own settings'
        )

    # Step 1: the stored tree, by path. Unknown keys are reported here. A root
    # "type" the engine wrote on a node that declares none is left out of the
    # walk (a new dict, so the caller's tree is not changed); any other value of
    # it is walked, and refused as the unknown key it is
    tree = connConfig or {}
    owner = provider or (node.provider if node is not None else '')
    if (
        isinstance(tree, dict)
        and ENGINE_TYPE_KEY in tree
        and ENGINE_TYPE_KEY not in indexed.children.get('', ())
        and (tree[ENGINE_TYPE_KEY] is None or (owner and tree[ENGINE_TYPE_KEY] == owner))
    ):
        tree = {key: value for key, value in tree.items() if key != ENGINE_TYPE_KEY}
    stored: Dict[str, Any] = {}
    _flatten_conn_config(tree, '', indexed, stored, problems)
    if problems.truncated:
        raise ConfigError(problems.format())

    # Step 2: the effective value of every path - stored non-None wins over the default (default_of: never a
    # deprecated choice).
    def value_of(path: str) -> Any:
        leaf = indexed.leaves[path]
        if leaf.descriptor.get('type') == 'constant':
            return leaf.descriptor.get('default')
        value = stored.get(path)
        return default_of(leaf.descriptor) if value is None else value

    # Step 3: reachability. A path under a branch is reachable when its selector
    # is reachable and holds that branch; a hoisted leaf is under no branch.
    reach_cache: Dict[str, bool] = {}

    def reachable(path: str) -> bool:
        if path in reach_cache:
            return reach_cache[path]
        owner = indexed.branch_of(path)
        if owner is None:
            result = True
        else:
            selector, branch = owner
            result = reachable(selector.path) and value_of(selector.path) == branch
        reach_cache[path] = result
        return result

    # Step 4: a reachable selector must point at a branch that exists.
    for selector in indexed.selectors.values():
        if not reachable(selector.path):
            continue
        choice = value_of(selector.path)
        if choice not in selector.branches:
            problems.append(
                f'"{selector.path}" is set to a value that is not one of its options {list(selector.branches)}'
            )

    # Step 5: a stored key under a branch that is not selected is TOLERATED -
    # kept in the stored tree, not validated, not flattened - so switching the
    # selector back finds the other branch's values intact. Only a key the
    # schema does not declare at all (step 1) is an error.

    # Step 6: validate every reachable leaf and flatten to its short name.
    values: Dict[str, Any] = {}
    descriptors: Dict[str, Dict[str, Any]] = {}
    paths: Dict[str, str] = {}
    for path, leaf in indexed.leaves.items():
        if problems.truncated:
            break
        if not reachable(path):
            continue
        value = value_of(path)
        # A constant resolves to its default whatever is stored, so the STORED value is what is checked. Not the
        # root "type": that key is the engine's (it loads a source by it), and the pipeline's own checks judge it
        # with a sentence of their own (a source's type that is not its node's full name)
        checked = value
        if leaf.descriptor.get('type') == 'constant':
            checked = None if path == ENGINE_TYPE_KEY else stored.get(path)
        _validate_value(path, checked, leaf.descriptor, problems, setting=True)
        if problems.truncated:
            break
        name = leaf.name
        if name in paths:
            problems.append(f'"{path}" and "{paths[name]}" both resolve to "{name}"; one of them must be renamed')
            continue
        values[name] = value
        descriptors[name] = leaf.descriptor
        paths[name] = path

    # Step 7: the bounds one setting takes from another, on the values every leaf above resolved to
    # (append, not extend: extend would bypass _BoundedProblems' cap)
    for problem in _bound_problems(values, descriptors, paths).values():
        problems.append(problem)

    if problems:
        raise ConfigError(problems.format())

    # As each leaf declares it: a whole-number float on an integer leaf is the int the node reads. Only a valid
    # configuration is converted, so a refused one is never walked past its refusal (a list over maxItems included)
    for name, value in values.items():
        values[name] = _as_declared(value, descriptors[name])

    capabilities = schema.get('capabilities')
    if not isinstance(capabilities, int) or isinstance(capabilities, bool):
        capabilities = 0
    params = schema.get('params')
    if not isinstance(params, list):
        params = []

    # The view keeps the schema and its own copy of the stored tree, so a
    # call whose parameters move a selector re-resolves from them (plan 5.1)
    return ConfigView(
        values,
        descriptors,
        paths,
        params,
        capabilities,
        node=node,
        schema=schema,
        stored=(copy.deepcopy(connConfig) if _copy_stored else connConfig) if isinstance(connConfig, dict) else {},
        shared=_Overlays(indexed),
        # The EFFECTIVE provider, so a re-resolve of the stored tree reads
        # the root "type" exactly as this resolve read it
        provider=owner,
    )
