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
Convert a pipeline written against the OLD node-config format to the current one.

Plan 5.6.8. The old ``services.json`` format stored a component's config as
``{"profile": "<name>", "<name>": {...}}`` or as flat keys, and the old
``Config.getNodeConfig`` merged them over the profile's defaults. The current
format stores a path-addressed tree (plan 5.6.2): selector value at its path,
branch leaves under the branch value, hoisted leaves at the root, defaults
never written. The resolver rejects every key it does not declare, so an old
pipe fails at validate, start and publish with the key named. This module
rewrites it instead, at those same doors, from the ``legacy`` block each
pre-existing node definition carries (``tools/legacy_blocks.py``).

Per component, in order:
    1. DETECT. A config the resolver accepts is current. One it rejects is old
       only when it carries a signal of the old format: the old selector key
       (when the new selector has another name), a profile-named block, a key
       the legacy block lists, an old editor stamp with no leaf, or a branch
       leaf written flat at the root. Anything else is a current config with a
       mistake, which stays the resolver's error. A config that resolves once
       its ``legacy.dropped`` keys are removed (bare or profile-qualified) is
       CURRENT too, written before the node lost those keys (a pipe saved
       while an LLM node still took its ``apikey``): those keys go, with one
       warning naming them, and nothing else is converted.
    2. FLATTEN the old way. The profile is the stored ``profile`` key, else the
       old default; its values come first, overlaid by the profile-named block
       and then the top-level keys (the old ``overlay_top_level`` rule). A
       value that came only from the profile is written when it differs from
       the new default (the old run used it), and is never an error.
    3. BRANCH. Every selector of the new schema (root and nested) gets a
       branch. The primary selector (the first at the root) takes, in order:
       the user's own value for it (an old flat ``authType``, a rename that
       targets it), the branch ``legacy.selectedBy`` names for a key the user
       set to a value other than the profile's (the one branch where that key
       still takes effect), ``legacy.profileMap``, the profile name, the profile's own
       value for it (an LLM profile's ``model``), the branch whose leaves fit,
       the schema default for the generic profile, a branch named in the
       profile's ``migration`` text, and for an LLM node ``custom`` with
       ``customModel`` = the profile's model (a warning). Every other selector
       takes the user's or the profile's value for it, else its default. An
       unmappable profile is an error.
    4. PLACE each key at the new schema's path for the chosen branches, after
       ``legacy.renamed`` and ``legacy.credential``; hoisting is already in the
       path the engine emits. An old nested group is expanded into its dotted
       keys before the branch is chosen (``auth: {enabled: true}`` drives the
       ``auth`` selector like ``auth.enabled`` would). An open group (no
       declared members) is placed whole. A key of a switched-away branch stays
       under that branch, as does an inactive block that names a real branch,
       its keys dropped, renamed and placed by the same rules, and any key it
       holds that the schema has no place for removed: one warning names
       every key removed from such blocks (an old ``apikey`` among them).
    5. DROP AND WARN. ``legacy.dropped`` keys (bare or profile-qualified) and
       profile metadata go silently; so do the old editor's stamps and the
       deleted combo sub-blocks (with a warning); a constant keeps its marker
       value and loses a stale override with a warning; a value equal to the
       new default is omitted, and so is an empty string, except on a setting
       the node's ``legacy.keepEmpty`` names, in a branch that takes effect,
       whose default is not empty: there the old node ran on the empty string
       (the old merge kept it over the default), so it is written out
       (``_Component._keeps_empty``); a whole float becomes an integer and an
       out-of-range number is clamped, with a warning.
    6. REFUSE, NEVER GUESS. A user key that is none of the above is an error
       naming the component, the key and the candidates. The converted config
       must resolve; a resolver error is reported as the component's error.

A ``legacy.dropped`` entry is a key, dropped always, or ``{"key": ..., "when":
{...}}``, dropped only where its ``when`` holds (D15): the grammar of a
credentials block's ``when`` (root settings that are no parameter, a list of
texts or null each), decided by the same function
(``task_credentials.when_holds``), on the config as stored when it is
current and as FLATTEN reads it when it is old (an old pipe holds its values
in a profile block). Where it is false the key is a setting like any other:
it is placed and kept, it is no sign of the old format, and no
``legacy.warn`` notice names it (``_Component.settle_dropped``).

Before any of that, ``legacy.refuse`` (E3a): a node that now reaches only its
provider's own API refuses, with its own fixed message, a stored config saved
against another endpoint (a self-hosted profile, a custom server URL), current
or old, rather than dropping the endpoint and running on the provider.

Before any of that, a ``secureParameters`` block an earlier version sealed
(at the config root, in the selected profile's block, or in the ``parameters``
group) is removed unopened, for every component whether or not anything else
of it converts, with one warning naming the component and the settings it
listed that have no plain value beside it, never a value (none when every one
has): neither the server nor the conversion reads such a block, and its
settings belong in the node's credentials (``_drop_sealed``).

After it, ``legacy.scopeFromPaths`` (E5 D2): a store node whose credential
scope is a field of its own (``containers``, ``buckets``) has that field
filled from the first segment of each of its paths when the pipe sets none,
with a warning naming what was derived; a path outside a scope the pipe does
set is refused, and so is every path when that scope cannot be read as names.

Between the two, ``legacy.doorScope`` (R7 §7.6): a RocketRide database node
(rocketride_sql, rocketride_vector, rocketride_graph) that named its database
by ``scope`` (``org``, ``team``, ``user``) and a ``target`` id now names a
scope word its door takes. The rule ``{"scope": "<key>", "target": "<key>"}``
names the key the scope is stored at and the old target key. It applies to a
current config and an old one alike, since the resolver does not hold a
string to its schema ``pattern`` and an old value would resolve as current:
``org`` becomes ``@org``, ``team`` ``@team`` and ``user`` ``@me``, an empty
(or blank) scope becomes ``@org`` (the old nodes read an empty scope as the
org's), an empty target is removed, all with one warning that says what the
new word names, and every later step reads the
rewritten config. A team's id as the target becomes the id form
``=team/<tid>``; any other target that names a database (a
person's id, or one beside ``org``), or a team id no scope can carry, is
refused with a sentence naming the fix.
A malformed rule refuses the component, as a malformed ``scopeFromPaths``
rule does.

Then ``legacy.clamped``: a list of root numeric keys whose stored value an
older node took past today's bounds (``max_execute_rows`` past 25,000 on the
database and graph nodes). Before anything resolves the config, each listed
key's root value outside its schema's ``minimum``/``maximum`` is set to the
nearest bound, with the conversion's own clamp warning naming the old value
and the bound (``_Component.clamp``). Nothing else changes: the config then
goes the usual way, and every other value, any other out-of-range number
included, is still the resolver's to judge. A value in an old profile block
is clamped by the conversion as before. An entry that is no bounded numeric
root leaf is skipped; CI checks every shipped rule (``clamped_rule_problems``).

Pipeline level: a string component id must be one dot-free segment (B5);
deleted providers (``autopipe``, ``remote``, ``vectorizer``) are errors; an
unknown provider is the engine's structural error and is left alone; missing
component and pipeline names are filled only when a conversion happened, and
reported otherwise. A component takes the node's title; the pipeline takes
the caller's name hint (the IDE's file name), else its ``project_id``, else
``Pipeline``, never a GUID: an old pipe's GUID id is no name for a person.

The server returns the converted text only; nothing is written back here. The
module imports stdlib-only: the engine is imported where it is used, so the
saas hermetic test harness can load it by file with no engine present.
"""

from __future__ import annotations

import copy
import math
import re
from dataclasses import dataclass, field
from typing import Any, Callable, Dict, Iterable, Iterator, List, Mapping, Optional, Set, Tuple
from urllib.parse import urlsplit, urlunsplit

from .address import SEGMENT_PATTERN
from .pipeline import ALLOWED_ENV_PREFIX
from .pipeline import PLACEHOLDER as ENV_PLACEHOLDER

# ============================================================================
# Constants
# ============================================================================

#: Providers the hard break removed (plan 12 D, B25/B26); their pipelines are
#: rewritten by hand, never converted.
DELETED_PROVIDERS = frozenset({'autopipe', 'vectorizer', 'remote', 'remote_server'})

#: Keys the old profile blocks carried that were never node config.
PROFILE_METADATA = frozenset(
    {'title', 'capabilities', 'deprecated', 'deprecatedBy', 'migration', 'modelSource', 'tokens'}
)

#: Keys at the root of a component config the resolver treats as not the node's.
OWNED_KEYS = frozenset({'name'})

#: What the OLD editor stamped on every component config: the source markers,
#: the per-node ``parameters`` stub and the form's own toggles. Kept where the
#: new schema declares them (as constants), dropped silently where it does not.
OLD_EDITOR_STAMPS = frozenset({'hideForm', 'mode', 'type', 'parameters', 'show_advanced', 'advanced_mode'})

#: The deleted sub-provider ("combo") blocks a store or vectorizer carried
#: (plan 12 D): a dict under one of these names has no new home.
COMBO_BLOCKS = frozenset({'embedding', 'store', 'preprocessor'})

#: A property type whose stored value is the node's, not the user's.
CONSTANT_TYPE = 'constant'

#: The branch an LLM node converts an unmappable profile to, carrying the
#: old model id in this leaf (plan 5.6.8, best effort).
CUSTOM_BRANCH = 'custom'
CUSTOM_MODEL_LEAF = 'customModel'

#: A GUID as the editors mint pipeline ids (8-4-4-4-12 hex digits). An id of
#: this shape is never a pipeline's name (plan 5.6.8).
GUID_PATTERN = re.compile(r'[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}')

#: The name a nameless pipeline takes when neither the hint nor its id is a name.
DEFAULT_PIPELINE_NAME = 'Pipeline'

# ============================================================================
# Types
# ============================================================================

SchemaLookup = Callable[[str], Tuple[Optional[Dict[str, Any]], Optional[Dict[str, Any]]]]


@dataclass
class ConvertResult:
    """What ``convert_pipeline`` returns: the pipeline to use, and what it did."""

    pipeline: Dict[str, Any]
    warnings: List[Dict[str, Any]] = field(default_factory=list)
    errors: List[Dict[str, Any]] = field(default_factory=list)
    touched: bool = False
    # Each sealed-block notice among the warnings: (its entry, the component's label, the settings lost as
    # the notice lists them, or None when the block listed none readably), so a publish can say it in its own words
    sealed: List[Tuple[Dict[str, Any], str, Optional[str]]] = field(default_factory=list)

    @property
    def ok(self) -> bool:
        return not self.errors

    def as_body(self) -> Dict[str, Any]:
        """The DAP body shape: ``{pipeline, warnings, errors, touched}``."""
        return {
            'pipeline': self.pipeline,
            'warnings': list(self.warnings),
            'errors': list(self.errors),
            'touched': self.touched,
        }


@dataclass
class _Leaf:
    name: str
    path: str
    descriptor: Dict[str, Any]
    open_group: bool = False  # a group with no declared members: placed whole


@dataclass
class _Selector:
    name: str
    path: str
    default: Any
    branches: Dict[str, Dict[str, _Leaf]]  # branch -> short name -> leaf (nested selectors excluded)


@dataclass
class _Plan:
    """The new schema, indexed for one component: root leaves and every selector, root or nested."""

    root_leaves: Dict[str, _Leaf]
    selectors: List[_Selector]  # the first is the PRIMARY one (the first at the root)
    groups: Set[str] = field(default_factory=set)  # the root block each root-level group is stored in

    @property
    def primary(self) -> Optional[_Selector]:
        return self.selectors[0] if self.selectors else None

    def selector(self, name: str) -> Optional[_Selector]:
        return next((s for s in self.selectors if s.name == name), None)

    def leaves_for(self, choices: Mapping[str, Optional[str]]) -> Dict[str, _Leaf]:
        """Root leaves plus the leaves of every selector's chosen branch."""
        merged = dict(self.root_leaves)
        for selector in self.selectors:
            branch = choices.get(selector.name)
            if branch is not None:
                merged.update(selector.branches.get(branch, {}))
        return merged

    def all_leaf_names(self) -> Set[str]:
        names = set(self.root_leaves)
        for selector in self.selectors:
            for leaves in selector.branches.values():
                names.update(leaves)
        return names

    def declares(self, path: str) -> bool:
        """
        Whether the schema has a place at ``path``, as the resolver reads a stored key.

        A place is a leaf or a selector at that path, a branch's block (at its
        selector's level, as the resolver keeps them), or a group or block that
        leads to one of them. A stored key at any other path is the resolver's
        ``unknown config key``, under a selected branch or not.

        Args:
            path: A dotted path of the stored config.

        Returns:
            True when the resolver accepts a stored key at ``path``.
        """
        places = {leaf.path for leaf in self.root_leaves.values()}
        for selector in self.selectors:
            places.add(selector.path)
            level = selector.path.rsplit('.', 1)[0] + '.' if '.' in selector.path else ''
            for branch, leaves in selector.branches.items():
                places.add(f'{level}{branch}')
                places.update(leaf.path for leaf in leaves.values())
        return path in places or any(place.startswith(f'{path}.') for place in places)

    def elsewhere(self, short: str, choices: Mapping[str, Optional[str]]) -> List[_Leaf]:
        """The leaves named ``short`` in branches that were NOT chosen (a switched-away block's keys)."""
        found: List[_Leaf] = []
        for selector in self.selectors:
            for branch, leaves in selector.branches.items():
                if branch != choices.get(selector.name) and short in leaves:
                    found.append(leaves[short])
        return found


# ============================================================================
# Schema lookup
# ============================================================================


def default_schema_lookup(provider: str) -> Tuple[Optional[Dict[str, Any]], Optional[Dict[str, Any]]]:
    """The engine's resolved schema and raw definition for ``provider`` (None, None when unknown).

    A node EaaS serves and has not unpacked answers from the node store: its
    schema through ``node_schema``, its definition (with the ``legacy`` block
    a saved pipeline is converted by) from ``node_store.served``.
    """
    from rocketlib import IJson, getServiceDefinition

    from ai.common.node_config import node_schema

    from . import node_store

    schema = node_schema(provider)
    if schema is None:
        return None, None
    raw = getServiceDefinition(provider) or node_store.served(provider)
    return schema, IJson.toDict(raw) if raw is not None else {}


def _resolves(schema: Mapping[str, Any], config: Any) -> Optional[str]:
    """Run the node's resolver over ``config``; None when it fits, else the resolver's message."""
    from rocketlib import ConfigError, IJson, resolveConfig

    try:
        resolveConfig(schema, IJson.toDict(config))
    except (ConfigError, ValueError) as error:
        return str(error)
    return None


def _index_schema(schema: Mapping[str, Any]) -> _Plan:
    """Index the resolved schema: root leaves, every selector with its branches' leaves, and the root groups."""
    root_leaves: Dict[str, _Leaf] = {}
    selectors: List[_Selector] = []
    groups: Set[str] = set()

    def collect(props: Iterable[Any], into: Dict[str, _Leaf]) -> None:
        for prop in props or []:
            if not isinstance(prop, dict):
                continue
            name = prop.get('name')
            path = prop.get('path')
            if isinstance(prop.get('enum'), dict):
                if not isinstance(name, str):
                    continue
                branches: Dict[str, Dict[str, _Leaf]] = {}
                for branch, body in prop['enum'].items():
                    leaves: Dict[str, _Leaf] = {}
                    if isinstance(body, dict):
                        collect(body.get('properties') or [], leaves)
                    branches[str(branch)] = leaves
                selectors.append(_Selector(name, str(path or name), prop.get('default'), branches))
                continue
            members = prop.get('properties')
            if isinstance(members, list) and prop.get('type') != 'array':
                # A group at the root, with members or none (an open group): the block it is stored in
                if into is root_leaves and isinstance(path or name, str):
                    groups.add(str(path or name).split('.')[0])
                if members:
                    collect(members, into)  # a group: its members are the leaves
                elif isinstance(name, str):
                    into[name] = _Leaf(name, str(path or name), prop, open_group=True)
                continue
            if isinstance(name, str) and isinstance(path, str):
                into[name] = _Leaf(name, path, prop)

    collect(schema.get('properties') or [], root_leaves)
    # A root leaf stored at a dotted path sits in a block too (parameters.account names parameters)
    groups.update(leaf.path.split('.')[0] for leaf in root_leaves.values() if '.' in leaf.path)
    return _Plan(root_leaves, selectors, groups)


# ============================================================================
# Config tree helpers
# ============================================================================


def _set_path(tree: Dict[str, Any], path: str, value: Any) -> None:
    node = tree
    parts = path.split('.')
    for part in parts[:-1]:
        child = node.get(part)
        if not isinstance(child, dict):
            child = {}
            node[part] = child
        node = child
    node[parts[-1]] = value


def _get_path(tree: Mapping[str, Any], path: str) -> Any:
    """The value at a dotted ``path`` of ``tree``, or None when any part is missing."""
    node: Any = tree
    for part in path.split('.'):
        if not isinstance(node, Mapping) or part not in node:
            return None
        node = node[part]
    return node


#: What a conversion says of a component whose config held an encrypted ``secureParameters`` block: the block
#: is removed unopened, and the notice names the settings it listed that have no plain value beside it (a path
#: from the block's own ``secure`` list), never a value.
SEALED_REMOVED = (
    '{component} had sealed settings from an earlier version ({settings}); they are no longer read: '
    'enter them again in the node, or choose a connection that holds them'
)

#: The same, for a block whose ``secure`` list is not a list of names: the component alone is named.
SEALED_REMOVED_UNLISTED = (
    '{component} had sealed settings from an earlier version; they are no longer read: enter them again in the '
    'node, or choose a connection that holds them'
)

#: What a publish says of the same block: what the published version does without the settings, and what to do.
#: A start of that version refuses it while a REQUIRED one is missing (the node's own "is required"); an
#: OPTIONAL one is simply absent, and the node runs without it.
SEALED_UNPUBLISHED = (
    '{component} had sealed settings from an earlier version ({settings}); they are not in the published '
    'version: a start refuses it while a required one is missing, and the node runs without an optional one. '
    'Enter them again in the node, or choose a connection that holds them'
)

