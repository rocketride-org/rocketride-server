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
The pipeline ``parameters`` map and the per-call values it admits (plan 5.2, 5.4).

A ``.pipe`` exposes per-call parameters as a pure string map::

    "parameters": {"maxEdge": "depth_estimate_1.max_edge"}

public name -> ``nodeId.configKey``, where the FIRST segment is a component id
and the rest is the leaf's schema ``path`` (dotted for a leaf inside a group
or a selector branch) or a short key. Only a ``param``-flagged leaf may be
exposed: any leaf, a leaf inside any branch of a selector, a selector itself
or a whole array (plan 5.1). The resolver (``rocketlib.resolveConfig``) knows
which those are from the engine's ``params`` descriptors, and the engine
refuses the flag on credential-shaped leaves at load, so the same check
covers them here.

Two readers, one rule:

- ``validate_parameters`` checks the MAP itself, at validate, execute and
  publish (plan 5.4 items 1, 3, 4): well-formed, public names
  ``[A-Za-z0-9_]+``, every target naming an existing component and a
  ``param``-flagged leaf of it, in whichever branch.
- ``resolve_call_params`` turns the caller's ADMITTED params (public name ->
  value, already filtered by name against the map) into the per-node map the
  engine applies (``{nodeId: {path: value}}``) through the node's own
  overlay: the call's selector values apply FIRST, then every leaf must be
  one the resulting branch set reaches, and every value fits its leaf (an
  array's elements its item). Plan 5.4 item 5, the descriptor half; the map
  half is ``TaskControl.check_params``.

Errors follow the engine's own ``errors`` shape (``id`` + ``message``), so the
validate command appends them to the same list.
"""

import re
from typing import Any, Dict, List, Mapping, Optional, Tuple

# The resolver (rocketlib + node_config) is imported where it is used: the
# publish doors run this module inside the hermetic saas test harness, which
# has no engine, and a pipeline without a parameters map never needs it.

# ==== Constants ===============================================================

#: A public parameter name (plan 5.4 item 1).
PUBLIC_NAME = re.compile(r'^[A-Za-z0-9_]+$')


# ==== Helpers ====================================================================


def parse_target(target: Any) -> Optional[Tuple[str, str]]:
    """
    Split a map value ``nodeId.configKey`` into its component id and key.

    Args:
        target: The map value.

    Returns:
        ``(node_id, key)`` (the key keeps its own dots), or None when the
        value is not a string of at least two non-empty dot-separated segments.
    """
    # Step 1: only a string can be a target (the object form {node, key} is refused)
    if not isinstance(target, str):
        return None
    # Step 2: the FIRST dot separates the component id from the key; the key
    # keeps its own dots (a leaf inside a group is addressed by its schema path)
    node_id, dot, key = target.partition('.')
    # Step 3: every segment must be non-empty ('a.', '.b' and 'a..b' are malformed)
    if not dot or not node_id or not key or '' in key.split('.'):
        return None
    return node_id, key


def _components_by_id(pipeline: Mapping[str, Any]) -> Dict[str, Dict[str, Any]]:
    """The pipeline's components keyed by id (malformed entries skipped)."""
    out: Dict[str, Dict[str, Any]] = {}
    for component in pipeline.get('components') or []:
        # A component without a string id cannot be a target; the engine's
        # own structural validation reports it
        if isinstance(component, dict) and isinstance(component.get('id'), str):
            out[component['id']] = component
    return out


def _view_of(component: Mapping[str, Any]):
    """The component's resolved config view, or None when its provider or config does not resolve."""
    from rocketlib import ConfigError

    from .node_config import resolve_node_config

    # Step 1: a provider name and an object (or absent) config are the
    # resolver's preconditions; anything else is the component's own error
    provider = component.get('provider')
    config = component.get('config')
    if not isinstance(provider, str) or not provider or not isinstance(config, (dict, type(None))):
        return None
    # Step 2: resolve exactly as the node does at start (defaults applied,
    # active branch only), so the param set and the paths are the node's
    try:
        return resolve_node_config(provider, config or {})
    except (ConfigError, ValueError):
        # The config's own errors are reported by the config check; a map
        # target into a component that does not resolve is not a second error
        return None


# ==== The map ====================================================================


#: Maximum number of parameter errors returned by ``validate_parameters`` before truncating.
MAX_PARAMETER_ERRORS = 50


def validate_parameters(pipeline: Mapping[str, Any]) -> List[Dict[str, Any]]:
    """
    Check a pipeline's ``parameters`` map (plan 5.4 items 1, 3, 4).

    A target names one setting: a short name that a setting of more than one
    selector choice carries is refused, naming each path it could mean.
    Bounded at ``MAX_PARAMETER_ERRORS`` entries so large invalid maps return a bounded refusal.

    Args:
        pipeline: The pipeline dict (``components``, optional ``parameters``).

    Returns:
        Error entries ``{id, message}``; empty when the map is valid or absent.
        ``id`` is the target component when the entry names one, else
        ``'parameters'``.
    """
    # Step 1: no map is a valid map; a map that is not an object is one error
    parameters = pipeline.get('parameters')
    if parameters is None:
        return []
    if not isinstance(parameters, Mapping):
        return [{'id': 'parameters', 'message': 'parameters must be an object of public name -> nodeId.configKey'}]

    errors: List[Dict[str, Any]] = []

    def add(entry: Dict[str, Any]) -> bool:
        if len(errors) < MAX_PARAMETER_ERRORS:
            errors.append(entry)
            return False
        errors.append({'message': f'Additional parameter errors omitted (showing first {MAX_PARAMETER_ERRORS})'})
        return True

    components = _components_by_id(pipeline)
    # Each component's config is resolved at most once, however many names target it
    views: Dict[str, Any] = {}
    for name, target in parameters.items():
        label = str(name)
        # Step 2: the public name is what callers type (params={name: value})
        # and what the HTTP door reads off the query string: identifier-like only
        if not isinstance(name, str) or not PUBLIC_NAME.match(name):
            if add({'id': 'parameters', 'message': f'parameter name {label!r} must match [A-Za-z0-9_]+'}):
                break
            continue
        # Step 3: the target is nodeId.configKey, nothing else
        parsed = parse_target(target)
        if parsed is None:
            if add(
                {'id': 'parameters', 'message': f'parameter {label!r} must target nodeId.configKey, got {target!r}'}
            ):
                break
            continue
        # Step 4: the component must exist in THIS pipeline
        node_id, key = parsed
        component = components.get(node_id)
        if component is None:
            if add({'id': 'parameters', 'message': f'parameter {label!r} targets unknown component {node_id!r}'}):
                break
            continue
        # Step 5: the key must be a leaf of the node, in whichever branch, and
        # a param-flagged one; the resolver decides both (credential-shaped
        # leaves are never param-flagged, so one membership test covers the
        # engine's refusals)
        if node_id not in views:
            views[node_id] = _view_of(component)
        view = views[node_id]
        if view is None:
            # The component's own config error is reported with the component
            continue
        path = view.leaf_path(key)
        if path is None:
            if add({'id': node_id, 'message': f'parameter {label!r}: {node_id!r} has no config key {key!r}'}):
                break
        elif path not in view.param_paths:
            if add({'id': node_id, 'message': f'parameter {label!r}: {node_id}.{key} is not a per-call parameter'}):
                break
        elif path != key:
            # Step 6: a target names ONE setting. A short name resolves through
            # the choice the node has selected, so a name that a setting of more
            # than one choice carries would mean a different setting once the
            # selector changes: it is refused, naming each setting it could
            # mean. A target written as the setting's own path is never short
            candidates = sorted(p for p in view.param_paths if p == key or p.endswith('.' + key))
            if len(candidates) > 1 and add(
                {
                    'id': node_id,
                    'message': f'parameter {label!r}: {node_id}.{key} is ambiguous: name one of '
                    + ', '.join(f'{node_id}.{p}' for p in candidates),
                }
            ):
                break
    return errors


# ==== The map as a caller sees it ================================================

#: The descriptor members a caller is told about a parameter. ``tool`` says whether an LLM may set it.
_DESCRIBED = ('type', 'title', 'description', 'enum', 'minimum', 'maximum', 'tool')


def describe_parameters(pipeline: Mapping[str, Any]) -> List[Dict[str, Any]]:
    """
    A pipeline's parameters as a CALLER sees them: what interfaces() answers.

    One entry per public name, in the map's order: the name, the leaf's
    type, title, description, enum and bounds (the node's own params
    descriptor), its ``tool`` flag (whether an LLM may set it; false keeps
    agents off safety switches and budgets) and the default, which is what a
    call gets when it omits the parameter: the component's configured value,
    else the node's default.
    The target (nodeId.configKey) is NOT told: the pipeline's interior is
    the publisher's. A parameter is never credential-shaped (the engine
    refuses the flag on secret, env, oauth2, upload and constant leaves), so
    a default is plain configuration.

    Args:
        pipeline: The pipeline dict (components, optional parameters).

    Returns:
        [{name, type, title, description, default, tool, enum?, minimum?,
        maximum?, items?}] (``items`` is ``{type}``, a list parameter's
        single-value item type); an entry whose target does not resolve to a
        param-flagged leaf is left out (the map's own validation reports
        it at validate and publish).
    """
    parameters = pipeline.get('parameters')
    if not isinstance(parameters, Mapping):
        return []
    components = _components_by_id(pipeline)
    views: Dict[str, Any] = {}
    out: List[Dict[str, Any]] = []
    for name, target in parameters.items():
        # Step 1: the entry must name a component of this pipeline and a key
        parsed = parse_target(target)
        if not isinstance(name, str) or parsed is None:
            continue
        node_id, key = parsed
        component = components.get(node_id)
        if component is None:
            continue
        if node_id not in views:
            views[node_id] = _view_of(component)
        view = views[node_id]
        if view is None:
            continue
        # Step 2: the leaf and its self-contained descriptor
        path = view.leaf_path(key)
        descriptor = next(
            (d for d in view.params if isinstance(d, dict) and d.get('field') == path),
            None,
        )
        if path is None or descriptor is None:
            continue
        # Step 3: the default is the value the node runs with when the call
        # omits the parameter: the resolved value of the active branch, else
        # (a leaf of a branch the config does not select) the node's default,
        # which is never a deprecated choice (the leaf's own descriptor says
        # which choices are; the parameter's carries their values only)
        default = view.leaf_default(path)
        values = view.to_dict()
        leaf = None
        for short in values:
            if short != 'node' and view.path_of(short) == path:
                default = values[short]
                leaf = view.descriptor_of(short)
                break
        entry: Dict[str, Any] = {'name': name, 'default': default}
        for member in _DESCRIBED:
            if descriptor.get(member) is not None:
                entry[member] = descriptor[member]

        # Step 4: a list names the type of its items, so a caller that can
        # only send text (the HTTP doors' query string) converts each one.
        # The engine writes the item into the parameter's own descriptor
        # (services.cpp), so a leaf of a branch the saved config does not
        # select, which a call may select with its own parameters, has it
        # too; the leaf the active branch resolved is read first. An item
        # that is a group of fields names none
        item = (_item_type(leaf) or _item_type(descriptor)) if descriptor.get('type') == 'array' else None
        if item is not None:
            entry['items'] = {'type': item}
        out.append(entry)
    return out


def _item_type(leaf: Optional[Mapping[str, Any]]) -> Optional[str]:
    """
    The single-value type of an array leaf's items.

    Args:
        leaf: The array leaf's resolved descriptor or its parameter
            descriptor, or None when there is none.

    Returns:
        The item's ``type`` (``string``, ``integer``, ``number``,
        ``boolean`` ...), or None when the leaf is unknown, declares no item,
        or its item is an object or a group of fields.
    """
    # Step 1: the item, under either name a schema gives it
    item = (leaf.get('item') or leaf.get('items')) if leaf is not None else None
    if not isinstance(item, Mapping):
        return None

    # Step 2: only a single value has a type a text item converts to
    kind = item.get('type')
    if not isinstance(kind, str) or kind == 'object' or 'properties' in item:
        return None
    return kind


# ==== The per-call values ======================================================


def resolve_call_params(
    pipeline: Mapping[str, Any],
    parameters: Mapping[str, Any],
    admitted: Mapping[str, Any],
    views: Optional[Dict[str, Any]] = None,
) -> Tuple[Dict[str, Dict[str, Any]], List[Dict[str, str]]]:
    """
    Turn admitted per-call params into the per-node map the engine applies (plan 5.4 item 5, 5.1).

    A node's values go through the node's own overlay together, exactly as
    its ``settings`` will read them: selector values apply FIRST (the view is
    re-resolved for the call's branch set, cached on the view), then every
    leaf must be one that branch set reaches, and every value must fit its
    leaf (type, bounds, enum; an array's elements against its item). A
    target that is not a ``param``-flagged leaf is refused. Values are
    LITERAL: nothing is env-expanded here (plan 0 S5).

    Args:
        pipeline: The control's pipeline.
        parameters: The control's ``parameters`` map (public name -> target).
        admitted: The caller's params, already admitted by public name.
        views: A cache of resolved views by component id the caller keeps for
            the pipeline's life (a control's pipeline is fixed for its life),
            so the schema is resolved once per component, not once per request
            (and each distinct selector-moving map once per view).
            None resolves afresh.

    Returns:
        ``(per_node, errors)``: ``{nodeId: {path: value}}`` keyed by the leaf's
        schema path, and ``[{name, reason}]`` for every refused value. Both go
        to the caller (``TASK_PARAM_REJECTED``'s ``errors``): ``name`` is the
        public name, and a reason names settings by their public names, the
        choices or bounds the leaf allows and the type it expects, never a
        component, a schema path or the value sent.
    """
    from rocketlib import ConfigError

    per_node: Dict[str, Dict[str, Any]] = {}
    errors: List[Dict[str, str]] = []
    components = _components_by_id(pipeline)
    if views is None:
        views = {}

    # Step 1: each public name -> (node, leaf path), grouped per node so a
    # node's selector values and leaves are judged together
    by_node: Dict[str, Dict[str, Any]] = {}
    names: Dict[Tuple[str, str], str] = {}
    for name, value in admitted.items():
        # The name was admitted against the map already, so a missing or
        # malformed target is the map's fault (an older artifact), reported
        # by name like every other refusal
        parsed = parse_target(parameters.get(name))
        if parsed is None:
            errors.append({'name': str(name), 'reason': 'the parameters map does not name a nodeId.configKey target'})
            continue
        # The node's resolved view: resolved once per component into the
        # caller's cache; a component that does not resolve is not retried
        # per request either
        node_id, key = parsed
        if node_id not in views:
            component = components.get(node_id)
            views[node_id] = _view_of(component) if component is not None else None
        view = views[node_id]
        # A reason names the parameter, never its target: the component and the
        # config key are the pipeline's interior (describe_parameters)
        if view is None:
            errors.append({'name': str(name), 'reason': 'the setting it targets does not resolve in this pipeline'})
            continue
        path = view.leaf_path(key)
        if path is None:
            errors.append({'name': str(name), 'reason': 'the setting it targets is not one its node has'})
            continue
        # Two names for one leaf would leave only the last value to validate
        other = names.get((node_id, path))
        if other is not None:
            errors.append({'name': str(name), 'reason': f'sets the same config key as {other!r}; supply one of them'})
            continue
        by_node.setdefault(node_id, {})[path] = value
        names[(node_id, path)] = str(name)

    # Step 2: one overlay per node, the node's settings in miniature, so the
    # data path and the node can never disagree about what is admissible. Its
    # reasons call each setting by the public name the call gave it, never by
    # its schema path (reference.linkValidity is the node's; linkValidity is
    # the caller's)
    for node_id, values in by_node.items():
        try:
            views[node_id].overlay(values, {path: names[(node_id, path)] for path in values})
        except ConfigError as e:
            problems = e.problems or {path: str(e) for path in values}
            errors.extend(
                {'name': names.get((node_id, path), path), 'reason': reason} for path, reason in problems.items()
            )
            continue
        # Keyed by the leaf's schema path, which settings.overlay reads
        per_node[node_id] = dict(values)
    return per_node, errors