#: The publish's notice for a block whose ``secure`` list is not a list of names.
SEALED_UNPUBLISHED_UNLISTED = (
    '{component} had sealed settings from an earlier version; they are not in the published version: a start '
    'refuses it while a required one is missing, and the node runs without an optional one. Enter them again '
    'in the node, or choose a connection that holds them'
)


def _held_beside(container: Mapping[str, Any], path: str) -> bool:
    """
    Whether ``container`` holds a plain value for ``path``: a dotted path, or a key spelled with its dots.

    Args:
        container: The mapping that held the sealed block (the config, a profile's block, ``parameters``).
        path: A path from the block's ``secure`` list.

    Returns:
        True when a value other than ``None`` sits at that path. An explicit
        ``''`` counts: the encrypt only ever sealed a non-empty value, so an
        empty one beside the block is the pipe's own, not a loss.
    """
    for value in (_get_path(container, path), container.get(path)):
        if value is not None:
            return True
    return False


#: Control characters, which a listed path never needs and a log line or a notice must not carry.
_CONTROL_CHARACTERS = re.compile(r'[\x00-\x1f\x7f-\x9f]')

#: How much of one listed path a notice names, and how many listed paths it names before "and N more".
CONST_SEALED_PATH_CHARS = 120
CONST_SEALED_PATHS_NAMED = 20


def _named_text(text: str) -> str:
    """
    A stored name as a notice or a log line names it: control characters out, cut to ``CONST_SEALED_PATH_CHARS``.

    Args:
        text: A name read from a stored pipe (a listed path, a component's label).

    Returns:
        The name, trimmed, with an ellipsis when it was cut.
    """
    text = _CONTROL_CHARACTERS.sub('', text).strip()
    return text[:CONST_SEALED_PATH_CHARS] + '…' if len(text) > CONST_SEALED_PATH_CHARS else text


def _settings_text(lost: List[str], required: Optional[Set[str]]) -> str:
    """
    The lost settings as a notice lists them, each marked required or optional when the schema says.

    Args:
        lost: The named paths (``_named_paths``).
        required: The node's required setting paths, or None when the schema is not known.

    Returns:
        ``required: a; optional: b`` (a group only when it has a setting); the
        plain list when the schema is not known.
    """
    if required is None:
        return ', '.join(lost)
    groups = [
        (word, [path for path in lost if (path in required) == is_required])
        for word, is_required in (('required', True), ('optional', False))
    ]
    return '; '.join(f'{word}: {", ".join(paths)}' for word, paths in groups if paths)


def _required_paths(schema: Any) -> Optional[Set[str]]:
    """
    The setting paths a node's schema marks required, across every branch, or None when there is no schema.

    Args:
        schema: The node's resolved schema, or None.

    Returns:
        The required leaf paths; None when the schema cannot be read.
    """
    if not isinstance(schema, Mapping):
        return None
    try:
        plan = _index_schema(schema)
    except Exception:  # noqa: BLE001 - a schema the index cannot read gives no marks, never a failure
        return None
    leaves = list(plan.root_leaves.values())
    for selector in plan.selectors:
        for members in selector.branches.values():
            leaves.extend(members.values())
    return {leaf.path for leaf in leaves if leaf.descriptor.get('required')}


def _named_paths(paths: List[str]) -> List[str]:
    """
    The lost paths as a notice (and the publish's log line) names them: control characters out, each and the list bounded.

    The ``secure`` list is read from a stored pipe, so its entries are text
    anyone who saved the pipe chose: never a value, but not trusted either.

    Args:
        paths: The lost paths, in the order listed.

    Returns:
        Each path without control characters, cut to ``CONST_SEALED_PATH_CHARS``
        (with an ellipsis), empty ones dropped; past ``CONST_SEALED_PATHS_NAMED``
        of them, a last entry ``and N more``.
    """
    named: List[str] = []
    seen: Set[str] = set()
    for path in paths:
        text = _named_text(path)
        if text and text not in seen:
            seen.add(text)
            named.append(text)
    if len(named) > CONST_SEALED_PATHS_NAMED:
        named = named[:CONST_SEALED_PATHS_NAMED] + [f'and {len(named) - CONST_SEALED_PATHS_NAMED} more']
    return named


def _drop_sealed(
    config: Mapping[str, Any], selector_key: str = 'profile', default_profile: Any = None
) -> Tuple[Dict[str, Any], Optional[List[str]]]:
    """
    A component's config with every ``secureParameters`` block an earlier version sealed removed, unopened.

    Neither the server nor the conversion reads a ``secureParameters`` block
    (the pipeline schema has none, and a node's secrets are its credentials'):
    the conversion never opens one. The engine's own sealing on validate and
    its unsealing at load go with a separate engine change. A block is
    removed from the three places a version wrote one: the config root (v3's
    encrypt), the selected profile's block and the ``parameters`` group a C++
    node reads (develop's encrypt); an emptied ``parameters`` group goes with
    it. Another profile's block is not selected and is handled as before.

    The block's ``secure`` list holds plain dotted paths, no secret: a listed
    path with a plain value beside the block (in the mapping that held it)
    keeps that value, and one without is a setting the pipe loses.

    Args:
        config: A component's stored config.
        selector_key: The key a stored config names its profile by (``legacy.selector``).
        default_profile: The profile an old config that names none takes (``legacy.default``).

    Returns:
        The config (a copy without the blocks when it held one; as given, a
        copy, when it held none), and the settings lost: the listed paths with
        no plain value beside their block, in the order listed; ``[]`` when
        no block was removed or every listed path is kept; None when a block's
        ``secure`` is not a list of names, so what it held cannot be named.
    """
    profile = config.get(selector_key)
    if profile is None:
        profile = default_profile
    nested = [
        name
        for name in dict.fromkeys(([profile] if isinstance(profile, str) else []) + ['parameters'])
        if name != 'secureParameters' and isinstance(config.get(name), Mapping) and 'secureParameters' in config[name]
    ]
    if 'secureParameters' not in config and not nested:
        return dict(config), []
    lost: Optional[List[str]] = []
    seen: Set[str] = set()
    # Each holder with the prefix that makes its listed paths full setting paths ('apikey' in the cloud
    # profile's block is the setting cloud.apikey, as the resolver names it)
    holders = ([(config, '')] if 'secureParameters' in config else []) + [(config[name], f'{name}.') for name in nested]
    for holder, prefix in holders:
        block = holder['secureParameters']
        listed = block.get('secure') if isinstance(block, Mapping) else None
        if not isinstance(listed, list) or not all(isinstance(path, str) for path in listed):
            lost = None
        elif lost is not None:
            for path in listed:
                if prefix + path not in seen and not _held_beside(holder, path):
                    seen.add(prefix + path)
                    lost.append(prefix + path)
    out = copy.deepcopy(dict(config))
    out.pop('secureParameters', None)
    for name in nested:
        out[name].pop('secureParameters', None)
        if name == 'parameters' and not out[name]:
            del out[name]
    return out, (_named_paths(lost) if lost is not None else None)


def published_notices(result: ConvertResult) -> List[Dict[str, Any]]:
    """
    A conversion's warnings as a publish answers them: each sealed-block notice in the publish's own words.

    A published version is frozen without the settings a sealed block held,
    so its notice says what that version does without them and what to do;
    every other warning is as the conversion gave it.

    Args:
        result: The conversion of the pipe being published.

    Returns:
        The warnings, in their order, each ``{id, message}`` as the conversion writes them.
    """
    reworded = {}
    for entry, label, lost in result.sealed:
        if lost is None:
            message = SEALED_UNPUBLISHED_UNLISTED.format(component=label)
        else:
            message = SEALED_UNPUBLISHED.format(component=label, settings=lost)
        reworded[id(entry)] = {**entry, 'message': message}
    return [reworded.get(id(entry), entry) for entry in result.warnings]


#: What a path's first segment cannot hold to be derived as a scope name: a
#: wildcard (``*``, ``?``, ``[``), a placeholder (``${...}``), a scheme or a
#: drive (``s3://``, ``C:\``), or whitespace at either edge; nor can it be
#: ``.`` or ``..``.
_NOT_A_NAME = re.compile(r'[*?\[:]|\$\{|^\s|\s$|^\.\.?$')

#: What a component gives when its node's ``legacy.scopeFromPaths`` rule is malformed.
_MALFORMED_SCOPE_RULE = (
    'the legacy.scopeFromPaths rule of {provider} is malformed, so the scope of its paths cannot be checked: '
    'the node must be fixed before this pipe converts'
)

#: What a scope field set to something other than names gives instead of a list.
_UNREADABLE_PATH = (
    '{source} holds an entry that is not a path (a path string or an object with a path string), so it '
    'cannot be checked against {field}: write every {source} entry as a path'
)
_UNCHECKABLE_SCOPE = (
    '{field} is set to a value that is not a list of names (a ${{...}} placeholder or another value that '
    'cannot be read here), so the {source} paths cannot be checked against it: write {field} as a list of names'
)


def _is_default(value: Any, descriptor: Mapping[str, Any]) -> bool:
    return 'default' in descriptor and value == descriptor['default']


def _empty_is_a_value(descriptor: Mapping[str, Any]) -> bool:
    """
    Whether a stored empty string can be written out on this leaf, rather than omitted.

    The old merge kept an empty string over the default, so the old node ran
    on it: the langchain splitter's empty ``separator`` meant LangChain's own
    default, where the new default is ``"\\n"``. Omitting it is the same only
    where the new default is empty or absent. Elsewhere it can be written (the
    resolver keeps a stored empty string over the default), on a free-text
    string leaf only: never on one with choices, a pattern, a minimum length
    or a required value, whose declared values hold no empty string (the
    resolver refuses it on a required one). It is written only on a leaf the
    node's ``legacy.keepEmpty`` names too (``_Component._keeps_empty``): what
    an empty string meant to the old node is verified by hand, node by node.

    Args:
        descriptor: The leaf's schema entry.

    Returns:
        True when the empty string differs from the default and the leaf takes it.
    """
    default = descriptor.get('default')
    if descriptor.get('type') != 'string' or not isinstance(default, str) or default == '':
        return False
    if descriptor.get('enum') or descriptor.get('pattern') or descriptor.get('required'):
        return False
    min_length = descriptor.get('minLength')
    return not (isinstance(min_length, (int, float)) and min_length > 0)


def _coerce(value: Any, descriptor: Mapping[str, Any]) -> Tuple[Any, Optional[str]]:
    """
    Coerce ``value`` where the old format was looser; (value, note).

    On an ``integer`` leaf a whole float (``30000.0``, or ``1e5`` as JSON
    reads it) is an int, and is then held to the bounds like one (it once
    returned before the bounds, so ``30000.0`` was not
    clamped and the pipe was refused where ``30000`` was clamped). Any other
    number is treated as before: past a bound it goes to that bound. The
    ``legacy.clamped`` pre-step (:meth:`_Component.clamp`) alone leaves a
    float that is not whole on an integer leaf to the resolver.
    """
    kind = descriptor.get('type')
    if kind == 'integer' and isinstance(value, float) and value.is_integer():
        value = int(value)
    if kind in ('integer', 'number') and isinstance(value, (int, float)) and not isinstance(value, bool):
        maximum = descriptor.get('maximum')
        minimum = descriptor.get('minimum')
        if isinstance(maximum, (int, float)) and value > maximum:
            return maximum, f'clamped {value!r} to the maximum {maximum!r}'
        if isinstance(minimum, (int, float)) and value < minimum:
            return minimum, f'clamped {value!r} to the minimum {minimum!r}'
    return value, None


def _endpoint_text(value: Any) -> str:
    """A value as ``legacy.refuse`` compares it: text trimmed, lower case, no trailing slash."""
    return str(value).strip().rstrip('/').lower() if value is not None else ''


def _list_item_host(item: str) -> bool:
    """
    Whether one item of a URL list names a host and port alone, so it is a URL of its own.

    An item whose authority holds anything else (``user:p`` of
    ``https://user:p,x://q@host``: a password that held ``,x://``) is the
    start of a URL the split cut, so the text is not read as a list and the
    whole value is cut to its last ``@``.

    Args:
        item: One item, which starts with a scheme.

    Returns:
        True when its authority is ``host[:port]``.
    """
    try:
        netloc = urlsplit(item).netloc
    except ValueError:
        return False
    return bool(_HOST_PORT.fullmatch(netloc))


def _last_at_may_be_query(rest: str) -> bool:
    """
    Whether the last ``@`` after a URL's ``://`` may sit in its query or fragment rather than end its userinfo.

    Cutting to that ``@`` would then name query text as the host
    (``https://host/v1?token=a@secret`` named ``https://secret``). Only a
    ``?`` or ``#`` before it can open a query or fragment. It still ends the
    userinfo when it is the only ``@`` and what comes before the first ``/``,
    ``?`` or ``#`` is a user and the start of a password that is no port
    (``user:p?secret@host``): that text is no authority of its own, so the
    ``?`` is the password's.

    Args:
        rest: The text after the ``://``, holding at least one ``@``.

    Returns:
        True when the ``@`` cannot be told from a query's or a fragment's.
    """
    before = rest[: rest.rfind('@')]
    if '?' not in before and '#' not in before:
        return False
    authority = re.split(r'[/?#]', rest, maxsplit=1)[0]
    # A ${...} in the authority (a port or a host from the environment) is no password: the '@' after
    # the '?' or '#' may then be the query's, and cannot be told from a password's
    if '${' in authority:
        return True
    password_start = bool(_USER_PASSWORD_START.fullmatch(authority)) and not _HOST_PORT.fullmatch(authority)
    return not (rest.count('@') == 1 and password_start)


#: A host name as ``hostNotUnder`` accepts one: dot-separated labels of
#: letters, digits, hyphens and underscores, lower case.
_HOST_NAME = re.compile(r'[a-z0-9_-]+(\.[a-z0-9_-]+)*')


def _host_under(text: str, domains: List[str]) -> bool:
    """
    Whether a URL's host is one of the domains or under one (``legacy.refuse``'s ``hostNotUnder``).

    The host is what ``urlsplit`` reads after any userinfo, so
    ``https://<domain>@evil.io`` is evil.io's. It must be a plain host name:
    ``urlsplit`` keeps a backslash or a percent sign inside the host, where a
    browser-style parser ends the host at the backslash
    (``https://evil.io\\x.<domain>`` is evil.io's there), so a host holding
    anything but letters, digits, hyphens, underscores and dots is never
    under a domain. An IP literal is under none either.

    Args:
        text: The stored value as ``_endpoint_text`` gives it (trimmed, lower case).
        domains: The provider's domains, lower case, without a trailing dot.

    Returns:
        True when the value parses as a URL with a host that is a domain or a
        subdomain of one; False for anything else (no scheme or host, a
        ``${...}``, an unparsable URL, a look-alike such as ``evil-<domain>``,
        a host that is no plain host name).
    """
    try:
        host = urlsplit(text).hostname or ''
    except ValueError:
        return False
    host = host.rstrip('.')
    if not _HOST_NAME.fullmatch(host):
        return False
    return any(host == domain or host.endswith(f'.{domain}') for domain in domains)


def _named_value(value: Any) -> str:
    """
    A stored value as a ``legacy.warn`` message names it: trimmed, and a URL without what could be a secret.

    The message is shown to the person and may be logged, so a URL loses its
    userinfo, query and fragment (``https://user:secret@host/v1?key=x`` is
    named ``https://host/v1``). A value that is URL-like but cannot be parsed
    as one (an unmatched ``[``, or userinfo or a query with no scheme and
    host) is named by a fixed marker instead, since what in it is a secret
    cannot be told. An object or a list is named by a fixed marker too,
    never by its contents. Any other value (a region, a ``${...}``) is named
    as written.

    Several URLs in one value never carry a later one's userinfo out. Read
    as one URL, ``http://a,http://user:secret@b`` has the host ``a,http:``
    and the path ``//user:secret@b``, so stripping the host's userinfo alone
    named the second URL's password. A comma-separated list whose every item
    starts with a scheme (an ArangoDB cluster's coordinators) is named URL by
    URL; and whatever is left, a list run together with spaces included,
    loses the userinfo after every ``://``. A comma inside one URL (in its
    query or fragment) never makes part of it stand alone, and an ``@`` that
    may be a query's or a fragment's never makes what follows it the host:
    when it cannot be told from a password's, the fixed marker is named.

    Args:
        value: The stored value.

    Returns:
        The text to name.
    """
    if isinstance(value, Mapping):
        return _OBJECT_VALUE
    if isinstance(value, (list, tuple, set)):
        return _LIST_VALUE
    text = str(value).strip() if value is not None else ''
    items = [item for item in re.split(r'[\s,]+', text) if item]
    # Never a list when an '@' follows a '://' anywhere: a password holding ",<scheme>://" may put
    # its '@' in what reads as a later item's path (https://user:123,x://h2/p@host/db)
    scheme_at = text.find('://')
    userinfo_somewhere = scheme_at > 0 and '@' in text[scheme_at + 3 :]
    # Never a list when an item but the last opens a query or fragment: the separator after it may be
    # that query's own text (https://host/v1?key=sk-123,https://sk-456), never a boundary to trust
    query_inside = any('?' in item or '#' in item for item in items[:-1])
    if (
        len(items) > 1
        and not userinfo_somewhere
        and not query_inside
        and all(_URL_SCHEME.match(item) and _list_item_host(item) for item in items)
    ):
        return ','.join(_named_value(item) for item in items)
    # The userinfo goes BEFORE the URL is parsed: a '/', '?' or '#' inside a password
    # (https://user:pa/ss@host) ends urlsplit's host early, so splitting on its '@'
    # stripped nothing. Everything between '://' and the LAST '@' is cut first, unless that '@'
    # may be a query's or a fragment's: what follows it is then never named as the host
    scheme_end = text.find('://')
    if scheme_end > 0 and '@' in text[scheme_end + 3 :]:
        rest = text[scheme_end + 3 :]
        if _last_at_may_be_query(rest):
            return _UNPARSABLE_URL
        # A whole authority before the first '/' and an '@' after it (https://host.example/team@site): that '@'
        # is the path's or a password's holding a '/', which cannot be told apart, so no host is chosen
        slash = rest.find('/')
        if 0 <= slash < rest.rfind('@') and _AUTHORITY.fullmatch(rest[:slash]):
            return _UNPARSABLE_URL
        text = text[: scheme_end + 3] + rest.rsplit('@', 1)[1]
    try:
        parts = urlsplit(text)
    except ValueError:
        return _UNPARSABLE_URL
    if parts.scheme and parts.netloc:
        named = _USERINFO.sub('', urlunsplit((parts.scheme, parts.netloc.rsplit('@', 1)[-1], parts.path, '', '')))
        # Never a value in which an '@' remains: what is left of a userinfo cannot be told apart
        return _UNPARSABLE_URL if '@' in named else named
    if '@' in text or '?' in text or '#' in text:
        return _UNPARSABLE_URL
    return text


#: What a warning names in place of a URL-like value that cannot be parsed (and so cannot be redacted).
_UNPARSABLE_URL = '(a URL that could not be parsed; open the pipe to see it)'

#: The start of a URL with a scheme (``http://``): an item of a comma-separated URL list starts so.
_URL_SCHEME = re.compile(r'[A-Za-z][A-Za-z0-9+.-]*://')

#: A URL's host and port alone, no userinfo: what each item of a URL list must hold. A password
#: holding ",<scheme>://" (https://user:p,x://q@host) splits into items whose first has none
_HOST_PORT = re.compile(r'(\[[0-9A-Fa-f:.]+\]|[^@:/\[\]\s]+)(:[0-9]*)?')

#: A URL's whole authority: userinfo with no '/', '?' or '#' in it, if any, then a host and port (:data:`_HOST_PORT`)
_AUTHORITY = re.compile(r'(?:[^@/?#\s]*@)?' + _HOST_PORT.pattern)

#: A user, a ':' and what may start a password, up to a '/', '?' or '#' inside it (``user:p`` of
#: ``https://user:p?secret@host``): with no port there, it is no authority of its own
_USER_PASSWORD_START = re.compile(r'[^@:/?#\[\]\s]+:[^@/?#\s]*')

#: The userinfo right after a ``://`` anywhere in a named value (``user:secret@``), up to its last ``@``.
_USERINFO = re.compile(r'(?<=://)[^/?#\s]*@')

#: What a warning names in place of an object or a list value, whose contents it never prints.
_OBJECT_VALUE = '<object>'
_LIST_VALUE = '<list>'


def _values_named(config: Mapping[str, Any], key: str, active: Set[str]) -> List[Any]:
    """
    Every value the stored config holds under ``key``, where it takes effect.

    Read as a dropped key is: the key itself or a dotted key ending in it at
    the root, and the key inside a block (a profile- or branch-named group),
    but only a block in ``active``. A block no selector names is inactive: a
    switch of the selector writes one key and leaves the other branch's block
    in the file, never read, so its values say nothing about where the pipe
    runs.

    A dotted ``key`` (``parameters.url``) is a path instead: read at exactly
    that path of the stored config, segment by segment through objects only,
    whatever the node's schema declares now (a C++ node whose ``parameters``
    all moved to its connection has no group left to read them through). A
    missing segment, or one that is no object, holds no value.

    Args:
        config: The stored config.
        key: The key's short name, or a dotted path.
        active: The names of the blocks that take effect (``_Component.active_blocks``).

    Returns:
        The values found, in no particular order.
    """
    if '.' in key:
        value = _get_path(config, key)
        return [] if value is None else [value]
    found: List[Any] = []
    for name, value in config.items():
        if not isinstance(name, str):
            continue
        if name == key or name.split('.')[-1] == key:
            found.append(value)
        elif isinstance(value, dict) and name in active:
            found.extend(inner for inner_name, inner in value.items() if inner_name == key)
    return found


#: The node field a converted store node pins its old endpoint key in (O14/A9, ``legacy.stateKey``).
STATE_KEY_FIELD = 'stateKey'

#: The members a ``legacy.stateKey`` rule has.
STATE_KEY_RULE_MEMBERS = frozenset({'key', 'store', 'storeWhenEmpty', 'requires'})

#: A placeholder of a ``legacy.stateKey`` template: ``{path}`` or ``{path|default}`` reads the stored
#: config at ``path`` (the default when the key is absent), ``{=field}`` is a connection field the server
#: fills at a run (``task_credentials.fill_state_key``).
_STATE_PLACEHOLDER = re.compile(r'\{(=?)([^{}|]+)(?:\|([^{}]*))?\}')

#: The ports a store's address is the same with and without.
_DEFAULT_PORTS = frozenset({'80', '443'})


def store_pattern(address: str) -> str:
    """
    A store's address as the ``stateKey`` store rule compares it: ``host[:port][/path]``, the host lower case.

    The scheme and a port it implies (80, 443) are dropped: the old node chose
    its scheme from ``useSSL`` and a connection's endpoint always names one, so
    only the host and an explicit other port say which store it is. A base
    path stays, as written, its trailing slashes trimmed and a root path
    dropped: an S3 store off AWS may sit at one (MinIO behind a proxy at
    ``/live``), and every request goes under it, so ``/archive`` on the
    same host is another store. The query and fragment go.

    Args:
        address: A URL (``https://s3.example.com:9000/``), or a bare host or ``host:port``.

    Returns:
        The pattern, or '' when the address names no host.
    """
    text = address.strip()
    if not text:
        return ''
    try:
        # A malformed address (an unmatched '[' raises in urlsplit itself, a port that is not
        # a number in .port) names no store
        parts = urlsplit(text if '//' in text else f'//{text}')
        host, port = (parts.hostname or '').lower(), parts.port
    except ValueError:
        return ''
    # A fully qualified name's one trailing dot names the same host (s3.us-east-1.amazonaws.com.)
    host = host[:-1] if host.endswith('.') else host
    if not host:
        return ''
    authority = f'{host}:{port}' if port is not None and str(port) not in _DEFAULT_PORTS else host
    return authority + parts.path.rstrip('/')


#: The domains S3's service endpoints sit under. A ``stateKey`` store pattern that is one of them as a suffix
#: (``storeWhenEmpty``: the old node with no url reached AWS) holds only for a host :data:`_S3_SERVICE_ENDPOINT`
#: names, never for any other host AWS serves.
_AWS_SUFFIXES = frozenset({'.amazonaws.com', '.amazonaws.com.cn'})

#: An S3 service endpoint's host, the only kind the old node's AWS default reached: ``s3``, ``s3-fips`` or
#: ``s3-external-1``, optionally ``.dualstack``, then ``.<region>`` or the legacy ``-<region>`` (none for the global
#: ``s3.amazonaws.com``), under amazonaws.com or amazonaws.com.cn; or an S3 interface endpoint (PrivateLink,
#: ``bucket.vpce-<id>.s3.<region>.vpce.amazonaws.com``). A load balancer, an EC2 name, an access point or a bucket's
#: own virtual host is none of these, whatever its first label says.
_S3_SERVICE_ENDPOINT = re.compile(
    r'(?:s3|s3-fips|s3-external-1)(?:\.dualstack)?(?:[.-][a-z]{2}(?:-[a-z]+)+-\d+)?\.amazonaws\.com(?:\.cn)?'
    r'|bucket\.vpce-[a-z0-9-]+\.s3\.[a-z]{2}(?:-[a-z]+)+-\d+\.vpce\.amazonaws\.com(?:\.cn)?'
)


def store_holds(store: str, pattern: str) -> bool:
    """
    Whether a ``stateKey`` store pattern holds for a connection's store (:func:`store_pattern`).

    A pattern holds for the store it names exactly. One that starts with ``.``
    holds for a store under that domain, except AWS's own domains: there it
    holds only for an S3 service endpoint (:data:`_S3_SERVICE_ENDPOINT`),
    the one kind of host the old node's AWS default reached, so a host of
    the caller's own naming under amazonaws.com (a load balancer called
    ``s3-x``) keeps no old key.

    Args:
        store: The connection's store, ``host`` or ``host:port``.
        pattern: One of the pin's store patterns.

    Returns:
        True when the pattern holds.
    """
    if not isinstance(pattern, str) or not pattern or not store:
        return False
    if store == pattern:
        return True
    if not pattern.startswith('.') or not store.endswith(pattern):
        return False
    return pattern not in _AWS_SUFFIXES or bool(_S3_SERVICE_ENDPOINT.fullmatch(store))


def _run_filled(value: Any) -> bool:
    """
    Whether a stored value is text whose only braces are ``${ROCKETRIDE_*}`` references a run fills.

    A run fills them with ``pipeline.resolve_pipeline_env``, the substitution
    every node's config gets (``TaskControl.caller_config``), so the value the
    old node ran with is the one a run makes from them again.

    Args:
        value: A value the stored config holds.

    Returns:
        True for text holding at least one such reference and no other brace.
    """
    if not isinstance(value, str):
        return False
    names = ENV_PLACEHOLDER.findall(value)
    if not names or not all(name.startswith(ALLOWED_ENV_PREFIX) for name in names):
        return False
    rest = ENV_PLACEHOLDER.sub('', value)
    return '{' not in rest and '}' not in rest


def _state_template(template: Any, config: Mapping[str, Any], keep_references: bool = False) -> Optional[str]:
    """
    A ``legacy.stateKey`` template filled from the stored config; its ``{=field}`` placeholders are left for the server.

    A path holds a string or nothing: anything else, or a string that holds a
    brace (it could pass for a placeholder the server fills), makes no key.
    With ``keep_references``, a value whose only braces are ``${ROCKETRIDE_*}``
    references (:func:`_run_filled`) is kept as written, for a run to fill.

    Args:
        template: The rule's template.
        config: The stored (old) config.
        keep_references: Keep a run-filled value's references as written.

    Returns:
        The text, or None when the template is no string or a value cannot be read as one.
    """
    if not isinstance(template, str):
        return None
    failed = False

    def fill(match: 're.Match[str]') -> str:
        nonlocal failed
        connection, path, default = match.group(1), match.group(2), match.group(3)
        if connection:
            return match.group(0)
        value = _get_path(config, path)
        if value is None:
            return default or ''
        if keep_references and _run_filled(value):
            return value
        if not isinstance(value, str) or '{' in value or '}' in value:
            failed = True
            return ''
        return value

    text = _STATE_PLACEHOLDER.sub(fill, template)
    return None if failed else text


#: The members a ``legacy.scopeFromPaths`` rule has.
SCOPE_RULE_MEMBERS = frozenset({'field', 'from', 'message'})

#: The members a ``legacy.doorScope`` rule has: the key the scope is stored at, and the old key that named
#: another team's or user's database by its id.
DOOR_SCOPE_RULE_MEMBERS = frozenset({'scope', 'target'})

#: The old scope values of the three RocketRide database nodes, each with the scope word that replaces it through
#: its door (R7 §7.6). Matched trimmed and in any case. An empty scope is the org's: the old nodes read
#: ``config.get('scope') or 'org'``, so ``''`` (or blank) meant the organization database.
DOOR_SCOPE_WORDS = {'org': '@org', 'team': '@team', 'user': '@me', '': '@org'}

#: What each new word names, for the warning that rewrites an old value: the words follow the caller (R49), so
#: the warning says what the new word is, never that it is the database the old value reached.
DOOR_SCOPE_MEANINGS = {
    '@org': "the organization's database",
    '@team': "the caller's default team",
    '@me': "the caller's own database",
}

#: What a component gives when its node's ``legacy.doorScope`` rule is malformed.
_MALFORMED_DOOR_SCOPE_RULE = (
    'the legacy.doorScope rule of {provider} is malformed, so its old database scope cannot be read: the node must '
    'be fixed before this pipe converts'
)

#: The refusals of the ``legacy.doorScope`` rule, one per old shape that has no scope word.
_DOOR_SCOPE_TEAM_TARGET = (
    "scope 'team' with target {target} named a team's database by an id no scope can carry: set scope to "
    "=team/<that team's id> or @<that team's name>, and remove target"
)
_DOOR_SCOPE_USER_TARGET = (
    "scope 'user' with target {target} named another person's database, which no pipeline may reach: remove "
    'target, and set scope to @me for your own database, or to @org or a team for a shared one'
)
_DOOR_SCOPE_ORG_TARGET = (
    'the organization database takes no target, so this pipe could not run as saved: remove target {target}, or set '
    "scope to @<team name> for a team's database"
)
_DOOR_SCOPE_NEW_TARGET = (
    'target {target} is no longer a setting: the database door names a database by its scope alone ({scope}); '
    'remove target'
)


def _readable_name(name: Any) -> bool:
    """Whether a scope field's entry is a name a path can be checked against: non-blank text, no ``${...}``."""
    return isinstance(name, str) and bool(name.strip()) and '${' not in name


def _root_array_leaf(plan: _Plan, name: Any) -> Optional[_Leaf]:
    """
    The root leaf stored at exactly ``name`` (no group around it) whose type is ``array``, or None.

    ``root_leaves`` holds a group's members too (``parameters.containers``): a
    dotted name is one of them, never a root array, and writing it as a key
    would make a literal root key of that name.
    """
    if not isinstance(name, str) or not name or '.' in name:
        return None
    return next(
        (leaf for leaf in plan.root_leaves.values() if leaf.path == name and leaf.descriptor.get('type') == 'array'),
        None,
    )


def _takes_strings(item: Any) -> bool:
    """Whether an array's ``item`` descriptor takes a string: untyped (no item, or no type), ``string``, or a list naming it."""
    if item is None:
        return True
    if not isinstance(item, dict):
        return False
    kind = item.get('type')
    if kind is None or kind == 'string':
        return True
    return isinstance(kind, list) and 'string' in kind


#: The members a conditional ``legacy.dropped`` entry has.
DROPPED_ENTRY_MEMBERS = frozenset({'key', 'when'})


def _dropped_key(entry: Any) -> Any:
    """The key a ``legacy.dropped`` entry names: the entry itself, or a conditional entry's ``key``."""
    return entry.get('key') if isinstance(entry, dict) else entry


def _conditional_drops(entries: Any, schema: Mapping[str, Any]) -> Dict[str, Any]:
    """
    The conditional ``legacy.dropped`` entries, ``{key: its whens}``, each read against the node's schema.

    An entry ``{"key": ..., "when": {...}}`` drops its key only where its
    ``when`` holds, decided by the function that decides a credentials
    block's (``task_credentials.when_holds``), and its ``when`` has that
    block's grammar (``task_credentials.read_when``: root settings that are
    no parameter, a list of texts or null each). A malformed entry is
    skipped, never raised on, as a malformed refuse or warn rule is: its key
    is then never dropped. CI checks the shipped entries (test_task_convert's
    ``_dropped_entry_problems``).

    Args:
        entries: The node's ``legacy.dropped``.
        schema: The node's resolved schema.

    Returns:
        ``{key: [when pairs, ...]}``: every well-formed conditional entry of a key, in order. A key
        named by several entries is dropped where ANY of their whens holds (:meth:`_Component._holding`).
    """
    found: Dict[str, Any] = {}
    for entry in entries if isinstance(entries, list) else []:
        if not isinstance(entry, dict):
            continue
        key = entry.get('key')
        if set(entry) != DROPPED_ENTRY_MEMBERS or not isinstance(key, str) or not key or entry['when'] is None:
            continue
        # The engine's, imported where it is used (this module loads with no engine present)
        from .task_credentials import read_when

        try:
            found.setdefault(key, []).append(read_when(entry['when'], schema, f'legacy.dropped {key!r} when'))
        except ValueError:
            continue
    return found


def scope_rule_problems(rule: Any, plan: _Plan, dropped: Iterable[Any] = ()) -> List[str]:
    """
    What is wrong with a ``legacy.scopeFromPaths`` rule, read against the node's schema.

    A well-formed rule has exactly ``field``, ``from`` and a ``message`` naming
    ``{value}``, and its ``field`` and ``from`` each name a different array
    the schema stores at the root (not inside a group, not inside a branch),
    the field's items taking a string (or untyped), since names are written
    to it. Neither array may declare a non-empty default nor be named (by
    its short name) in ``legacy.dropped``: the check reads the stored values
    while the node reads the effective ones, so a default the node falls
    back to, or a value the converter drops, would hide from the check. An
    explicit ``null`` rule is malformed, not absent.
    The converter refuses a component whose node's rule has any problem
    (the scope cannot be checked, so it fails closed) and never writes
    through it; CI runs this same check over every shipped services file
    (test_task_convert's ``_refuse_rule_problems``), so a shipped node never
    carries one.

    Args:
        rule: The rule as the services file holds it.
        plan: The node's schema, indexed (``_index_schema``).
        dropped: The node's ``legacy.dropped``.

    Returns:
        The problems, one line each; empty when the rule is well formed.
    """
    if not isinstance(rule, dict):
        return ['not an object']
    problems: List[str] = []
    if set(rule) - SCOPE_RULE_MEMBERS:
        problems.append(f'unknown members {sorted(set(rule) - SCOPE_RULE_MEMBERS)}')
    message = rule.get('message')
    if not isinstance(message, str) or '{value}' not in message:
        problems.append('no message naming {value}')
    for member in ('field', 'from'):
        if _root_array_leaf(plan, rule.get(member)) is None:
            problems.append(f'{member} {rule.get(member)!r} is no array the schema stores at the root')
    # The field is written with names, so its items must take a string; the from side is read
    # only, as path strings or {path} objects, so its item type is not checked
    target = _root_array_leaf(plan, rule.get('field'))
    if target is not None and not _takes_strings(target.descriptor.get('item')):
        problems.append(f'field {rule["field"]!r} is an array whose items are no strings')
    if rule.get('field') == rule.get('from'):
        problems.append('field and from name the same array')
    # The check reads the stored values, the node the effective ones: an array with a default
    # the node reads when the key is absent, or one the converter drops, would hide from it
    # A conditional entry ({key, when}) may drop its key too
    dropped_names = {name.split('.')[-1] for name in map(_dropped_key, dropped) if isinstance(name, str)}
    for member in ('field', 'from'):
        leaf = _root_array_leaf(plan, rule.get(member))
        if leaf is not None and leaf.descriptor.get('default') not in (None, '', []):
            problems.append(f'{member} {rule[member]!r} declares a default, which the scope check cannot see')
        if isinstance(rule.get(member), str) and rule[member] in dropped_names:
            problems.append(f'{member} {rule[member]!r} is dropped by legacy.dropped')
    return problems


def door_scope_rule_problems(rule: Any, plan: _Plan) -> List[str]:
    """
    What is wrong with a ``legacy.doorScope`` rule, read against the node's schema.

    A well-formed rule is ``{"scope": <key>, "target": <key>}``: ``scope`` names
    a string leaf the schema stores at the root (the scope word the door is
    asked for), and ``target`` names a different key the schema no longer
    declares (the old id of another team's or user's database). An explicit
    ``null`` rule is malformed, not absent. The converter refuses a component
    whose node's rule has a problem (its old scope cannot be read, so it fails
    closed); CI runs this same check over every shipped services file.

    Args:
        rule: The rule as the services file holds it.
        plan: The node's schema, indexed (``_index_schema``).

    Returns:
        The problems, one line each; empty when the rule is well formed.
    """
    if not isinstance(rule, dict):
        return ['not an object']
    problems: List[str] = []
    if set(rule) != DOOR_SCOPE_RULE_MEMBERS:
        problems.append(f'needs exactly the members {sorted(DOOR_SCOPE_RULE_MEMBERS)}, has {sorted(rule)}')
    scope, target = rule.get('scope'), rule.get('target')
    leaf = plan.root_leaves.get(scope) if isinstance(scope, str) else None
    if leaf is None or leaf.path != scope or leaf.descriptor.get('type') != 'string':
        problems.append(f'scope {scope!r} is no string the schema stores at the root')
    if not isinstance(target, str) or not target or '.' in target:
        problems.append(f'target {target!r} is no key name')
    elif target in plan.all_leaf_names() or target == scope:
        problems.append(f'target {target!r} is still a setting of the schema, so it is no old key')
    return problems


def _clamped_leaf(name: Any, plan: _Plan) -> Optional[_Leaf]:
    """The root numeric leaf with a bound that a ``legacy.clamped`` entry names, or None."""
    leaf = plan.root_leaves.get(name) if isinstance(name, str) else None
    if leaf is None or leaf.path != name or leaf.descriptor.get('type') not in ('integer', 'number'):
        return None
    if not any(isinstance(leaf.descriptor.get(bound), (int, float)) for bound in ('minimum', 'maximum')):
        return None
    return leaf


def clamped_rule_problems(rule: Any, plan: _Plan) -> List[str]:
    """
    What is wrong with a ``legacy.clamped`` rule, read against the node's schema.

    A well-formed rule is a non-empty list of key names, each a numeric leaf the
    schema stores at the root with a ``minimum`` or a ``maximum``. The converter
    skips an entry that is none of those (the resolver then judges the value as
    it judges any other); CI runs this check over every shipped services file.

    Args:
        rule: The rule as the services file holds it.
        plan: The node's schema, indexed (``_index_schema``).

    Returns:
        The problems, one line each; empty when the rule is well formed.
    """
    if not isinstance(rule, list) or not rule:
        return ['not a non-empty list of key names']
    return [
        f'{name!r} is no numeric setting with a minimum or a maximum that the schema stores at the root'
        for name in rule
        if _clamped_leaf(name, plan) is None
    ]


def selected_by_rule_problems(rule: Any, plan: _Plan) -> List[str]:
    """
    What is wrong with a ``legacy.selectedBy`` rule, read against the node's schema.

    A well-formed rule is a non-empty map of old key names, each to a branch of
    the primary selector that reads the key while no other branch and no root
    setting does: that branch is the one place its value takes effect. The
    converter skips an entry that is not (``_Component._selected_by``); CI runs
    this check over every shipped services file.

    Args:
        rule: The rule as the services file holds it.
        plan: The node's schema, indexed (``_index_schema``).

    Returns:
        The problems, one line each; empty when the rule is well formed.
    """
    if not isinstance(rule, dict) or not rule:
        return ['not a non-empty map of key names to branches']
    primary = plan.primary
    if primary is None:
        return ['the schema has no selector whose branch it could choose']
    problems: List[str] = []
    for name, branch in rule.items():
        if not isinstance(branch, str) or branch not in primary.branches:
            problems.append(f'{name!r}: {branch!r} is no branch of {primary.name!r}')
            continue
        readers = sorted(other for other, leaves in primary.branches.items() if name in leaves)
        if name in plan.root_leaves or readers != [branch]:
            problems.append(f'{name!r} is no setting that branch {branch!r} alone reads (read by {readers})')
    return problems


def _named_leaves(plan: _Plan, name: str) -> List[_Leaf]:
    """
    Every leaf of the schema by its short name: the root's and those of every branch of every selector.

    Args:
        plan: The node's schema, indexed (``_index_schema``).
        name: The setting's short name.

    Returns:
        The leaves of that name; empty when the schema has none.
    """
    found = [plan.root_leaves[name]] if name in plan.root_leaves else []
    for selector in plan.selectors:
        found.extend(leaves[name] for leaves in selector.branches.values() if name in leaves)
    return found


def keep_empty_rule_problems(rule: Any, plan: _Plan) -> List[str]:
    """
    What is wrong with a ``legacy.keepEmpty`` rule, read against the node's schema.

    A well-formed rule is a non-empty list of setting short names, each a leaf
    of the schema on which an empty string differs from the default and is
    taken (``_empty_is_a_value``, wherever the schema declares that name). The
    converter skips an entry that is not (``_Component._keeps_empty``); CI
    runs this check over every shipped services file.

    Args:
        rule: The rule as the services file holds it.
        plan: The node's schema, indexed (``_index_schema``).

    Returns:
        The problems, one line each; empty when the rule is well formed.
    """
    if not isinstance(rule, list) or not rule:
        return ['not a non-empty list of setting names']
    problems: List[str] = []
    for name in rule:
        if not isinstance(name, str):
            problems.append(f'{name!r} is not a setting name')
            continue
        leaves = _named_leaves(plan, name)
        if not leaves:
            problems.append(f'{name!r} is no setting of the schema')
            continue
        refused = sorted(leaf.path for leaf in leaves if not _empty_is_a_value(leaf.descriptor))
        if refused:
            problems.append(
                f'{name!r} takes no empty string over its default at {refused} '
                '(a free-text string with a non-empty default, no choices, pattern, minimum length or requirement)'
            )
    return problems


# ============================================================================
# One component
# ============================================================================


class _Component:
    """The conversion of one component's config; collects its warnings and errors."""

    def __init__(self, component_id: str, provider: str, schema: Mapping[str, Any], legacy: Mapping[str, Any]):
        self.id = component_id
        self.provider = provider
        self.schema = schema
        self.legacy = legacy
        self.plan = _index_schema(schema)
        # The stored key whose own value chose the primary branch through legacy.selectedBy, if one did
        self.lifted_key: Optional[str] = None
        self.warnings: List[str] = []
        self.errors: List[str] = []
        self.profiles: Dict[str, Dict[str, Any]] = {
            str(k): v for k, v in (legacy.get('profiles') or {}).items() if isinstance(v, dict)
        }
        self.selector_key = legacy.get('selector') or 'profile'
        # A plain entry is dropped always, as before; an object {key, when} only where its when
        # holds (settle_dropped decides, per config, and adds those keys to self.dropped)
        entries = legacy.get('dropped') or []
        self.always: Set[str] = {entry for entry in entries if not isinstance(entry, dict)}
        self.conditional: Dict[str, Any] = _conditional_drops(entries, schema)
        self.dropped: Set[str] = set(self.always)

    # ---- refusal ------------------------------------------------------------

    def active_blocks(self, config: Mapping[str, Any]) -> Set[str]:
        """
        The names of the config's blocks that take effect: the ones a selector names.

        A block is a profile- or branch-named group. It takes effect when a
        value at the root names it (``"profile": "cloud-chat"`` in an old
        config, ``"model": "custom"`` in a current one), or when it is the
        legacy default profile of an old config that stores no selector. A
        group the schema declares (the ``parameters`` a C++ node reads its
        settings from) always takes effect. Any other block was left by an
        earlier selection and is never read.

        Fail closed: when a stored selector's value cannot be resolved (not one
        of the legacy profiles or of the schema selector's branches: an
        unknown name, a case mismatch, a ``${...}``), which block takes effect
        is unknown, so EVERY block counts, and an endpoint in any of them is
        read.

        Args:
            config: The stored config.

        Returns:
            The block names.
        """
        if self._selector_unresolved(config):
            return {name for name, value in config.items() if isinstance(name, str) and isinstance(value, dict)}
        names = {value for value in config.values() if isinstance(value, str)}
        default = self.legacy.get('default')
        if self.selector_key not in config and isinstance(default, str):
            names.add(default)
        # A group of the schema (a C++ node's ``parameters``) is no selection:
        # it always takes effect, so a key inside it is read. Taken from the
        # schema's own group declarations, so a group with no members counts too
        names.update(self.plan.groups)
        return names

    def _conditional_drop_blocks(self, config: Mapping[str, Any]) -> Set[str]:
        """
        The blocks a conditional ``legacy.dropped`` key is dropped from: the branches the config's selectors take.

        Each root selector's stored value, else its default (a current
        config never writes a root selector's default, yet the node reads
        that branch's block: a PAT pipe's token under ``pat``), an old
        pipe's profile (else the legacy default), and the schema's groups.
        Never a block merely named by another setting's text, which
        :meth:`active_blocks` counts (right for a refuse rule's fail-closed
        reading): a drop must not reach another mode's block, which keeps
        its settings for a switch back. With a selector whose value cannot
        be resolved, every block, as :meth:`active_blocks`.

        Args:
            config: The stored config.

        Returns:
            The block names.
        """
        if self._selector_unresolved(config):
            # Which branch takes effect is unknown: read as active_blocks does (every block)
            return self.active_blocks(config)
        # From the selectors themselves, never from any other root text: active_blocks
        # counts every root string as a block name (right for a refuse rule's fail-closed
        # reading), but a drop must not reach a block another setting's text happens to name
        current = self._reads_as_current(config)
        names = set(self.plan.groups)
        for selector in self.plan.selectors:
            if '.' in selector.path:
                continue
            value = config.get(selector.path)
            if isinstance(value, str):
                names.add(value)
            elif current and selector.path not in config and isinstance(selector.default, str):
                # A current config never writes a root selector's default; an old one selects by its profile
                names.add(selector.default)
        # An OLD pipe's profile, or the legacy default when it stores none. Never for a current
        # config: there a block of the legacy default's name is a branch kept for a switch back
        # (a chunker's sentence block beside strategy: token), whose settings stay
        if current:
            return names
        profile = config.get(self.selector_key)
        if isinstance(profile, str):
            names.add(profile)
        elif self.selector_key not in config and isinstance(self.legacy.get('default'), str):
            names.add(self.legacy['default'])
        return names

    def _reads_as_current(self, config: Mapping[str, Any]) -> bool:
        """
        Whether a config is current: it resolves as written, or once its plainly dropped keys are gone.

        The first two steps of :meth:`is_old_shape`, without its later ones, which read the
        conditional drops (and so this method's caller): a config that passes is current.

        Args:
            config: The stored config.

        Returns:
            True when the config is current.
        """
        if _resolves(self.schema, dict(config)) is None:
            return True
        kept, gone = self._without_dropped(config, set(self.always))
        return bool(gone) and _resolves(self.schema, kept) is None

    def _warn_blocks(self, config: Mapping[str, Any]) -> Set[str]:
        """
        The blocks a ``legacy.warn`` rule on a key the node DROPS reads: :meth:`active_blocks`, and default branches.

        A notice is for a value being removed, so it reads every block the
        removal reads (D29): the blocks that take effect, and a root
        selector's default branch, which a current config never writes (a
        Microsoft 365 app pipe's tenant under ``service`` with ``authType``
        left at its default). A superset of :meth:`active_blocks`, so such a
        rule only ever gains a notice. A rule on a key the node keeps, and
        every ``legacy.refuse`` rule, read :meth:`active_blocks` alone.

        Args:
            config: The stored config.

        Returns:
            The block names.
        """
        names = self.active_blocks(config)
        # An old config selects by its legacy profile, which active_blocks reads: a schema
        # selector it never stored has no default branch there (llm_qwen's stale qwen-flash)
        if self._selector_unresolved(config) or self.is_old_shape(config):
            return names
        for selector in self.plan.selectors:
            if '.' not in selector.path and selector.path not in config and isinstance(selector.default, str):
                names.add(selector.default)
        return names

    def _selector_unresolved(self, config: Mapping[str, Any]) -> bool:
        """
        Whether a selector the config stores holds a value that names no profile or branch.

        Args:
            config: The stored config.

        Returns:
            True when the legacy selector's value is not a legacy profile, or a
            schema selector's value is not one of its branches.
        """
        if self.selector_key in config:
            value = config[self.selector_key]
            if not isinstance(value, str) or value not in self.profiles:
                return True
        for selector in self.plan.selectors:
            if selector.path in config:
                value = config[selector.path]
                if not isinstance(value, str) or value not in selector.branches:
                    return True
        return False

    def refusal(self, config: Mapping[str, Any]) -> Optional[str]:
        """
        The fixed message of the first ``legacy.refuse`` rule the stored config meets, or None.

        A node that now reaches only its provider's own API (its service
        declares the provider's credential) refuses a pipe saved against any
        other endpoint, a self-hosted profile or a custom server URL, instead
        of converting it onto the provider: such a pipe never silently runs
        somewhere else. Each rule names a ``key``, matched as a dropped key is
        (at the root, by its short name, or inside a profile- or branch-named
        block; a dotted key is a path, see ``_values_named``), and either the
        values that are refused (``in``) or the only ones that are not
        (``notIn``; an empty value, the default, is never refused by it). Strings compare trimmed, case-insensitive and without a
        trailing slash. A provider whose every deployment has a host of its
        own names its domains instead (``hostNotUnder``): a non-empty value is
        refused unless it is a URL whose host is one of them or under one
        (a value with no host, a ``${...}`` included, is refused). Applies to a
        current config and an old one alike. A rule's ``absent`` is the value
        the OLD node ran on when the key was not stored (its default, which
        the editor never wrote): a config saved before the conversion (an old
        shape, or a current one still holding a dropped key) that stores no
        value for the key is judged as holding it. A config with neither
        signal is not, since it cannot be told from one saved after the
        node lost the key.

        Args:
            config: The stored config.

        Returns:
            The rule's ``message``, or None when no rule matches.
        """
        # A malformed rule is skipped, never raised on: a refuse block or a value list that is
        # not a list (a string would be read a character at a time). The shipped rules are
        # checked well formed in CI (test_every_shipped_refuse_rule_is_well_formed).
        # Only the blocks that take effect are read: one an earlier selection left
        # behind never refuses the pipe
        active = self.active_blocks(config)
        rules = self.legacy.get('refuse')
        for rule in rules if isinstance(rules, list) else []:
            if not isinstance(rule, dict):
                continue
            key, message = rule.get('key'), rule.get('message')
            if not isinstance(key, str) or not isinstance(message, str):
                continue
            refused_values, allowed_values = rule.get('in', []), rule.get('notIn', [])
            domains = rule.get('hostNotUnder', [])
            if not all(isinstance(values, list) for values in (refused_values, allowed_values, domains)):
                continue
            refused = {_endpoint_text(value) for value in refused_values}
            allowed = {_endpoint_text(value) for value in allowed_values} if 'notIn' in rule else None
            under = [_endpoint_text(domain).rstrip('.') for domain in domains] if 'hostNotUnder' in rule else None
            values = list(_values_named(config, key, active))
            # "absent": what the OLD node ran on when the key was not stored (its default, never
            # written). Read only for a config saved before the conversion: a current one without
            # the key cannot be told from one saved after the node lost it
            absent = rule.get('absent')
            if not values and isinstance(absent, str) and absent.strip():
                if self.is_old_shape(config) or self.current_less_dropped(config) is not None:
                    values = [absent]
            for value in values:
                text = _endpoint_text(value)
                if text in refused or (allowed is not None and text and text not in allowed):
                    return message
                if under is not None and text and not _host_under(text, under):
                    return message
        return None

    def notices(self, config: Mapping[str, Any]) -> List[str]:
        """
        The ``legacy.warn`` messages for the values the stored config holds, each naming its value.

        A key the node dropped whose value said WHERE requests went (a region, a
        server's URL) is never dropped silently: the conversion reports the
        value it held, so the person who picks the node's connection picks one
        for that place. Each rule names a ``key``, matched as a dropped key is
        (a dotted key is a path, see ``_values_named``),
        and a ``message`` in which ``{value}`` stands for the stored value
        (trimmed; a URL without its userinfo, query or fragment, see
        ``_named_value``). One message per distinct non-empty value. A rule
        marked ``"secret": true`` is on a key that held a secret (a key the
        node dropped for its connection): its message names nothing of the
        value, so it holds no ``{value}``, and it is given once when the key
        holds any non-empty value. It is how a notice reaches exactly the
        pipes saved before a conversion when the only key they all hold is
        the secret itself. Applies to a current config and an old one alike.
        A rule on a key the node drops (plainly or on its condition) reads
        the blocks that take effect and a root selector's default branch
        (:meth:`_warn_blocks`, D29); a rule on a key it keeps reads only the
        blocks that take effect (``active_blocks``).

        Args:
            config: The stored config.

        Returns:
            The messages, in rule order.
        """
        # A malformed rule is skipped, as a refuse rule is; the shipped ones are checked in CI
        found: List[str] = []
        rules = self.legacy.get('warn')
        for rule in rules if isinstance(rules, list) else []:
            if not isinstance(rule, dict):
                continue
            key, message = rule.get('key'), rule.get('message')
            if not isinstance(key, str) or not isinstance(message, str):
                continue
            # A key a conditional legacy.dropped entry keeps here (its when is false) is a
            # setting the node still reads: no notice says it went
            if self._kept_on_condition(key):
                continue
            # A key the node drops here, plainly or on its condition, is read in a default
            # branch's block too (D29): the notice is for a value being removed, from
            # wherever it is removed. A rule on a key the node keeps reads exactly the
            # blocks that take effect, as before
            if self._dropped_on_its_condition(key) or self._is_dropped(key, None, self.always):
                active = self._warn_blocks(config)
            else:
                active = self.active_blocks(config)
            if rule.get('secret') is True:
                # Never the value: the fixed message, once, when the key holds one
                if '{value}' not in message and message not in found:
                    if any(_named_value(value) for value in _values_named(config, key, active)):
                        found.append(message)
                continue
            if '{value}' not in message:
                continue
            for value in _values_named(config, key, active):
                text = _named_value(value)
                notice = message.replace('{value}', text)
                if text and notice not in found:
                    found.append(notice)
        return found

    def clamp(self, config: Mapping[str, Any]) -> Tuple[Optional[Dict[str, Any]], List[str]]:
        """
        Clamp to its nearest bound each root number ``legacy.clamped`` names that its schema's bounds refuse.

        Only the listed keys, only at the root (where a current config, and an old flat one, store a root
        leaf), and only a number: everything else in the config is left for the resolver to judge, any other
        out-of-range number included. The warning is the conversion's own clamp warning (``_coerce``). A value
        inside an old profile block is left to the conversion, which clamps it the same way. An entry that is
        no bounded numeric root leaf is skipped (``clamped_rule_problems``, which CI runs).

        Args:
            config: The stored config.

        Returns:
            ``(the config with those values clamped, or None when none was, the warnings)``.
        """
        names = self.legacy.get('clamped')
        kept: Dict[str, Any] = dict(config)
        notes: List[str] = []
        for name in names if isinstance(names, list) else []:
            leaf = _clamped_leaf(name, self.plan)
            value = kept.get(name) if leaf is not None else None
            if value is None or isinstance(value, bool) or not isinstance(value, (int, float)):
                continue
            # A finite float that is not whole on an integer setting is no value the clamp may guess at: the
            # resolver refuses it, in range or not. A whole float is clamped as an int
            if (
                leaf.descriptor.get('type') == 'integer'
                and isinstance(value, float)
                and math.isfinite(value)
                and not value.is_integer()
            ):
                continue
            clamped, note = _coerce(value, leaf.descriptor)
            if note:
                kept[name] = clamped
                notes.append(f'{leaf.name}: {note}')
        return (kept if notes else None), notes

    def state_key(self, config: Mapping[str, Any]) -> Optional[Dict[str, Any]]:
        """
        The old endpoint key a converted store node keeps (``legacy.stateKey``, O14/A9), or None.

        A store node's endpoint key named both its delta state (the key store)
        and the authority of every object URL it produced. The converted node
        keys by its connection, so without this it would scan everything once
        and every object would come out under a new URL. The rule rebuilds
        the OLD key, byte for byte, from the old config's values: ``key`` is a
        template (``{path}``, ``{path|default}``, and ``{=field}`` for a
        connection field the server fills at a run), and ``store`` (else
        ``storeWhenEmpty`` when it fills to nothing: the old node's default
        store, AWS) says which store that key belongs to, as the patterns a
        run's connection must match for the pin to hold. ``requires`` lists
        the paths the old node refused to run without: a config missing one
        never ran, so it has no old key to keep.

        Args:
            config: The stored (old) config.

        Returns:
            ``{"key": template, "store": [patterns]}``, or None when the node
            has no rule, the rule is malformed, a required value is missing,
            or a value it reads is no string.
        """
        rule = self.legacy.get('stateKey')
        if not isinstance(rule, dict) or set(rule) - STATE_KEY_RULE_MEMBERS:
            return None
        required = rule.get('requires', [])
        if not isinstance(required, list) or not all(isinstance(path, str) for path in required):
            return None
        if any(not isinstance(_get_path(config, path), str) or not _get_path(config, path) for path in required):
            return None
        key = _state_template(rule.get('key'), config)
        store = _state_template(rule.get('store'), config)
        if not key or store is None:
            return None
        if store_pattern(store):
            patterns = [store_pattern(store)]
        else:
            fallback = rule.get('storeWhenEmpty')
            if not isinstance(fallback, list) or not all(isinstance(entry, str) and entry for entry in fallback):
                return None
            patterns = [entry.lower() for entry in fallback]
        return {'key': key, 'store': patterns}

    def state_key_deferred(self, config: Mapping[str, Any]) -> Optional[Tuple[Dict[str, Any], str]]:
        """
        The old endpoint key kept for a run to finish, when a value it reads was set from a ``${ROCKETRIDE_*}`` variable.

        The conversion cannot read the variable, but the old node never did
        either: the server filled it (``resolve_pipeline_env``) before the
        node made its key. A run fills it the same way, so the pin keeps the
        reference as written, ``{"key": template}`` with no ``store``: a run
        derives the store from the key it resolves, through this very rule
        (``converter_pin``). While the variable holds the value it had, the
        key is the old one, byte for byte; a changed value gives a new key,
        and the old node would have rescanned too. Only when every value the
        store template reads is one the key template reads too, so the
        resolved key alone names the store.

        Args:
            config: The stored (old) config.

        Returns:
            ``(pin, path)``: the pin and the first path read from a variable;
            None when :meth:`state_key` makes the pin itself, or no run can.
        """
        rule = self.legacy.get('stateKey')
        if not isinstance(rule, dict) or set(rule) - STATE_KEY_RULE_MEMBERS:
            return None
        required = rule.get('requires', [])
        # A malformed rule (a path that is not text) makes no pin, as state_key decides, never an error
        if not isinstance(required, list) or not all(isinstance(path, str) for path in required):
            return None
        if any(not isinstance(_get_path(config, path), str) or not _get_path(config, path) for path in required):
            return None
        key_template, store_template = rule.get('key'), rule.get('store')
        if not isinstance(key_template, str) or not isinstance(store_template, str):
            return None

        def read(template: str) -> List[str]:
            return [match.group(2) for match in _STATE_PLACEHOLDER.finditer(template) if not match.group(1)]

        if not set(read(store_template)) <= set(read(key_template)):
            return None
        filled = [path for path in read(key_template) if _run_filled(_get_path(config, path))]
        key = _state_template(key_template, config, keep_references=True)
        if not filled or not key or _state_template(store_template, config, keep_references=True) is None:
            return None
        return {'key': key}, filled[0]

    def state_key_unread(self, config: Mapping[str, Any]) -> Optional[str]:
        """
        Why no old endpoint key could be kept for a config the old node did run with, or None.

        A value the key or store template reads that holds a brace no run
        fills (a placeholder the server would read as its own, a variable
        outside ``ROCKETRIDE_*``) makes no pin (:func:`_state_template`), and
        neither does :meth:`state_key_deferred`. The node then keys by its
        connection: one full scan, and every object under a new URL. That is
        said, never left silent.

        Args:
            config: The stored (old) config.

        Returns:
            The notice, naming the path; None when the node has no rule, the
            old node never ran (a required value is missing), or every value
            the templates read is readable.
        """
        rule = self.legacy.get('stateKey')
        if not isinstance(rule, dict) or set(rule) - STATE_KEY_RULE_MEMBERS:
            return None
        required = rule.get('requires', [])
        # A malformed rule (a path that is not text) makes no pin, as state_key decides, never an error
        if not isinstance(required, list) or not all(isinstance(path, str) for path in required):
            return None
        if any(not isinstance(_get_path(config, path), str) or not _get_path(config, path) for path in required):
            return None
        for template in (rule.get('key'), rule.get('store')):
            if not isinstance(template, str):
                continue
            for match in _STATE_PLACEHOLDER.finditer(template):
                if match.group(1):
                    continue
                value = _get_path(config, match.group(2))
                if isinstance(value, str) and ('{' in value or '}' in value):
                    return (
                        f'its old endpoint key was not kept: {match.group(2)} is set from a variable the conversion '
                        'cannot read, so the node scans its store in full once and its objects get new URLs'
                    )
        return None

    # ---- door scope ---------------------------------------------------------

    def _door_values(self, config: Mapping[str, Any], key: str) -> Tuple[bool, Any]:
        """
        Whether the stored config holds ``key``, and its value as the old node read it.

        The root first, then the blocks that take effect (``active_blocks``):
        the old merge (``flatten``) put a top-level key over a profile block's,
        unless the top-level value is null, which it skipped. An empty string
        is a value and still wins.

        Args:
            config: The stored config.
            key: The key's name.

        Returns:
            ``(present, value)``; a key stored only as a top-level null is
            present, with the value None.
        """
        if config.get(key) is not None:
            return True, config[key]
        active = self.active_blocks(config)
        for name, block in config.items():
            if name in active and isinstance(block, dict) and key in block:
                return True, block[key]
        return key in config, None

    def door_scope(self, config: Mapping[str, Any]) -> Tuple[Optional[Dict[str, Any]], List[str], List[str]]:
        """
        Rewrite an old database scope as the scope word its door takes, per ``legacy.doorScope`` (R7 §7.6).

        The three RocketRide database nodes named their database by ``scope``
        (``org``, ``team``, ``user``) and a hidden ``target`` (another team's or
        user's id). Their doors name a scope word instead. The rule
        ``{"scope": <key>, "target": <key>}`` reads both keys, at the root or
        in a block that takes effect, and applies to every config, current or
        old: the resolver does not hold a scope to its schema pattern, so an
        old value would otherwise resolve as current and reach the door. An
        old value or the presence of ``target`` marks the component; the pipe
        is REWRITTEN, never aliased at run time:

        - ``org`` (any case) becomes ``@org``, ``team`` becomes ``@team`` and
          ``user`` becomes ``@me`` (written, never omitted: an absent scope is
          the default ``@org``);
        - an empty (or blank) scope becomes ``@org``: the old nodes read it as
          ``config.get('scope') or 'org'``, the organization database, where
          the door would read it as the unscoped door (the caller's own);
        - an empty ``target`` is removed with it;
        - ``team`` with a team id: ``=team/<tid>``, whose
          reach the doors decide at the call; an id no scope can carry
          (``account.roots.check_id``) is refused, naming the fix;
        - ``user`` with a user id: refused, another person's database is not
          reachable (R49, C16);
        - ``org``, an empty or absent scope, or a scope word, with a target:
          refused, since the target names nothing the door can reach.

        An absent scope with no target (the schema's default, ``@org``), and a
        scope already a word, are left as they are. One warning names what was
        rewritten and what the new word names (``DOOR_SCOPE_MEANINGS``); it
        never claims the database the old value reached, since the new words
        follow the caller (R49).

        Args:
            config: The stored config.

        Returns:
            ``(the rewritten config, or None when nothing changed; the warnings;
            the errors)``. With errors the config is None.
        """
        # Step 1: no rule is no change; a malformed one cannot be read, so the component fails closed
        if 'doorScope' not in self.legacy:
            return None, [], []
        rule = self.legacy['doorScope']
        if door_scope_rule_problems(rule, self.plan):
            return None, [], [_MALFORMED_DOOR_SCOPE_RULE.format(provider=self.provider)]
        scope_key, target_key = rule['scope'], rule['target']

        # Step 2: the stored values; an old scope word is matched trimmed and in any case, and an empty or blank
        # scope is the old org default
        has_scope, scope = self._door_values(config, scope_key)
        has_target, target = self._door_values(config, target_key)
        old = scope.strip().lower() if isinstance(scope, str) and scope.strip().lower() in DOOR_SCOPE_WORDS else None
        target_text = '' if target is None else str(target).strip()
        if old is None and not has_target:
            return None, [], []

        # Step 3: a target names a database by id: only a team's has a scope, its id form =team/<tid>, when the id
        # is one a scope can carry (account.roots.check_id, as the resolver reads it; imported here, as the module
        # loads with the standard library alone)
        word: Optional[str] = DOOR_SCOPE_WORDS[old] if old is not None else None
        if target_text:
            named = repr(target_text)
            if old == 'team':
                from ai.account.roots import RootError, check_id

                try:
                    word = f'=team/{check_id(target_text, "team id")}'
                except RootError:
                    return None, [], [_DOOR_SCOPE_TEAM_TARGET.format(target=named)]
            elif old == 'user':
                return None, [], [_DOOR_SCOPE_USER_TARGET.format(target=named)]
            elif old in ('org', '') or not has_scope or scope is None:
                return None, [], [_DOOR_SCOPE_ORG_TARGET.format(target=named)]
            else:
                return None, [], [_DOOR_SCOPE_NEW_TARGET.format(target=named, scope=repr(scope))]

        # Step 4: the rewrite: both keys leave wherever they were read, and the word goes to the root
        active = self.active_blocks(config)
        out: Dict[str, Any] = {}
        for name, value in config.items():
            if name in (scope_key, target_key) and (word is not None or name == target_key):
                continue
            if name in active and isinstance(value, dict):
                value = {k: v for k, v in value.items() if k != target_key and (word is None or k != scope_key)}
            out[name] = copy.deepcopy(value)
        changes = []
        if word is not None:
            out[scope_key] = word
            # What the new word names, never "the same database": the id form names the team the target named
            meaning = DOOR_SCOPE_MEANINGS.get(word, 'the team the target named')
            changes.append(f'rewrote {scope_key} {scope.strip()!r} as {word!r} ({meaning})')
        if has_target:
            changes.append(
                f'removed {target_key}, which the scope word now names'
                if target_text
                else f'removed the empty {target_key}, which is no longer a setting'
            )
        return out, [f'{"; ".join(changes)}: the database door names a database by scope word alone'], []

    # ---- scope from paths ---------------------------------------------------

    def scope_from_paths(self, config: Mapping[str, Any]) -> Tuple[Optional[Dict[str, Any]], List[str], List[str]]:
        """
        A scope field read from the first segment of each path, per ``legacy.scopeFromPaths`` (E5 D2).

        A store node whose paths start with the bucket or container they read
        (``container/folder/*``) declares its credential scope on a field of
        its own (``containers``), which the connection must allow. A pipe
        saved before that field existed holds the names in its paths only, so
        the rule ``{"field": ..., "from": ..., "message": ...}`` fills the field
        from them: the first segment of each ``from`` item (a path string, or
        ``{"path": ...}`` as older pipes store one), without repeats, sorted,
        and a warning whose ``{value}`` names what was derived.

        A field that is set (anything but absent, None, ``''`` or ``[]``) is
        the person's and is never overwritten: every path must start with one
        of its names, and one that does not is refused. A string is one name
        (``"alpha"`` lists ``alpha``). A ``${...}`` placeholder, any other
        value that is no list of names, or a list with any entry that is no
        readable name (``["alpha", 7]``), cannot be checked here, so every path
        is refused (fail closed) with one fixed message. ``convert`` keeps a
        stored scope even when it equals the schema's default, so this check
        reads the scope the pipe was saved with.

        A first segment that is no single name (a wildcard, a ``${...}``, a
        scheme or a drive with its ``:``, ``.`` or ``..``, or whitespace at
        either edge, refused rather than trimmed, since a trimmed name may not
        be the one the node reads) cannot be derived and is refused, as is a
        path with a ``..`` segment anywhere, which climbs out of its first.
        No paths, nothing derived.

        A rule that is malformed against the node's schema
        (:func:`scope_rule_problems`) means the scope cannot be checked, so
        the component is refused with a fixed message naming the node (fail
        closed), paths or none; it is never written through. CI checks the
        shipped rules, but a node the node store serves is not in the
        repository. Unlike a malformed refuse or warn rule, which is skipped.

        Args:
            config: The component's config as it will be written.

        Returns:
            ``(the config with the field filled, or None when nothing changed;
            the warnings; the errors)``. With errors the config is None.
        """
        # Only an absent rule is no rule: an explicit null is a malformed one, refused below
        if 'scopeFromPaths' not in self.legacy:
            return None, [], []
        rule = self.legacy['scopeFromPaths']
        if scope_rule_problems(rule, self.plan, self.dropped | set(self.conditional)):
            return None, [], [_MALFORMED_SCOPE_RULE.format(provider=self.provider)]
        # Well formed: field and from are arrays the schema stores at the root
        field_name, source, message = rule['field'], rule['from'], rule['message']

        # Step 1: the first segment of every path, a path string or {path}
        items = config.get(source)
        segments: List[Tuple[str, str]] = []
        for item in items if isinstance(items, list) else []:
            path = item.get('path') if isinstance(item, dict) else item
            if not isinstance(path, str):
                # An entry that is no path cannot be checked, and skipping it would let whatever the
                # node makes of it run unscoped: refuse rather than read the rest
                return None, [], [_UNREADABLE_PATH.format(field=field_name, source=source)]
            if not path.strip():
                continue
            first = re.split(r'[/\\]', path.lstrip('/\\'), maxsplit=1)[0]
            if first:
                segments.append((path, first))
        if not segments:
            return None, [], []

        # Step 2: a segment that is no single name cannot be a scope, nor can a path that climbs out of it
        errors = []
        for path, first in segments:
            if _NOT_A_NAME.search(first):
                errors.append(
                    f'the {source} path {_named_value(path)} starts with {_named_value(first)}, which names no '
                    f'single one of its {field_name}: name each in its own path'
                )
            elif '..' in re.split(r'[/\\]', path):
                errors.append(
                    f'the {source} path {_named_value(path)} has a .. segment, so its first segment is not the '
                    f'one of its {field_name} it reads: write it without ..'
                )
        if errors:
            return None, [], errors

        # Step 3: a set field is the person's, never overwritten; every path must start with one of its names
        listed = config.get(field_name)
        if listed is not None and listed != '' and listed != []:
            if isinstance(listed, str) and '${' not in listed:
                listed = [listed]
            # Every entry must be a readable name: one that is not (a number, an empty
            # string, a ${...}) could be anything, so no path can be checked against the list
            if not isinstance(listed, list) or not all(_readable_name(name) for name in listed):
                return None, [], [_UNCHECKABLE_SCOPE.format(field=field_name, source=source)]
            names = set(listed)
            errors = [
                f'the {source} path {_named_value(path)} starts with {_named_value(first)}, which {field_name} '
                f'does not list: add it to {field_name} or remove the path'
                for path, first in segments
                if first not in names
            ]
            return None, [], errors

        # Step 4: none listed, so derive them, and say what was derived. More than the field
        # holds is refused here, naming it, never left for the resolver to fail on (R322)
        derived = sorted({first for _, first in segments})
        target = _root_array_leaf(self.plan, field_name)
        most = target.descriptor.get('maxItems') if target is not None else None
        if isinstance(most, int) and not isinstance(most, bool) and len(derived) > most:
            return (
                None,
                [],
                [
                    f'the {source} paths name {len(derived)} {field_name} ({", ".join(derived)}), more than the '
                    f'{most} {field_name} holds: split the pipe, or name fewer'
                ],
            )
        out = copy.deepcopy(dict(config))
        out[field_name] = derived
        named = ', '.join(_named_value(name) for name in derived)
        return out, [message.replace('{value}', named)], []

    # ---- detection ----------------------------------------------------------

    def is_old_shape(self, config: Mapping[str, Any]) -> bool:
        # A config the resolver accepts is current, whatever its keys are
        # named (a new branch block may share a name with an old profile)
        if _resolves(self.schema, dict(config)) is None:
            return False
        # So is one the resolver accepts once its dropped keys are gone: a
        # current config written before the node lost them, which
        # convert_pipeline drops those keys from (current_less_dropped)
        if self._less_dropped(config) is not None:
            return False
        # Not resolvable as written: it is OLD only when it carries a signal of
        # the old format; otherwise it is a current config with a mistake, which
        # the resolver reports at the door as before (never a conversion error)
        primary = self.plan.primary
        if self.selector_key in config and self.profiles and (primary is None or primary.name != self.selector_key):
            return True
        if any(key in self.profiles and isinstance(value, dict) for key, value in config.items()):
            return True
        known = self.dropped | set(self.legacy.get('renamed') or {}) | set(self.legacy.get('credential') or {})
        selector_names = {s.name for s in self.plan.selectors}
        leaves = self.plan.all_leaf_names()
        branch_only = leaves - set(self.plan.root_leaves)
        for key, value in config.items():
            if key in known or key.split('.')[-1] in known:
                return True
            # The old NESTED form of a renamed group (`auth: {enabled: true}`)
            if isinstance(value, dict) and any(f'{key}.{inner}' in known for inner in value):
                return True
            if key in OLD_EDITOR_STAMPS and key not in leaves and key not in selector_names:
                return True
            # The old FLAT form: a branch leaf written at the root (the old
            # default profile decided which branch it belonged to)
            if key in branch_only and not isinstance(value, dict):
                return True
        return False

    def _without_dropped(
        self, config: Mapping[str, Any], names: Optional[Set[str]] = None
    ) -> Tuple[Dict[str, Any], List[str]]:
        """
        The config less the keys its legacy block drops, and their names.

        A key goes at the root when it is dropped bare or by its short name,
        and inside a block when it is dropped bare, by its short name or
        qualified by the block's name (``<profile>.<key>``), as
        :meth:`_is_dropped` reads a key.

        Args:
            config: The stored config.
            names: The dropped keys to read; ``self.dropped`` when None.

        Returns:
            ``(the config without those keys, their names as paths)``.
        """
        names = self.dropped if names is None else names
        # A conditional key goes at the root and in the blocks that take effect, never from a
        # block the config does not select (another mode's settings, which it keeps)
        active = self._conditional_drop_blocks(config) if names - self.always else set()
        kept: Dict[str, Any] = {}
        gone: List[str] = []
        for key, value in config.items():
            if isinstance(key, str) and self._drops(key, None, names, active):
                gone.append(key)
                continue
            if isinstance(key, str) and isinstance(value, dict):
                inner: Dict[str, Any] = {}
                for name, item in value.items():
                    if isinstance(name, str) and self._drops(name, key, names, active):
                        gone.append(f'{key}.{name}')
                    else:
                        inner[name] = item
                value = inner
            kept[key] = value
        return kept, gone

    def _drops(self, key: str, block: Optional[str], names: Set[str], active: Set[str]) -> bool:
        """
        Whether ``names`` drop a key at the root (``block`` None) or in a block.

        A plain entry drops it in any block, as it always did; a conditional
        one at the root and in a block in ``active`` only (M2): a conditional
        key is still a setting of the schema, which a block of another mode
        keeps.
        """
        if self._is_dropped(key, block, names & self.always):
            return True
        return self._is_dropped(key, block, names - self.always) and (block is None or block in active)

    def taken_here(self, paths: Iterable[str]) -> str:
        """' in this configuration' when one of ``paths`` goes on a conditional ``legacy.dropped`` entry, else ''."""
        return ' in this configuration' if any(self.dropped_on_condition(path) for path in paths) else ''

    def _less_dropped(self, config: Mapping[str, Any]) -> Optional[Tuple[Dict[str, Any], List[str]]]:
        """
        The config less its dropped keys, when it carries some and resolves without them.

        Args:
            config: The stored config.

        Returns:
            ``(the config without those keys, their names)``, or None.
        """
        kept, gone = self._without_dropped(config)
        if gone and _resolves(self.schema, kept) is None:
            return kept, gone
        return None

    def current_less_dropped(self, config: Mapping[str, Any]) -> Optional[Tuple[Dict[str, Any], List[str]]]:
        """
        A current config that carries keys the node dropped: the config without them, and their names.

        The config as written does not resolve, and does once those keys are
        removed. It is current, written before the node lost the keys (a v3
        LLM pipe's ``apikey``, which is its connection's now): nothing is
        derived from an old profile, so a custom model's windows and every
        other value stay as written.

        Args:
            config: The stored config.

        A config that resolves as written keeps its keys, but for one a
        conditional ``legacy.dropped`` entry drops (:meth:`settle_dropped`):
        a key the schema still takes in another configuration, so its value
        resolves, and goes in this one.

        Returns:
            ``(the config without those keys, their names)``, or None when the
            config resolves as written (and holds no key dropped on its
            condition) or is not current without them.
        """
        if _resolves(self.schema, dict(config)) is None:
            kept, gone = self._without_dropped(config, self.dropped - self.always)
            if gone and _resolves(self.schema, kept) is None:
                return kept, gone
            return None
        return self._less_dropped(config)

    def dropped_on_condition(self, path: str) -> bool:
        """
        Whether a key goes on a conditional ``legacy.dropped`` entry, here, and on no plain one.

        Args:
            path: The key, bare, by its short name, or qualified by its block (``<block>.<key>``).

        Returns:
            True when this config drops it because its entry's ``when`` holds.
        """
        names = self.dropped - self.always
        parts = path.split('.')
        profile = parts[0] if len(parts) > 1 else None
        key = parts[-1] if profile is not None else path
        return self._is_dropped(key, profile, names) and not self._is_dropped(key, profile, self.always)

    def _kept_on_condition(self, key: str) -> bool:
        """Whether a key a conditional ``legacy.dropped`` entry names stays here: its ``when`` is false."""
        short = key.split('.')[-1]
        return (key in self.conditional or short in self.conditional) and not self._is_dropped(key, None)

    def _dropped_on_its_condition(self, key: str) -> bool:
        """Whether a key a conditional ``legacy.dropped`` entry names goes here: its ``when`` holds."""
        short = key.split('.')[-1]
        return (key in self.conditional or short in self.conditional) and self._is_dropped(key, None)

    def settle_dropped(self, config: Mapping[str, Any]) -> None:
        """
        Add to ``self.dropped`` each conditional ``legacy.dropped`` key whose ``when`` holds on this config.

        Called once per config, before anything reads the dropped keys (the
        notices, the detection, the conversion). Decided by
        ``task_credentials.when_holds``, the function that decides whether a
        credentials block applies, against this node's schema. Judged on the
        config as stored when it is current (it resolves, as written or less
        its dropped keys); else on the config as the old node read it
        (:meth:`_old_view`: its profile's values overlaid by the profile
        block and the top-level keys), since an old pipe holds its values in
        a profile block, never at the root. With the ``when`` false the key
        is a setting like any other: it is placed, kept and read.

        Args:
            config: The stored config.
        """
        if not self.conditional:
            return
        # Step 1: a current config, judged as stored
        self.dropped = set(self.always) | self._holding(config)
        if _resolves(self.schema, dict(config)) is None or self._less_dropped(config) is not None:
            return
        # Step 2: an old one, judged as the old node read it
        self.dropped = set(self.always) | self._holding(self._old_view(config))

    def _holding(self, view: Mapping[str, Any]) -> Set[str]:
        """The conditional keys one of whose ``when``s holds on ``view`` (``task_credentials.when_holds``)."""
        from .task_credentials import when_holds

        return {
            key
            for key, whens in self.conditional.items()
            if any(when_holds(when, self.provider, view, self.schema) for when in whens)
        }

    def _old_view(self, config: Mapping[str, Any]) -> Dict[str, Any]:
        """
        An old config as the old node read it (the FLATTEN step), with each renamed key under its new name too.

        Args:
            config: The stored config.

        Returns:
            Every effective key; empty when its profile is none of the old ones
            (which the conversion itself then refuses).
        """
        errors = list(self.errors)
        profile, user, from_profile = self.flatten(config)
        # Read for the when only: the conversion refuses a bad profile itself
        self.errors[:] = errors
        view = dict(user)
        for key, value in user.items():
            target, mapped = self._rename(key, value, profile)
            if target != key:
                view.setdefault(target, mapped)
        # The legacy selector's value is the profile the old node ran (FLATTEN reads it, never
        # keeps it): a when on that key reads it, mapped as the conversion maps it (L1)
        if isinstance(profile, str) and self.selector_key not in view:
            mapped = (self.legacy.get('profileMap') or {}).get(profile)
            view[self.selector_key] = mapped if isinstance(mapped, str) else profile
        return view

    # ---- flatten ------------------------------------------------------------

    def flatten(self, config: Mapping[str, Any]) -> Tuple[Optional[str], Dict[str, Any], Set[str]]:
        """The old merge: (profile, every effective key, the keys that came ONLY from the profile)."""
        profile = config.get(self.selector_key) if self.profiles else None
        if profile is None and self.profiles:
            profile = self.legacy.get('default')
        if self.profiles and (not isinstance(profile, str) or profile not in self.profiles):
            self.errors.append(
                f'profile {profile!r} is not one of the old profiles {sorted(self.profiles)} of {self.provider}'
            )
            return None, {}, set()
        # The profile's own values come first: the old run used them, so a
        # value the new branch does not default to has to be written
        user: Dict[str, Any] = {
            k: v for k, v in (self.profiles.get(profile) or {}).items() if k not in PROFILE_METADATA and v is not None
        }
        from_profile = set(user)
        nested = config.get(profile) if isinstance(profile, str) else None
        if isinstance(nested, dict):
            user.update(nested)
            from_profile -= set(nested)
        for key, value in config.items():
            if key == self.selector_key and self.profiles:
                continue
            if isinstance(key, str) and key in self.profiles and isinstance(value, dict):
                continue  # a profile block: the active one was taken above, the others are inactive
            if value is None:
                continue
            user[key] = value
            from_profile.discard(key)
        self._expand_groups(user, from_profile)
        return profile, user, from_profile

    def _expand_groups(self, user: Dict[str, Any], from_profile: Set[str]) -> None:
        """Expand an old nested group into dotted keys, so its members drive branch choice and placement."""
        leaves = self.plan.all_leaf_names()
        for key in list(user):
            value = user[key]
            if not isinstance(value, dict) or not value:
                continue
            if key in COMBO_BLOCKS or key.split('.')[-1] in leaves or key in self.profiles or key in OWNED_KEYS:
                # A block with its own meaning: a deleted combo, an object/open-group leaf, a
                # profile, or a key the resolver treats as not the node's (OWNED_KEYS)
                continue
            del user[key]
            for inner, inner_value in value.items():
                dotted = f'{key}.{inner}'
                user[dotted] = inner_value
                if key in from_profile:
                    from_profile.add(dotted)
            from_profile.discard(key)

    # ---- branches -----------------------------------------------------------

    def _rename(self, key: str, value: Any, profile: Optional[str]) -> Tuple[str, Any]:
        """Apply ``legacy.renamed`` / ``legacy.credential`` to one key; (new key or path, value)."""
        renamed = self.legacy.get('renamed') or {}
        credential = self.legacy.get('credential') or {}
        # A key from the profile-named block is addressed as `<profile>.<key>`
        # in the legacy tables (the LLM `custom.model`), else by itself
        names = ([f'{profile}.{key}'] if profile else []) + [key, key.split('.')[-1]]
        rule = next((table[n] for table in (renamed, credential) for n in names if n in table), None)
        if rule is None:
            return key, value
        if isinstance(rule, str):
            return rule, value
        target = rule.get('to', key)
        values = rule.get('values') or {}
        text = 'true' if value is True else 'false' if value is False else str(value)
        if text in values:
            return target, values[text]
        return target, value

    def _user_value_for(
        self, selector: _Selector, user: Mapping[str, Any], profile: Optional[str], from_profile: Set[str]
    ) -> Optional[str]:
        """The user's OWN value for ``selector`` (not the profile's): by its name, or through a rename that targets it."""
        own = user.get(selector.name) if selector.name not in from_profile else None
        if isinstance(own, str) and own in selector.branches:
            return own
        for key, value in user.items():
            if key in from_profile:
                continue
            target, mapped = self._rename(key, value, profile)
            if target != key and target == selector.name and isinstance(mapped, str) and mapped in selector.branches:
                return mapped
        return None

    def _selected_by(
        self,
        branches: Mapping[str, Any],
        values: Mapping[str, Any],
        user: Mapping[str, Any],
        from_profile: Set[str],
    ) -> Optional[str]:
        """
        The primary branch ``legacy.selectedBy`` names for a key the user set, or None.

        The rule maps an old key to the one branch of the primary selector
        that still reads it (``{"max_context_tokens": "manual"}``). The old
        node read the key under every profile; filed under a branch the pipe
        does not select, the value would be kept but never run. The user's own
        value (not the profile's, and not an empty one) that differs from the
        profile's value for the key selects the branch. A malformed entry, or
        one naming no branch, is skipped (``selected_by_rule_problems``, which
        CI runs).

        Args:
            branches: The primary selector's branches.
            values: The old profile's values.
            user: The flattened config.
            from_profile: The keys whose value came only from the profile.

        Returns:
            The branch, or None when no entry applies.
        """
        rule = self.legacy.get('selectedBy')
        if not isinstance(rule, dict):
            return None
        for name, branch in rule.items():
            if not isinstance(name, str) or not isinstance(branch, str) or branch not in branches:
                continue
            for key, value in user.items():
                if key in from_profile or key.split('.')[-1] != name:
                    continue
                if value is None or value == '' or value == values.get(name):
                    continue
                self.lifted_key = key
                return branch
        return None

    def choose_primary(
        self, selector: _Selector, profile: Optional[str], user: Dict[str, Any], from_profile: Set[str]
    ) -> Optional[str]:
        """The primary selector's branch for ``profile``; appends an error when none."""
        branches = selector.branches
        values = self.profiles.get(profile, {}) if profile is not None else {}
        # 1. The user's own value: an explicit override always wins
        own = self._user_value_for(selector, user, profile, from_profile)
        if own is not None:
            return own
        # 1b. A key the old node read under every profile that one branch alone reads now
        #     (legacy.selectedBy): the user's own value, other than the profile's, takes
        #     effect only there, so it selects that branch rather than being filed under it
        #     unread (a context optimizer's max_context_tokens under its auto profile)
        lifted = self._selected_by(branches, values, user, from_profile)
        if lifted is not None:
            return lifted
        # 2. The hand-verified map, the profile name, the profile's own value
        if profile is not None:
            mapped = (self.legacy.get('profileMap') or {}).get(profile)
            if isinstance(mapped, str) and mapped in branches:
                return mapped
            if profile in branches:
                return profile
        candidate = values.get(selector.name)
        if isinstance(candidate, str) and candidate in branches:
            return candidate
        # 3. The branch whose leaves fit the user's branch-only keys, when exactly one does
        root = set(self.plan.root_leaves)
        shorts = {k.split('.')[-1] for k in user if k not in from_profile}
        branch_only = shorts - root - OLD_EDITOR_STAMPS - self.dropped - PROFILE_METADATA - {selector.name}
        if branch_only:
            fits = [b for b, leaves in branches.items() if branch_only <= set(leaves)]
            if len(fits) == 1:
                return fits[0]
        # 4. No old selector at all, or the one generic profile: the schema's default branch
        if profile is None or (not values or set(self.profiles) <= {profile}):
            return str(selector.default) if selector.default is not None else None
        # 5. A retired profile whose migration note names a branch
        migration = values.get('migration')
        if isinstance(migration, str):
            for name in sorted(branches, key=len, reverse=True):
                if re.search(r'(?<![\w.-])' + re.escape(name) + r'(?![\w.-])', migration):
                    self.warnings.append(
                        f'profile {profile!r} is retired; converted to {selector.name}={name!r} as its migration note says'
                    )
                    return name
        # 6. An LLM profile with no counterpart: custom + the old model id
        if CUSTOM_BRANCH in branches and CUSTOM_MODEL_LEAF in branches[CUSTOM_BRANCH]:
            model = values.get('model') or user.get('model')
            if isinstance(model, str) and model:
                self.warnings.append(
                    f'profile {profile!r} has no counterpart; converted to {selector.name}={CUSTOM_BRANCH!r} '
                    f'with {CUSTOM_MODEL_LEAF}={model!r}'
                )
                user.setdefault(CUSTOM_MODEL_LEAF, model)
                return CUSTOM_BRANCH
        self.errors.append(
            f'profile {profile!r} of {self.provider} has no counterpart among {selector.name} values {sorted(branches)}'
        )
        return None

    def choose_branches(
        self, profile: Optional[str], user: Dict[str, Any], from_profile: Set[str]
    ) -> Dict[str, Optional[str]]:
        """A branch per selector: the primary by the profile rules, the others by value, else default."""
        choices: Dict[str, Optional[str]] = {}
        values = self.profiles.get(profile, {}) if profile is not None else {}
        for index, selector in enumerate(self.plan.selectors):
            if index == 0:
                choices[selector.name] = self.choose_primary(selector, profile, user, from_profile)
                continue
            own = self._user_value_for(selector, user, profile, from_profile)
            if own is None:
                candidate = values.get(selector.name)
                own = candidate if isinstance(candidate, str) and candidate in selector.branches else None
            if own is None and selector.default is not None:
                own = str(selector.default)
            choices[selector.name] = own
        return choices

    # ---- place --------------------------------------------------------------

    def _keeps_empty(self, leaf: _Leaf) -> bool:
        """
        Whether a stored empty string is written out on ``leaf``, rather than omitted.

        Only on a leaf the node's ``legacy.keepEmpty`` names, by its short name,
        and that still takes an empty string over its default
        (``_empty_is_a_value``): what an empty string meant to the old node
        (the langchain splitter's ``separator``: LangChain's own default) is
        verified by hand. A malformed rule keeps nothing
        (``keep_empty_rule_problems``, which CI runs).

        Args:
            leaf: The leaf the stored empty string would be written on.

        Returns:
            True when the empty string is kept.
        """
        rule = self.legacy.get('keepEmpty')
        if not isinstance(rule, list) or not any(name == leaf.name for name in rule if isinstance(name, str)):
            return False
        return _empty_is_a_value(leaf.descriptor)

    def _is_dropped(self, key: str, profile: Optional[str], names: Optional[Set[str]] = None) -> bool:
        dropped = self.dropped if names is None else names
        short = key.split('.')[-1]
        return key in dropped or short in dropped or (profile is not None and f'{profile}.{key}' in dropped)

    def inactive_branch_blocks(self, config: Mapping[str, Any], profile: Optional[str]) -> Dict[str, Any]:
        """Old inactive profile blocks whose name is also a NEW branch: the resolver keeps them, so does the converter."""
        branch_names = {b for s in self.plan.selectors for b in s.branches}
        return {
            key: value
            for key, value in config.items()
            if key != profile and key in branch_names and key in self.profiles and isinstance(value, dict)
        }

    def place_inactive_block(self, out: Dict[str, Any], name: str, block: Mapping[str, Any]) -> List[str]:
        """
        Write an old inactive block that names a new branch under that branch, less what has no place there.

        The old node never read a block its profile did not select, so nothing
        that ran depends on it; it is kept so switching back finds its values
        (plan 5.6.2). Its keys pass through the rules the active block's do: a
        profile's metadata goes silently, a ``legacy.dropped`` key goes (an old
        ``apikey`` or ``serverbase``: a secret or an endpoint is never carried
        into the converted pipe), and a ``legacy.renamed`` key takes its new
        name (the LLM ``custom.model`` is ``customModel``). A key the schema
        has no place for under the block goes too: the resolver rejects an
        unknown key under any branch, selected or not, so keeping it would
        fail the whole pipe over a block it never reads. Nothing in the block
        is refused or named: ``legacy.refuse`` and ``legacy.warn`` read only
        the blocks that take effect (``active_blocks``).

        Args:
            out: The converted config, written in place.
            name: The block's name, an old profile's and a new branch's.
            block: The block as stored.

        Returns:
            The paths (``<block>.<key>``) of the keys that went, other than
            metadata, for the conversion's one warning naming them.
        """
        gone: List[str] = []
        prefix = f'{name}.'
        for key, value in block.items():
            if key in PROFILE_METADATA:
                continue
            # A plain entry only: a conditional key is a setting of another mode, which an
            # unselected block keeps (it is dropped at the root and in a block that takes effect)
            if self._is_dropped(key, name, self.always):
                gone.append(f'{prefix}{key}')
                continue
            target, value = self._rename(key, value, name)
            path = target if target.startswith(prefix) else f'{prefix}{target}'
            if not self.plan.declares(path):
                gone.append(f'{prefix}{key}')
                continue
            # Into the block by name: a branch name may hold a dot (`gpt-5.2`), which a path split would break
            block_out = out.setdefault(name, {})
            _set_path(block_out, path[len(prefix) :], copy.deepcopy(value))
        return gone

    def convert(self, config: Mapping[str, Any]) -> Dict[str, Any]:
        """Convert one old-shape config to the new tree; errors and warnings accumulate on self."""
        profile, user, from_profile = self.flatten(config)
        if self.errors:
            return dict(config)
        choices = self.choose_branches(profile, user, from_profile)
        if self.errors:
            return dict(config)
        leaves = self.plan.leaves_for(choices)
        selector_names = {s.name for s in self.plan.selectors}
        out: Dict[str, Any] = {}
        # The two arrays legacy.scopeFromPaths reads, its scope field and the paths checked
        # against it: each is kept even when it equals the default, so the check reads the
        # scope and the paths the pipe was saved with, never deriving a scope in place of the
        # saved one nor finding no paths where the pipe has some. Other defaults still go.
        # A second, different value landing on one of them is refused (scope_written)
        # Only names: a field or from that is no string (a list) is a malformed rule, refused as
        # one when the scope is read, never a TypeError here first (R322)
        rule = self.legacy.get('scopeFromPaths')
        named = (rule.get('field'), rule.get('from')) if isinstance(rule, dict) else ()
        scope_arrays = {name for name in named if isinstance(name, str)}
        scope_written: Dict[str, Any] = {}
        lifted_paths: Set[str] = set()
        # The scope word legacy.doorScope wrote (an old empty scope is '@org') is written out even when it equals
        # the default: the pipe names the database it reached, never leaving it to a default that may change
        door_rule = self.legacy.get('doorScope')
        door_words = (
            {door_rule['scope']} if isinstance(door_rule, dict) and isinstance(door_rule.get('scope'), str) else set()
        )

        # Every selector whose chosen branch is not its default
        for selector in self.plan.selectors:
            branch = choices.get(selector.name)
            if branch is not None and branch != selector.default:
                _set_path(out, selector.path, branch)
        # A switched-away block that names a real branch survives (plan 5.6.2), less the keys
        # that have no place under it: its old apikey and serverbase go as the active block's do,
        # named in one warning, since the person never sees a block the pipe does not select
        inactive_gone: List[str] = []
        for key, block in self.inactive_branch_blocks(config, profile).items():
            inactive_gone.extend(self.place_inactive_block(out, key, block))
        if inactive_gone:
            self.warnings.append(
                f'removed {", ".join(inactive_gone)} from the settings of a profile the pipe does not select '
                f'({self.provider} keeps no such setting there)'
            )

        for key, value in user.items():
            if key in OWNED_KEYS:
                out[key] = value
                continue
            if key.split('.')[-1] in PROFILE_METADATA:
                continue
            # A key a conditional legacy.dropped entry drops here goes, though the schema
            # still has a place for it (another configuration takes it)
            if self._is_dropped(key, profile, self.dropped - self.always):
                continue
            # A key the active profile's qualified entry drops (cloud-hosted.host) goes here, before any
            # other branch's leaf of the same short name could take it: it is that profile's setting,
            # never the other branch's (a bare dropped key keeps today's order)
            if profile is not None and f'{profile}.{key}' in self.always:
                continue
            target, value = self._rename(key, value, profile)
            if target in selector_names:
                # The branch was chosen above; a user's own value that is none of
                # the branches, or that contradicts the branch chosen from another
                # key, is refused here rather than silently replaced
                selector = self.plan.selector(target)
                if key not in from_profile and selector is not None and str(value) != str(choices.get(target)):
                    if isinstance(value, str) and value in selector.branches:
                        self.errors.append(
                            f'{target}={value!r} contradicts {target}={choices.get(target)!r} chosen from the other keys'
                        )
                    else:
                        self.errors.append(
                            f'{target}={value!r} is not one of {sorted(selector.branches)} of {self.provider}'
                        )
                continue
            short = target.split('.')[-1]
            leaf = leaves.get(short)
            # A renamed/credential target is a schema PATH; prefer the leaf
            # whose path matches it exactly
            if leaf is None or (target != key and leaf.path != target):
                exact = next((entry for entry in leaves.values() if entry.path == target), None)
                leaf = exact or leaf
            takes_effect = leaf is not None
            if leaf is None:
                # A key of a branch other than the chosen one: the resolver keeps
                # it under its own branch, unvalidated, so switching back finds it
                others = self.plan.elsewhere(short, choices)
                if len(others) == 1:
                    leaf = others[0]
                elif len(others) > 1:
                    if key in from_profile:
                        continue
                    self.errors.append(
                        f'config key {key!r} belongs to several branches of {self.provider}: {sorted(o.path for o in others)}'
                    )
                    continue
            if leaf is None:
                if self._is_dropped(key, profile) or key in from_profile:
                    continue
                if key in COMBO_BLOCKS and isinstance(value, dict):
                    self.warnings.append(f'the {key!r} sub-provider block was removed with the combo pattern; dropped')
                    continue
                if isinstance(value, dict):
                    continue  # an empty group, or one made only of dropped keys
                if key in OLD_EDITOR_STAMPS:
                    continue
                self.errors.append(
                    f'config key {key!r} has no place in {self.provider}; it is none of {sorted(leaves)}'
                )
                continue
            if leaf.descriptor.get('type') == CONSTANT_TYPE:
                # The editor writes a constant's value as a marker (`mode: Source`,
                # `type`); a user's marker is kept, a stale override dropped
                if _is_default(value, leaf.descriptor):
                    if key not in from_profile:
                        _set_path(out, leaf.path, value)
                else:
                    self.warnings.append(
                        f'{leaf.name}={value!r} is fixed by the node now ({leaf.descriptor.get("default")!r}); the stored value was dropped'
                    )
                continue
            if value is None:
                continue
            # An empty string the old node ran on is kept where the node's legacy.keepEmpty
            # names the leaf and omitting it would run the new default instead (the splitter's
            # empty separator); anywhere else, or in a branch the pipe does not select, it goes
            if value == '' and not (takes_effect and self._keeps_empty(leaf)):
                continue
            if leaf.open_group:
                if value:  # an empty group is the editor's stub, not a value
                    _set_path(out, leaf.path, copy.deepcopy(value))
                continue
            value, note = _coerce(value, leaf.descriptor)
            if note:
                self.warnings.append(f'{leaf.name}: {note}')
            # The value that chose the branch (legacy.selectedBy) is what the old node ran on: it is
            # written even at the new default, and no other stored key (a block the old profile
            # never read) overwrites it
            if leaf.path in lifted_paths:
                continue
            if key == self.lifted_key:
                lifted_paths.add(leaf.path)
                _set_path(out, leaf.path, value)
                continue
            if _is_default(value, leaf.descriptor) and leaf.path not in scope_arrays and leaf.path not in door_words:
                continue
            if leaf.path in scope_arrays and leaf.path in scope_written and scope_written[leaf.path] != value:
                # Two keys (a root key, a group member, a renamed key) land on an array the
                # scope check reads: the last would win silently, so neither is chosen here
                self.errors.append(
                    f'the config sets {leaf.path} twice with different values (again from {key!r}): '
                    f'keep one, since the scope check reads only one'
                )
                continue
            if leaf.path in scope_arrays:
                scope_written[leaf.path] = value
            _set_path(out, leaf.path, value)

        # The result must be what the node will run
        problem = _resolves(self.schema, copy.deepcopy(out))
        if problem is not None:
            self.errors.append(f'the converted config of {self.provider} does not resolve: {problem}')
        return out


# ============================================================================
# A stored pin, checked at a run (O14/A9)
# ============================================================================


def state_key_rule(provider: Any) -> Optional[Dict[str, Any]]:
    """
    The ``legacy.stateKey`` rule of a node's service, or None (no provider, no rule, or a node the server cannot read).

    A node that declares ``"sync"`` has no rule here: a pin carries a
    caller-typed accessKeyId into the endpoint subkey, which is harmless only
    while the node never opens the key store every caller shares (the engine
    opens it for sync endpoints alone). CI refuses such a rule in a shipped
    services file (test_task_convert's _state_key_rule_problems); this refuses
    it at run time for a node deployed outside them, so its pin fills nothing.

    Args:
        provider: The component's provider.

    Returns:
        The rule as the services file declares it; None for a sync node.
    """
    if not isinstance(provider, str) or not provider:
        return None
    try:
        _schema, raw = default_schema_lookup(provider)
    except Exception:
        return None
    legacy = raw.get('legacy') if isinstance(raw, dict) else None
    rule = legacy.get('stateKey') if isinstance(legacy, dict) else None
    capabilities = raw.get('capabilities') if isinstance(raw, dict) else None
    if isinstance(capabilities, list) and 'sync' in capabilities:
        return None
    return rule if isinstance(rule, dict) else None


#: The longest pin key read back by a template of several captures: a real one is an account and a suffix. The bound
#: keeps the decoding's search small whatever an author writes into the pin; a one-capture key (a URL) needs no search.
_PIN_KEY_MAX = 2048

#: The most decodings of one key tried: each is a way the template's literal text can separate its values.
_PIN_DECODINGS_MAX = 64


def _pin_decodings(template: str, key: str) -> Iterator[Tuple[List[str], List[str]]]:
    """
    Every way ``key`` reads as ``template`` filled: the paths, and a brace-free value for each, in order.

    The template is literal text, ``{=field}`` tokens (literal too) and
    ``{path}`` captures. A value may contain the very text that separates it
    from the next (a ``/`` in an Azure ``endpointSuffix``), so no single
    split is right in advance: each one the literals allow is yielded,
    shortest first values first, and the caller keeps the one the rule
    fills back into this key. A value holds no brace, so a scan stops at
    the first ``{`` or ``}`` in the key: a key with a stray brace has no
    decoding, at no cost beyond reading it once.

    Args:
        template: The rule's key template.
        key: The stored pin's key.

    Yields:
        ``(paths, values)``, at most ``_PIN_DECODINGS_MAX`` of them.
    """
    parts: List[Tuple[str, Optional[str]]] = []  # (literal text before, the capture's path or None at the end)
    paths: List[str] = []
    at, literal = 0, ''
    for match in _STATE_PLACEHOLDER.finditer(template):
        literal += template[at : match.start()]
        if match.group(1):
            literal += match.group(0)
        else:
            parts.append((literal, match.group(2)))
            paths.append(match.group(2))
            literal = ''
        at = match.end()
    tail = literal + template[at:]
    yielded = 0

    def walk(index: int, pos: int, values: List[str]) -> Iterator[List[str]]:
        nonlocal yielded
        if yielded >= _PIN_DECODINGS_MAX:
            return
        if index == len(parts):
            if key[pos:] == tail:
                yielded += 1
                yield list(values)
            return
        before, _path = parts[index]
        if not key.startswith(before, pos):
            return
        start = pos + len(before)
        # A value ends before a brace: it never spans one
        brace = min((i for i in (key.find('{', start), key.find('}', start)) if i >= 0), default=len(key))
        if index + 1 == len(parts):
            # The last value ends where the tail begins: one place, no search
            end = len(key) - len(tail)
            if start <= end <= brace:
                yield from walk(index + 1, end, values + [key[start:end]])
            return
        after = parts[index + 1][0]
        # Each place the next literal begins is a possible end; with no literal between two values, each position is
        end = start if not after or key.startswith(after, start) else key.find(after, start + 1)
        while 0 <= end <= brace and yielded < _PIN_DECODINGS_MAX:
            yield from walk(index + 1, end, values + [key[start:end]])
            end = key.find(after, end + 1) if after else end + 1

    # One capture reads in one place, at no cost beyond reading the key (an S3 url of any length); only a
    # search between several captures is bounded by the key's length
    if len(parts) > 1 and len(key) > _PIN_KEY_MAX:
        return
    for values in walk(0, 0, []):
        yield paths, values


#: What a run logs when a stored pin is not one the conversion makes (``task_credentials.fill_state_key``); a
#: conversion notice quotes it for a kept key the run will refuse
PIN_NOT_CONVERTERS = 'A stored endpoint key pin is not one the conversion makes; the node keys by its connection'


def _capture_separators(template: str) -> List[str]:
    """
    The literal text between two consecutive ``{path}`` captures of a key template, each once, in order.

    A value holding one of them can split at it another way (:func:`_pin_decodings`), so the key may read back more
    than one way. A template of one capture has none.

    Args:
        template: The rule's key template.

    Returns:
        The separators; empty for a template of one capture.
    """
    separators: List[str] = []
    literal, seen, at = '', False, 0
    for match in _STATE_PLACEHOLDER.finditer(template):
        literal += template[at : match.start()]
        at = match.end()
        if match.group(1):
            literal += match.group(0)
            continue
        if seen and literal and literal not in separators:
            separators.append(literal)
        seen, literal = True, ''
    return separators


def converter_pin(rule: Any, pin: Any) -> bool:
    """Whether a stored pin is exactly one this rule's conversion makes (:func:`pin_store` gives its store)."""
    return pin_store(rule, pin) is not None


def pin_store(rule: Any, pin: Any) -> Optional[List[str]]:
    """
    The store patterns a stored pin holds for, when the pin is exactly one this rule's conversion makes (O14/A9).

    A pin sits in the node's config, which a pipe's author can write. The
    key it fills is the endpoint's subkey: the authority of every object URL
    the node makes and the service's ``key``. (The converted store nodes,
    objstore and azure, declare no ``sync`` capability, so the engine opens
    no key store under it.) A pin of the author's own making could name
    another store's key while matching the author's own connection. Only the
    conversion's own pins are taken: the key is parsed back through the
    rule's key template (each ``{path}`` a brace-free value, each
    ``{=field}`` as written), and the rule's own ``state_key`` over those
    values must give this very key and these very store patterns. A pin with
    no ``store`` (:meth:`_Component.state_key_deferred`: a key a run filled
    from a variable) takes the store the rule makes from its key; its key
    must still be exactly the rule's, and a reference a run left unfilled
    (the variable unset) holds a brace, so it parses as no key.

    Args:
        rule: The node's ``legacy.stateKey`` rule (:func:`state_key_rule`).
        pin: The stored pin: ``{"key": template, "store": [patterns]}``.

    Returns:
        The patterns for a pin the rule makes; None for anything else, a
        missing rule included.
    """
    if not isinstance(rule, dict) or not isinstance(pin, Mapping):
        return None
    template, key, store = rule.get('key'), pin.get('key'), pin.get('store')
    if not isinstance(template, str) or not isinstance(key, str):
        return None
    if 'store' in pin and not isinstance(store, list):
        return None
    if isinstance(store, list):
        # An exact host saved before store_pattern dropped a trailing dot (minio.example.com.) reads as it reads
        # now; a .suffix entry is compared as saved, so a saved pin never widens its store
        store = [
            (store_pattern(entry) or entry) if isinstance(entry, str) and not entry.startswith('.') else entry
            for entry in store
        ]
    component = _Component('pin', 'pin', {}, {'stateKey': rule})
    stores: List[List[str]] = []
    readings = 0
    for paths, values in _pin_decodings(template, key):
        readings += 1
        config: Dict[str, Any] = {}
        consistent = True
        for path, value in zip(paths, values):
            known = _get_path(config, path)
            if known is not None and known != value:
                consistent = False
                break
            _set_path(config, path, value)
        if not consistent:
            continue
        made = component.state_key(config)
        if made is None or made['key'] != key:
            continue
        if 'store' in pin:
            if made['store'] == store:
                return store
        elif made['store'] not in stores:
            stores.append(made['store'])
    # A pin with no store takes the store its key makes, only when every reading of the key makes the same one: a
    # key whose readings reached the cap may have one never read that makes another store, so it takes none
    if readings >= _PIN_DECODINGS_MAX:
        return None
    return stores[0] if len(stores) == 1 else None


# ============================================================================
# The pipeline
# ============================================================================


def _note(entries: List[Dict[str, Any]], component_id: Optional[str], message: str) -> Dict[str, Any]:
    """
    Append one ``{message, id}`` entry to a conversion's warnings or errors.

    Args:
        entries: The list to append to.
        component_id: The component the entry names, or None for the pipeline.
        message: The entry's text.

    Returns:
        The entry appended.
    """
    entry: Dict[str, Any] = {'message': message}
    if component_id is not None:
        entry['id'] = component_id
    entries.append(entry)
    return entry


def _pinned(
    converted: Dict[str, Any], worker: _Component, stored: Mapping[str, Any]
) -> Tuple[Dict[str, Any], List[str]]:
    """
    A converted config with the old endpoint key its node kept (``_Component.state_key``), when it has one.

    Only a conversion pins: a pipe saved current never ran the old node, so it
    has no old key to keep. A pin already in the config stays as it is: it was
    made from the first conversion's values, which a later one no longer has.

    Args:
        converted: The converted config, changed in place.
        worker: Its conversion.
        stored: The config as saved, which the old node ran with.

    Returns:
        ``(converted, notes)``: the notes say why a node that had an old key
        keeps none (:meth:`_Component.state_key_unread`).
    """
    notes: List[str] = []
    if STATE_KEY_FIELD not in converted:
        pin = worker.state_key(stored)
        if pin is not None:
            converted[STATE_KEY_FIELD] = pin
        elif (deferred := worker.state_key_deferred(stored)) is not None:
            converted[STATE_KEY_FIELD], path = deferred
            note = (
                f'its old endpoint key is kept while {path} holds the value it had: it is set from a variable a run '
                'fills, and if that value changes the node scans its store in full once and its objects get new '
                'URLs, as the old node would have'
            )
            # A value holding the text between two of the key's values reads back more than one way, and the run
            # refuses the key (R507: Azure's endpointSuffix with a '/'): said, never "kept" when it is not
            separators = _capture_separators(worker.legacy['stateKey']['key'])
            if separators:
                named = ' or '.join(f"'{text}'" for text in separators)
                note += (
                    f', and only while that value holds no {named}: one holding it reads back more than one way, '
                    f'so the run refuses the key ("{PIN_NOT_CONVERTERS}") and the node scans its store in full once'
                )
            notes.append(note)
        else:
            unread = worker.state_key_unread(stored)
            if unread is not None:
                notes.append(unread)
    return converted, notes


def _settle(
    result: ConvertResult,
    component: Dict[str, Any],
    component_id: str,
    worker: _Component,
    config: Dict[str, Any],
    messages: List[str],
) -> None:
    """
    Write one component's converted config, with the scope its paths name (``legacy.scopeFromPaths``).

    The warnings of the conversion so far are noted whatever happens. A path
    the scope refuses is an error, and the component keeps its config as
    saved, as a component whose conversion failed does.

    Args:
        result: The conversion's result, noted on and marked touched.
        component: The component, its config replaced when it changed.
        component_id: Its id, for the notes.
        worker: Its conversion.
        config: Its config as converted (or as saved, when it is current).
        messages: The warnings so far.
    """
    scoped, warnings, errors = worker.scope_from_paths(config)
    for message in [*messages, *warnings]:
        _note(result.warnings, component_id, message)
    if errors:
        for message in errors:
            _note(result.errors, component_id, message)
        return
    final = scoped if scoped is not None else config
    if final != component.get('config'):
        component['config'] = final
        result.touched = True


def pipeline_name_for(name_hint: Any, project_id: Any) -> str:
    """
    The name a nameless converted pipeline takes (plan 5.6.8).

    The caller's hint comes first (the IDE passes the file name without its
    extension), then the ``project_id``; a candidate that is empty, not a string
    or a GUID is skipped, since a GUID names no pipeline a person would know.

    Args:
        name_hint: The caller's suggestion, or None.
        project_id: The pipeline's ``project_id``, as stored.

    Returns:
        str: The first usable candidate, stripped, else ``Pipeline``.
    """
    for candidate in (name_hint, project_id):
        if not isinstance(candidate, str):
            continue
        name = candidate.strip()
        if name and not GUID_PATTERN.fullmatch(name):
            return name
    return DEFAULT_PIPELINE_NAME


#: What a value-free conversion notice says of a component the conversion changed, and of one it refused
#: (``value_free_entries``): the component is named, nothing it holds is quoted.
CONVERTED_VALUE_FREE = '{component}: its configuration was saved in an older format and was converted'
REFUSED_VALUE_FREE = '{component}: its configuration does not convert to the current format'
PIPELINE_CONVERTED_VALUE_FREE = 'the pipeline was saved in an older format and was converted'


def value_free_entries(result: ConvertResult) -> Tuple[Dict[int, Dict[str, Any]], List[Dict[str, Any]]]:
    """
    The conversion's warnings and errors rebuilt to name components and settings only, never a stored value.

    For a reply to a caller who never held the pipe (validate by app
    reference): a converter message may quote what the pipe holds (a
    legacy.warn rule's value, a clamped number, a profile's custom model id,
    a scope path, the resolver's own text), so no message text is reused.
    Each entry is built from structure alone: a sealed block's notice names
    its component and the settings lost (paths from the block's own list,
    which hold no value), every other warning says its component was
    converted, and every error says its component does not convert.

    Args:
        result: The conversion.

    Returns:
        ``(errors, warnings)``: ``id(original error entry) -> its value-free
        entry``, to replace each in a reply that already carries it; and the
        warnings, value-free, in their order.
    """
    sealed = {id(entry): (label, settings) for entry, label, settings in result.sealed}

    def rebuilt(entry: Dict[str, Any], kind: str) -> Dict[str, Any]:
        component = entry.get('id')
        if kind == 'warning' and id(entry) in sealed:
            label, settings = sealed[id(entry)]
            if settings is None:
                message = SEALED_REMOVED_UNLISTED.format(component=label)
            else:
                message = SEALED_REMOVED.format(component=label, settings=settings)
        elif component is None:
            message = PIPELINE_CONVERTED_VALUE_FREE
        else:
            template = CONVERTED_VALUE_FREE if kind == 'warning' else REFUSED_VALUE_FREE
            message = template.format(component=_named_text(str(component)))
        return {**({'id': component} if component is not None else {}), 'message': message}

    errors = {id(entry): rebuilt(entry, 'error') for entry in result.errors}
    # Several notices of one component rebuild to one sentence: it is said once
    warnings: List[Dict[str, Any]] = []
    for entry in result.warnings:
        said = rebuilt(entry, 'warning')
        if said not in warnings:
            warnings.append(said)
    return errors, warnings


def _drop_component_sealed(
    result: ConvertResult, component: Dict[str, Any], component_id: str, raw: Any, schema: Any
) -> None:
    """
    Remove a component's sealed blocks, unopened, and say what was lost: by its legacy selector when known.

    Named by the settings lost, never a value; a block whose every listed setting has its plain value
    beside it loses nothing, so it goes without a notice. The label is the stored name, cleaned as the
    paths are (it reaches a log line too). With no definition (an unknown node) the default selector
    key is read and no setting is marked required or optional.

    Args:
        result: The conversion, whose warnings, ``sealed`` and ``touched`` this updates.
        component: The component, whose config is replaced when a block went.
        component_id: Its id.
        raw: Its raw definition (with its ``legacy`` block), or None.
        schema: Its resolved schema, or None.
    """
    config = component.get('config')
    if not isinstance(config, dict):
        return
    legacy = raw.get('legacy') if isinstance(raw, dict) else None
    selector_key = (legacy.get('selector') if isinstance(legacy, dict) else None) or 'profile'
    default_profile = legacy.get('default') if isinstance(legacy, dict) else None
    unsealed, lost = _drop_sealed(config, selector_key, default_profile)
    if unsealed == config:
        return
    label = _named_text(component.get('name') if isinstance(component.get('name'), str) else str(component_id))
    if lost is None:
        notice = _note(result.warnings, component_id, SEALED_REMOVED_UNLISTED.format(component=label))
        result.sealed.append((notice, label, None))
    elif lost:
        settings = _settings_text(lost, _required_paths(schema))
        message = SEALED_REMOVED.format(component=label, settings=settings)
        result.sealed.append((_note(result.warnings, component_id, message), label, settings))
    component['config'] = unsealed
    result.touched = True


#: The name a single component is converted under (``convert_component``): the conversion never says a
#: pipeline that was never sent had no name.
SINGLE_COMPONENT_PIPELINE = 'Component'


def convert_component(component: Mapping[str, Any]) -> ConvertResult:
    """
    Convert one component as a start would convert it inside a pipeline (the single-component validate form).

    It is converted inside a one-component pipeline that has a name, so the
    result's warnings are the component's own and never a pipeline-level
    "had no name" notice for a pipeline the caller never sent.

    Args:
        component: The component as sent (``id``, ``provider``, ``config``, ...).

    Returns:
        The conversion of that one-component pipeline: its only component is
        ``result.pipeline['components'][0]``.
    """
    return convert_pipeline({'name': SINGLE_COMPONENT_PIPELINE, 'components': [component]})


def convert_pipeline(
    pipeline: Mapping[str, Any], schema_for: Optional[SchemaLookup] = None, *, name_hint: Optional[str] = None
) -> ConvertResult:
    """
    Convert ``pipeline`` to the current node-config format (plan 5.6.8).

    Args:
        pipeline: The flat pipeline dict (``components``, ``project_id``, ...), as read.
        schema_for: ``provider -> (resolved schema, raw definition)``; the engine's by default.
        name_hint: The name a nameless pipeline takes when the conversion fills
            it in (see :func:`pipeline_name_for`); the IDE passes its file name.

    Returns:
        ConvertResult: the pipeline to use (a copy; the input is never mutated),
        the warnings, the errors, and whether anything changed. With errors the
        returned pipeline carries the converted components that succeeded and
        the original config of those that did not.
    """
    lookup = schema_for or default_schema_lookup
    result = ConvertResult(pipeline=copy.deepcopy(dict(pipeline)))
    out = result.pipeline

    # Names are checked on every pipeline and FILLED only when a conversion
    # happened anyway, so the converted text is complete while a current
    # pipeline is never rewritten for a missing label
    pipeline_nameless = not isinstance(out.get('name'), str) or not out['name'].strip()
    nameless: List[Tuple[Dict[str, Any], str]] = []  # (component, fallback name)

    components = out.get('components')
    if not isinstance(components, list):
        return result

    for component in components:
        if not isinstance(component, dict):
            continue
        component_id = component.get('id')
        provider = component.get('provider')

        # A valid id and a name per component. A non-string id is the engine's
        # own structural error (and names no component); a placeholder in an id
        # is the placeholder check's error (plan 6.2); a string that breaks the
        # address grammar is refused here with the rule
        if not isinstance(component_id, str) or '${' in component_id:
            continue
        if not SEGMENT_PATTERN.fullmatch(component_id):
            _note(
                result.errors,
                component_id,
                f'component id {component_id!r} must be one dot-free segment of letters, digits, _ and - (B5)',
            )
            continue
        if not isinstance(provider, str) or not provider:
            _note(result.errors, component_id, 'the component names no provider')
            continue
        if provider in DELETED_PROVIDERS:
            _note(
                result.errors, component_id, f'provider {provider!r} was removed; address a published pipeline instead'
            )
            continue
        schema, raw = lookup(provider)
        # A sealed block an earlier version wrote goes, unopened, from every component before anything
        # reads its config, an unknown node's too (nothing else of it converts), so none survives
        _drop_component_sealed(result, component, component_id, raw, schema)
        if schema is None:
            continue  # the engine's structural validation names an unknown node; nothing to convert
        if not isinstance(component.get('name'), str) or not component['name'].strip():
            title = (raw or {}).get('title') if isinstance(raw, dict) else None
            nameless.append((component, title if isinstance(title, str) and title.strip() else component_id))

        # The config
        legacy = (raw or {}).get('legacy') if isinstance(raw, dict) else None
        config = component.get('config')
        if not isinstance(config, dict):
            continue

        if not isinstance(legacy, dict):
            continue
        worker = _Component(component_id, provider, schema, legacy)
        if not config:
            # Nothing to convert, and no paths to scope; a malformed scope rule (null included)
            # is still refused, as for any config, since the scope cannot be checked (R322)
            if 'scopeFromPaths' in legacy and scope_rule_problems(
                legacy['scopeFromPaths'], worker.plan, worker.dropped | set(worker.conditional)
            ):
                _note(result.errors, component_id, _MALFORMED_SCOPE_RULE.format(provider=provider))
            if 'doorScope' in legacy and door_scope_rule_problems(legacy['doorScope'], worker.plan):
                _note(result.errors, component_id, _MALFORMED_DOOR_SCOPE_RULE.format(provider=provider))
            continue
        # Which conditional legacy.dropped keys this config drops, decided once, before
        # anything reads the dropped keys: the refusal's "absent" evidence (a current config
        # still holding a dropped key was saved before the conversion), the notices, the
        # detection and the conversion
        worker.settle_dropped(config)
        # A pipe saved against an endpoint the node no longer reaches is refused with the
        # node's own message, before anything is dropped: it never runs somewhere else
        refusal = worker.refusal(config)
        if refusal is not None:
            _note(result.errors, component_id, refusal)
            continue
        # An old database scope is rewritten as its door's word before anything else reads the
        # config, or refused when it has none (R7): every later step sees the rewritten config
        rewritten, door_notes, door_errors = worker.door_scope(config)
        if door_errors:
            for message in door_errors:
                _note(result.errors, component_id, message)
            continue
        if rewritten is not None:
            config = rewritten
        # The numbers legacy.clamped names are brought within their bounds, named, before anything resolves the
        # config; nothing else of it changes, so every other value is still the resolver's to judge
        clamped, clamp_notes = worker.clamp(config)
        if clamped is not None:
            config = clamped
        # A dropped key that said where requests went is named, in either shape, never dropped silently
        notices = [*door_notes, *clamp_notes, *worker.notices(config)]
        less = worker.current_less_dropped(config)
        if less is not None:
            # Current but for keys the node dropped: they go, and nothing else changes
            kept, gone = less
            messages = [
                f'removed {", ".join(gone)}, which {provider} no longer takes{worker.taken_here(gone)}; '
                'the rest of its config is kept as written',
                *notices,
            ]
            kept, pin_notes = _pinned(kept, worker, config)
            _settle(result, component, component_id, worker, kept, [*messages, *pin_notes])
            continue
        if not worker.is_old_shape(config):
            # Current: only a scope read from its paths can change it. Its warn notices are noted as for
            # any other config: legacy.warn reads current and old alike
            _settle(result, component, component_id, worker, config, list(notices))
            continue
        converted = worker.convert(config)
        if worker.errors:
            for message in [*worker.warnings, *notices]:
                _note(result.warnings, component_id, message)
            for message in worker.errors:
                _note(result.errors, component_id, message)
            continue
        # Then the pin is read: the messages in one order, the pin's last as on every other path
        messages = [*worker.warnings, *notices]
        converted, pin_notes = _pinned(converted, worker, config)
        _settle(result, component, component_id, worker, converted, [*messages, *pin_notes])

    # The names: filled in a converted pipeline, reported otherwise
    if pipeline_nameless:
        fallback = pipeline_name_for(name_hint, out.get('project_id'))
        if result.touched:
            out['name'] = fallback
            _note(result.warnings, None, f'the pipeline had no name; named it {fallback!r}')
        else:
            _note(result.warnings, None, 'the pipeline has no name')
    for component, fallback in nameless:
        if result.touched:
            component['name'] = fallback
            _note(result.warnings, component['id'], f'the component had no name; named it {fallback!r}')
        else:
            _note(result.warnings, component['id'], 'the component has no name')
    return result
