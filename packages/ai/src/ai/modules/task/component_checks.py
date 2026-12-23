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
What a start refuses in a pipeline's components, checked the same way wherever a pipeline is taken in.

A start refuses a component whose id a run's address cannot hold, whose
provider no node serves, or whose config its node's schema refuses. Validate
names each of these on its errors list; publish refuses a pipeline that holds
one, so nothing reaches the registry that its first start would refuse. Both
read the node's definition the way a start does (``node_config.node_schema``:
the engine's registry, then the node store), so a node installed from the
store is checked like any other. ``publish_problem`` is the whole of what
publish refuses in a pipe's content, the one check every deployment backend
runs.
"""

from typing import Any, Dict, Iterable, List, Mapping, Optional, Set, Tuple

from rocketlib import ConfigError, reserved_problems, resolveConfig

from ai.common.node_config import node_schema
from ai.common.parameters import validate_parameters

from .address import validate_segment
from .interfaces import CONST_SOURCE_CLASS_TYPE, SOURCE_KINDS
from .pipeline import (
    engine_env_macro_errors,
    format_marker_problem,
    node_name_problem,
    non_finite_number_errors,
    resolve_implied_source,
    without_notes,
)
from .types import TaskError


def component_problems(components: Any, structural: bool) -> List[Dict[str, Any]]:
    """
    One ``{id, message}`` entry per component problem a start refuses, in the pipeline's order.

    Args:
        components: The pipeline's ``components`` list, or ``[component]`` for the single-component form.
        structural: Also name a component that is not an object, names no provider or names one no node
            serves, in the engine's own words. Validate leaves these to the engine, which names them on the same
            errors list; publish runs no engine, so it asks for them. A component with no config is read as an
            empty one in both forms, as a start reads it: its task file writes every component an empty config.

    Returns:
        The entries: an id that is not one dot-free segment (the start's words), the structural problems when
        asked, a node that cannot run in a pipeline (an internal engine node with no lanes, ``_runs_in_a_pipeline``),
        and a config its node's schema refuses (the resolver's words, after the provider).
    """
    problems: List[Dict[str, Any]] = []
    for component in components if isinstance(components, list) else []:
        if not isinstance(component, dict):
            if structural:
                problems.append({'message': 'Component must be an object'})
            continue
        component_id = component.get('id')
        if isinstance(component_id, str) and component_id:
            try:
                validate_segment(component_id, 'componentId')
            except TaskError as error:
                problems.append({'id': component_id, 'message': str(error)})
        provider = component.get('provider')
        if not isinstance(provider, str) or not provider:
            if structural:
                problems.append(
                    {'id': component_id, 'message': f"Component {component_id} 'provider' must be a non-empty string"}
                )
            continue
        schema = node_schema(provider)
        if schema is None:
            if structural:
                problems.append(
                    {
                        'id': component_id,
                        'message': (
                            f'Component {component_id} names provider {provider}, which is not a service on this '
                            'engine; use a provider from the service catalog'
                        ),
                    }
                )
            continue
        # An internal engine node with no lanes serves no pipeline (zip, indexer): every start of it fails in the
        # engine, so it is named here, in plain words, before one is tried or published
        if not _runs_in_a_pipeline(provider):
            problems.append(
                {'id': component_id or provider, 'message': _CANNOT_RUN.format(id=component_id, provider=provider)}
            )
            continue
        # No config is an empty one, as a start reads it (the task file writes every component one)
        config = component.get('config')
        if config is None:
            config = {}
        if not isinstance(config, dict):
            problems.append({'id': component_id or provider, 'message': f'{provider}: config must be an object'})
            continue
        try:
            resolveConfig(schema, config, provider=provider)
        except ConfigError as error:
            problems.append({'id': component_id or provider, 'message': f'{provider}: {error}'})
    return problems


def stray_connection_problems(components: Any) -> List[Dict[str, Any]]:
    """
    One ``{id, message}`` entry per component naming a connection where its node takes none, in order.

    The start's own check, in its words: a node whose service declares no credential, or whose declaration's ``when``
    does not hold on its config (``task_credentials.node_credential``), refused for holding a ``connection`` key
    (``task_credentials.stray_connection``). Validate names the same through its connection check, so only publish
    asks this. A component whose declaration cannot be read is left to the start, which names that.

    Args:
        components: The pipeline's ``components`` list.

    Returns:
        The entries, each the start's refusal.
    """
    from .task_credentials import node_credential, stray_connection

    problems: List[Dict[str, Any]] = []
    for component in components if isinstance(components, list) else []:
        if not isinstance(component, dict):
            continue
        component_id, provider, config = component.get('id'), component.get('provider'), component.get('config')
        if not isinstance(provider, str) or not provider or not isinstance(config, dict):
            continue
        try:
            if node_credential(provider, config) is not None:
                continue
        except ValueError:
            continue
        stray = stray_connection(str(component_id or ''), config)
        if stray is not None:
            problems.append({'id': component_id, 'message': stray})
    return problems


#: The warning validate adds when it can check node rules on no node: they are checked from a source
NO_SOURCE_NODE_RULES = 'Node rules (a reserved value, say) are checked from a source: pass one to check them.'


def reached_ids(pipeline: Dict[str, Any], sources: Iterable[str]) -> Optional[Set[str]]:
    """
    The ids of the components a start from any of ``sources`` would build: the engine's own walk, never a second one.

    The walk (``engine_key.pipeline_stack``, the engine's ``computePipelineStack``) is the source, every component its
    data reaches over input lanes, then every component a member invokes over a control connection, with that one's
    own consumers, until nothing more joins. Its members are what a source reaches over those connections, so the
    members of several sources are those of one entry feeding them all: several sources are walked once, from an
    entry added to a copy of the pipeline with an input into each of them, and that entry is left out of the set.
    So the cost is one engine walk whatever the number of sources. A pipeline the walk cannot resolve (two components
    with one id, a member with no provider) gives no set: it is not an error here, since the ordinary checks name
    what is wrong.

    Args:
        pipeline: The whole pipeline (``components``).
        sources: The entry components to walk from.

    Returns:
        The reached ids, or None when this process has no engine to walk with (the node rules are then not applied).
    """
    from .engine_key import pipeline_stack

    # The sources once each; one is walked from itself, several from one entry that feeds them all
    entries = list(dict.fromkeys(sources))
    if not entries:
        return set()
    spec, start = (pipeline, entries[0]) if len(entries) == 1 else _entered_by_all(pipeline, entries)

    try:
        stack = pipeline_stack(spec, start)
    except Exception:
        return set()
    if stack is None:
        return None
    reached = {str(entry.get('id')) for entry in stack.get('components') or [] if entry.get('id')}

    # The added entry is no component; every source is reached, as its own walk starts at it
    if len(entries) > 1:
        reached.discard(start)
        reached.update(entries)
    return reached


def _entered_by_all(pipeline: Dict[str, Any], sources: List[str]) -> Tuple[Dict[str, Any], str]:
    """
    A copy of a pipeline with one more entry, an id no component holds, feeding each of ``sources`` on an input.

    The engine's walk from that entry reaches what a walk from any of the sources reaches, and only that: it is a
    member feeding each source, and nothing else names it.

    Args:
        pipeline: The whole pipeline (``components``); left as it is.
        sources: The ids of the components the entry feeds.

    Returns:
        ``(spec, entry)``: the copy, and the added entry's id.
    """
    components = pipeline.get('components')
    components = components if isinstance(components, list) else []

    # An id no component holds, so no edge of the pipeline names the entry
    held = {component.get('id') for component in components if isinstance(component, dict)}
    entry = 'entry'
    while entry in held:
        entry += '_'

    # Each source gains an input from the entry (the lane is no matter to the walk); every other component, and
    # the pipeline's own dicts, are left as they are
    wanted = set(sources)
    fed: List[Any] = []
    for component in components:
        inputs = component.get('input') if isinstance(component, dict) else None
        if isinstance(component, dict) and component.get('id') in wanted and isinstance(inputs or [], list):
            component = {**component, 'input': [*(inputs or []), {'lane': 'text', 'from': entry}]}
        fed.append(component)
    return {**pipeline, 'components': fed}, entry


def entry_sources(pipeline: Dict[str, Any]) -> List[str]:
    """
    Every component a published pipeline can be entered by: each one whose config's mode is ``Source``, and
    ``pipeline.source`` when it names one.

    Args:
        pipeline: The whole pipeline.

    Returns:
        The source ids, in the pipeline's order, once each.
    """
    sources: List[str] = []
    named = pipeline.get('source')
    for component in pipeline.get('components') or []:
        if not isinstance(component, dict):
            continue
        config = component.get('config')
        if isinstance(config, dict) and config.get('mode') == 'Source' and isinstance(component.get('id'), str):
            sources.append(component['id'])
    if isinstance(named, str) and named and named not in sources:
        sources.append(named)
    return sources


def node_rule_problems(components: Any, reached: Optional[Set[str]]) -> List[Dict[str, Any]]:
    """
    One ``{id, message}`` entry per node rule a reached component's config breaks, in the pipeline's order.

    A node rule is a declaration on a field that is not part of resolving a config (``reserved``: values the field
    may not take); the node holds it at its own validate and at each call, and this applies the same declaration,
    in the same words, before the node is ever called. Only the components in ``reached`` are checked: a component
    no source reaches is never called, so its rules are not its pipeline's problem. A component whose config does
    not resolve is left to ``component_problems``, which names that.

    Args:
        components: The pipeline's ``components`` list.
        reached: The ids to check (``reached_ids``), or None to check none.

    Returns:
        The entries, the node's sentence after the provider.
    """
    problems: List[Dict[str, Any]] = []
    if not reached:
        return problems
    for component in components if isinstance(components, list) else []:
        if not isinstance(component, dict):
            continue
        component_id = component.get('id')
        # An id that is not a string is the engine's to name; it is in no reached set
        if not isinstance(component_id, str) or component_id not in reached:
            continue
        provider = component.get('provider')
        schema = node_schema(provider) if isinstance(provider, str) and provider else None
        config = component.get('config')
        if schema is None or not isinstance(config if config is not None else {}, dict):
            continue
        try:
            # The provider, as the structural check passes it: a config still carrying the engine-written root
            # ``type`` (the component's own provider) resolves instead of being skipped as unresolvable
            view = resolveConfig(schema, config or {}, provider=provider)
        except ConfigError:
            continue
        for sentence in reserved_problems(view):
            problems.append({'id': component_id, 'message': f'{provider}: {sentence}'})
    return problems


def with_configs(components: Any) -> Any:
    """
    The components, each with no ``config`` (or a null one) given an empty one, as a start's task file gives it.

    The engine's own checks refuse a component without one, which no start ever hands it. Any other value is left
    for the engine to judge.

    Args:
        components: The pipeline's ``components``; left as it is.

    Returns:
        A list of the components, or ``components`` as given when it is no list.
    """
    if not isinstance(components, list):
        return components
    return [
        {**component, 'config': {}} if isinstance(component, dict) and component.get('config') is None else component
        for component in components
    ]


def engine_problems(pipeline: Dict[str, Any]) -> List[Dict[str, Any]]:
    """
    The shape error the engine's validate names in a whole pipeline, read as a start reads it: what no start can load.

    The engine's validate (``rocketlib.validatePipeline``) runs two passes. The shape pass
    (``PipelineConfig::validate``, which every start runs too) refuses a duplicate component id, an input or a
    control naming no component, an unknown lane, a ``source`` naming no component and a malformed structure; it
    stops at its first error and the second pass never runs. The wiring pass (``validateWiring``, a lane a node does
    not produce or take, a control classType) runs only for validate and never stops a run, so its errors are
    validate's to report and refuse nothing here. The two are told apart by the entry's ``id``: the shape pass
    names its error with no ``id`` field, the wiring pass on the component at fault. A component with no config is
    given an empty one first, as a start's task file gives it one (``component_problems`` reads it the same way).
    The nodes the request being served resolved are passed as the engine's custom definitions, as validate passes
    them.

    Args:
        pipeline: The flat pipeline (its root holds ``components``).

    Returns:
        The shape error as one ``{message}`` entry, in the engine's words; empty when every start can load it.
    """
    from rocketlib import IJson, validatePipeline

    from . import node_store

    # Each component with no config gets the empty one a start's task file writes it, as validate gives it
    components = with_configs(pipeline.get('components'))
    started = {**pipeline, 'components': components} if components is not None else dict(pipeline)

    # The engine reads the file form of a pipeline ({'pipeline': <config>}), as validate hands it over
    data = IJson.toDict(validatePipeline({'pipeline': started}, node_store.custom()))

    # The shape pass's error only (the one entry with no id), kept to its message: a wiring error stops no start
    return [
        {'message': str(entry['message'])}
        for entry in (data.get('errors') if isinstance(data, dict) else None) or []
        if isinstance(entry, dict) and not entry.get('id') and entry.get('message')
    ]


#: The engine's limit on lane calls nested in one request: ``CONST_MAX_BIND_DEPTH`` in
#: engine-lib/engLib/store/filters/pipe/pipe.hpp. ``Binder::callMethods`` (engLib/store/core/binder.cpp) counts
#: each lane call on the pipe while it runs and fails the call past this level with "Pipeline binding depth
#: exceeded". The source's lane calls its direct consumers at level 1 (the source is the pipe's own filter,
#: engLib/store/core/endpoint/endpoint.pipes.cpp), so a component N lanes down from the source is called at level N.
MAX_BIND_DEPTH = 64

#: The definition ``path`` of every response node. One never stops the lane it is called on, so the engine makes one
#: call more from it, past the node itself, whether or not anything listens (``Binder::callMethods`` counts the call
#: before it looks for a listener). Whether another node passes its last call on is its own code's to say
_RESPONSE_NODE_PATH = 'nodes.response'

#: The most components and lane inputs the depth check measures. Far past any pipeline a canvas draws, they bound
#: the work the publish and validate checks do on the server's request loop; a pipeline past either is refused whole
MAX_CHECKED_COMPONENTS = 2000
MAX_CHECKED_INPUTS = 10000


def chain_depth_problems(pipeline: Dict[str, Any], sources: Iterable[str]) -> List[Dict[str, Any]]:
    """
    One ``{id, message}`` entry per component a source's data reaches deeper than the engine calls.

    A component's depth from a source is the longest run of ``input`` lanes from the source to it: the engine calls
    every consumer of every lane, so the longest path is the one taken. A component past :data:`MAX_BIND_DEPTH` is
    never called, and the object that reaches it fails; the first component past the limit on each path is named,
    with the source whose data reaches it there. A response node at the limit itself is refused too, for the one call
    more it always makes (:data:`_RESPONSE_NODE_PATH`). Every source is measured in one walk, as though one entry fed
    them all: a component's depth is its longest from any of them, so the cost is that of one walk whatever their number.
    A depth only grows and stops one past the limit, so a cycle of lanes is followed until it passes the limit too,
    which is what the engine does with one, and the walk ends there.

    Args:
        pipeline: The whole pipeline (``components``, each one's ``input``).
        sources: The entry components to measure from.

    Returns:
        The entries, in the pipeline's order, each component once; or a single ``{message}`` entry when the pipeline
        holds more than :data:`MAX_CHECKED_COMPONENTS` components or :data:`MAX_CHECKED_INPUTS` lane inputs.
    """
    # Step 1: each component's consumers, read from the inputs that name it, counting the inputs as they are read
    components = pipeline.get('components')
    consumers: Dict[str, List[str]] = {}
    order: List[str] = []
    inputs = 0
    for component in components if isinstance(components, list) else []:
        if not isinstance(component, dict) or not isinstance(component.get('id'), str):
            continue
        order.append(component['id'])
        entries = component.get('input')
        for entry in entries if isinstance(entries, list) else []:
            inputs += 1
            upstream = entry.get('from') if isinstance(entry, dict) else None
            if isinstance(upstream, str):
                consumers.setdefault(upstream, []).append(component['id'])

    # Step 2: a pipeline past the sizes measured is refused whole, so the walk below is bounded by them
    if len(order) > MAX_CHECKED_COMPONENTS or inputs > MAX_CHECKED_INPUTS:
        return [
            {
                'message': (
                    f'Pipeline has {len(order)} components and {inputs} lane inputs; the checks measure at most '
                    f'{MAX_CHECKED_COMPONENTS} components and {MAX_CHECKED_INPUTS} lane inputs: split it into '
                    'smaller pipelines'
                )
            }
        ]

    # Step 3: every source starts at depth 0, the origin of its own paths
    depth: Dict[str, int] = {}
    origin: Dict[str, str] = {}
    frontier: Dict[str, int] = {}
    for source in sources:
        if source not in depth:
            depth[source], origin[source], frontier[source] = 0, source, 0

    # Step 4: round by round, each component in the frontier passes its depth to its consumers. A node raised
    # again after it joined the frontier is skipped here and walked at its new depth in the next round, so each
    # round walks a node once and no depth passes one past the limit
    while frontier:
        reached: Dict[str, int] = {}
        for node, level in frontier.items():
            if depth[node] != level:
                continue
            for consumer in consumers.get(node, ()):
                if depth.get(consumer, -1) < level + 1:
                    depth[consumer], origin[consumer] = level + 1, origin[node]
                    # One past the limit is never called, so nothing past it is walked
                    if level + 1 <= MAX_BIND_DEPTH:
                        reached[consumer] = level + 1
        frontier = reached

    # Step 5: the first component past the limit on each path sits one past it exactly, and a response node at the
    # limit is past it by its own call; one entry per component, in the pipeline's order, naming the source whose
    # data reaches it there
    providers = {
        component['id']: component.get('provider')
        for component in (components if isinstance(components, list) else [])
        if isinstance(component, dict) and depth.get(_text(component.get('id'))) == MAX_BIND_DEPTH
    }
    last_call = {
        component_id
        for component_id, provider in providers.items()
        if (_definition(provider) or {}).get('path') == _RESPONSE_NODE_PATH
    }
    return [
        {
            'id': component_id,
            'message': (
                f'{component_id}: the data of source {origin[component_id]} reaches it through '
                f'{MAX_BIND_DEPTH} nested lane calls, and a response node makes one more; '
                f'{MAX_BIND_DEPTH} is the most the engine makes in one request, so every object that reaches it '
                'that way fails; shorten the chain'
                if component_id in last_call
                else f'{component_id}: the data of source {origin[component_id]} reaches it through more than '
                f'{MAX_BIND_DEPTH} nested lane calls, the most the engine makes in one request, so every object '
                'that reaches it fails; shorten the chain'
            ),
        }
        for component_id in order
        if depth.get(component_id) == MAX_BIND_DEPTH + 1 or component_id in last_call
    ]


#: The refusal of a pipeline no start can enter: no source the address, the default or the engine could pick
NO_SOURCE_REFUSED = (
    'Pipeline has no source component: no component is a source node or marked "mode": "Source" in its config, '
    'and no top-level "source" names one, so nothing can start it. Add a source node, or set "source": '
    '"<component id>" at the top level'
)


def _text(value: Any) -> str:
    """``value`` when it is a text, else ``''`` (an id that is none names no component)."""
    return value if isinstance(value, str) else ''


def _definition(provider: Any) -> Optional[Mapping[str, Any]]:
    """
    A provider's node definition, or None when neither the engine nor the rail knows the node.

    The engine's own definition first, else the one of a node the request being served resolved from the rail, as
    ``node_config.node_schema`` reads a schema.

    Args:
        provider: The component's provider.

    Returns:
        The definition, or None.
    """
    from . import node_store

    definition = _engine_definition(provider)
    if definition is None and isinstance(provider, str) and provider:
        definition = node_store.served(provider)
    return definition if isinstance(definition, Mapping) else None


def _engine_definition(provider: Any) -> Optional[Dict[str, Any]]:
    """The definition of one of the engine's own nodes (``getServiceDefinition``), or None for any other provider."""
    from rocketlib import IJson, getServiceDefinition

    if not isinstance(provider, str) or not provider:
        return None
    definition = getServiceDefinition(provider)
    definition = IJson.toDict(definition) if definition is not None else None
    return definition if isinstance(definition, dict) else None


#: Why a component whose node is an internal engine node with no lanes is refused
_CANNOT_RUN = (
    'Component {id} names provider {provider}, which cannot run in a pipeline: it is an internal engine node that '
    'takes and produces no lanes'
)


def _runs_in_a_pipeline(provider: Any) -> bool:
    """
    Whether a provider's node can take part in a pipeline, as far as its definition tells.

    Refused: one of the engine's own nodes that is ``internal`` (kept for the engine's own tasks and left out of the
    catalog) and has no ``lanes``. Of the engine's nodes only the zip target and the word indexer are both, and every
    start of either fails in the engine. Nothing else is judged here, because the engine's wiring takes any other
    lane-less node: a control entry matches the called node's ``classType`` alone and an input into a node with no
    lanes is taken on any lane. The engine never reads the ``invoke`` capability, so neither does this rule, and a
    node the rail serves (an uploaded one) is left to the engine. A provider with no definition is left to the
    structural check.

    Args:
        provider: The component's provider.

    Returns:
        False only for an internal engine node with no lanes.
    """
    definition = _engine_definition(provider)
    if definition is None or definition.get('lanes'):
        return True
    capabilities = definition.get('capabilities')
    if isinstance(capabilities, str):
        capabilities = [capabilities]
    return not (isinstance(capabilities, list) and any(_is_internal(capability) for capability in capabilities))


def _is_internal(capability: Any) -> bool:
    """
    Whether a capability names ``internal`` as the engine reads it.

    The engine reads capabilities as case-blind text that folds only A to Z (``NoCase``), so ``Internal`` and
    ``INTERNAL`` count and a letter outside ASCII never does.

    Args:
        capability: One entry of a definition's ``capabilities``.

    Returns:
        True when it is text equal to ``internal`` with A to Z folded.
    """
    return isinstance(capability, str) and capability.isascii() and capability.lower() == 'internal'


def _class_type_words(definition: Optional[Mapping[str, Any]]) -> List[Any]:
    """The ``classType`` words of a definition (one word may stand alone); none for a malformed or unknown one."""
    class_types = (definition or {}).get('classType')
    if isinstance(class_types, str):
        class_types = [class_types]
    return class_types if isinstance(class_types, list) else []


def _is_source_node(provider: Any) -> bool:
    """
    Whether a provider's node is a source by its definition's ``classType``.

    What an address may name as an entry nobody marked, so a node of the class only. What a run can start from when
    the pipeline names it is wider (:func:`_loads_as_source`).

    Args:
        provider: The component's provider.

    Returns:
        True when its definition carries the ``source`` classType.
    """
    return CONST_SOURCE_CLASS_TYPE in _class_type_words(_definition(provider))


def _loads_as_source(definition: Mapping[str, Any]) -> bool:
    """
    Whether the engine can load a node as the source a run starts from, by what its definition declares.

    A node of the class ``source``; one that registers as an endpoint, which is what the engine makes a source of;
    or one that is no filter and declares a ``sourceKind`` or a ``_source`` lane (Azure and SharePoint carry no
    classType at all). A filter is none, whatever else it declares, the Pipeline Tool among them: most have no
    endpoint to load, and a run from one of the few that do ends at once, having read nothing.

    Whether a run can START from the node is asked here. What KIND of source one is, and so what may take a schedule,
    is another question (``interfaces.source_kind``).

    Args:
        definition: The node's definition.

    Returns:
        True when a run can start from the node.
    """
    register = definition.get('register')
    if CONST_SOURCE_CLASS_TYPE in _class_type_words(definition) or register == 'endpoint':
        return True
    if register == 'filter':
        return False
    lanes = definition.get('lanes')
    return definition.get('sourceKind') in SOURCE_KINDS or (isinstance(lanes, Mapping) and '_source' in lanes)


def not_a_source_sentence(source: Any, components: Any, shown: str = '') -> Optional[str]:
    """
    Why a component is no source to start from, or None when it may be one: its node is known and is not a source.

    Args:
        source: The id of the component a run starts from.
        components: The pipeline's ``components``.
        shown: What the sentence calls the component; its id when empty.

    Returns:
        The sentence validate, publish and a failed start all give; None for a source, for a component the
        pipeline does not hold and for a node this server does not know, which other checks name.
    """
    for component in components if isinstance(components, list) else []:
        if not isinstance(component, dict) or not source or component.get('id') != source:
            continue
        definition = _definition(component.get('provider'))
        if definition is None or _loads_as_source(definition):
            return None
        name = shown or f'"{source}"'
        return (
            f'{name} is not a source: its node {component["provider"]} cannot start a pipeline. '
            'Name a source component as the source'
        )
    return None


#: The engine's own refusal of a ``source`` that is not a text
SOURCE_NOT_TEXT = "'pipeline.source' must be a non-empty string"


def named_source(pipeline: Dict[str, Any], requested: Any = None) -> Tuple[Optional[str], Optional[str]]:
    """
    The source a pipeline names for a run, and why what it names instead cannot be one.

    The request's source first, as a start reads it: one it names is the only one judged. Nothing, an empty text,
    false, an empty list and an empty object name none, so the run's source is then the one the pipeline marks. A
    0 in the pipeline is a number, which no component is called.

    Args:
        pipeline: The whole pipeline.
        requested: The source the request names, or None.

    Returns:
        ``(source, problem)``: the named id, or None; and :data:`SOURCE_NOT_TEXT`, or None.
    """
    named = requested or pipeline.get('source')
    if isinstance(named, str):
        return named or None, None
    return None, None if named is None or named is False or named in ([], {}) else SOURCE_NOT_TEXT


def declared_problems(pipeline: Dict[str, Any], source: Any, source_problem: Optional[str]) -> List[Dict[str, Any]]:
    """
    What publish refuses in what a pipeline says of itself, as validate lists it: its source and its ``roots``.

    Args:
        pipeline: The whole pipeline.
        source: The resolved source of the run validated, or None.
        source_problem: Why the source named cannot be one (:func:`named_source`), or None.

    Returns:
        ``{message}`` entries, with the component's ``id`` for a source whose node is none.
    """
    from ai.account.file_store import roots_problem

    problems = [{'message': text} for text in (source_problem, roots_problem(pipeline.get('roots'))) if text]
    refused = not_a_source_sentence(source, pipeline.get('components'))
    if refused:
        problems.append({'id': source, 'message': refused})
    return problems


def _default_source(pipeline: Dict[str, Any]) -> Optional[str]:
    """The component a start by the pipeline's plain name enters at: its ``source``, else the one it marks."""
    source, _ = named_source(pipeline)
    if source:
        return source
    try:
        return resolve_implied_source(pipeline)
    except ValueError:
        # Several marked sources: an address names one, and its own start says what is wrong with it
        return None


def no_source_problem(pipeline: Dict[str, Any]) -> Optional[str]:
    """
    Why no start can enter a pipeline, or None when one can.

    A start enters at the component its address names, else the top-level ``source``, else the one component marked
    ``mode: Source`` (``task_server._artifact_source``), and the engine makes whichever it is the source. One that
    holds none of these is entered only by naming a component, which runs only when that component's node is a
    source. So a pipeline with no named or marked source (``entry_sources``) and no source node cannot start.

    Args:
        pipeline: The whole pipeline.

    Returns:
        :data:`NO_SOURCE_REFUSED`, or None.
    """
    # No entry at all: no named or marked source and no source node an address can name
    return None if start_sources(pipeline) else NO_SOURCE_REFUSED


def start_sources(pipeline: Dict[str, Any]) -> List[str]:
    """
    The components a start can enter a pipeline by, the ones the publish checks measure from.

    Its named and marked sources (``entry_sources``), then every other component whose node is a source: an address
    naming one starts there whatever the default is (``task_server._artifact_source`` reads the address first).
    Which of them a start picks by default is the start's; these are every one it can be entered by.

    Args:
        pipeline: The whole pipeline.

    Returns:
        The source ids, the named and marked ones first, once each; empty when nothing can start it.
    """
    # A named or marked source is an entry, whatever its node, and the only kind an address need not name
    sources = entry_sources(pipeline)
    # And each source node an address can name, the default or not
    components = pipeline.get('components')
    nodes = (
        component['id']
        for component in (components if isinstance(components, list) else [])
        if isinstance(component, dict)
        and isinstance(component.get('id'), str)
        and _is_source_node(component.get('provider'))
    )
    return list(dict.fromkeys([*sources, *nodes]))


def source_type_problem(pipeline: Dict[str, Any]) -> Optional[str]:
    """
    Why a start from one of a pipeline's sources would be refused for the source's type, or None.

    A start checks the type of the source it starts from only (``node_name_problem``), and a published pipe or an
    app's pipe may later be started from any of them (``start_sources``), so publish and app deploy check each.

    Args:
        pipeline: The whole pipeline.

    The components are read once, whatever the number of sources: a pipe of many sources costs no more than one.

    Returns:
        The refusal of the first such component in the pipeline's order, or None.
    """
    sources = frozenset(start_sources(pipeline))
    return node_name_problem(pipeline, sources=sources) if sources else None


def publish_problem(pipeline: Dict[str, Any]) -> Optional[str]:
    """
    Why publish refuses a pipe's content, or None: every check a pipe's registry version must pass, in order.

    The one check every deployment backend runs on a pipe before it writes a version, so the file and database
    registries refuse alike. What a pipe's name and project decide (``validate_pipe_name``, the file id, the
    component id grammar) is the caller's, which holds them. In order: the format marker; the engine's ``$ENV[...]``
    macro, which every start refuses; a NaN or an infinity, which no JSON reader takes; a ``source`` that is no text
    and ``roots`` no run could declare; what a start refuses in a component (no provider, one no node serves, a config
    its node's schema refuses, a connection name on a node that takes none, a node that takes a connection and names
    none); the shape the engine's validate refuses (a duplicate id, an input, a control or a source naming no
    component); a pipe nothing can enter; one of its sources whose type is not its node's full name; a default source
    whose node is no source; a component one of its sources reaches deeper than the engine calls; a node's own rule (a
    reserved value) on a node one of them reaches; and the parameters map, which is frozen into the artifact. A wiring
    fault only validate names (a lane a node does not take) is not refused: it
    never stops a start.

    Args:
        pipeline: The pipe's flat pipeline.

    Returns:
        The refusal, each problem of the first failing check joined by ``'; '``, or None when the pipe may be
        published.
    """
    # A note is no node: every check of the pipe's NODES below reads it without its notes. The artifact keeps
    # them, so what must hold for the whole stored document (its numbers) is checked on the document as written
    written = pipeline
    pipeline = without_notes(pipeline)
    # A pipe without its format marker is no artifact: nothing reads its format
    problem = format_marker_problem(pipeline)
    if problem is not None:
        return problem
    # Every start refuses the engine's $ENV[...] macro, so publish refuses it too, in validate's words
    macros = engine_env_macro_errors(pipeline)
    if macros:
        return '; '.join(entry['message'] for entry in macros)
    # A NaN or an infinity is no JSON: the artifact would be text no reader takes, the engine's included
    numbers = non_finite_number_errors(written)
    if numbers:
        return '; '.join(entry['message'] for entry in numbers)

    # A source that is a number, true or a non-empty list or object is stored as it is and names no component,
    # though a call by the address of a source component runs the pipe; declared roots no owner could declare fail
    # every start
    from ai.account.file_store import roots_problem

    problem = named_source(pipeline)[1] or roots_problem(pipeline.get('roots'))
    if problem:
        return problem

    # What its first start would refuse in a component, in validate's words (a connection name on a node that takes
    # none in the start's; a node that takes one and names none), then the shape the engine's validate refuses: every
    # start runs that pass, and refuses what it refuses
    from .connection_uses import unnamed_problems

    refused = component_problems(pipeline.get('components'), structural=True)
    refused += stray_connection_problems(pipeline.get('components'))
    refused += unnamed_problems(pipeline)
    if not refused:
        refused = engine_problems(pipeline)
    # A pipe nothing can enter is no publication
    if not refused:
        problem = no_source_problem(pipeline)
        refused = [{'message': problem}] if problem else []
    # A published pipe is entered by any of its sources: a source whose type is not its node's full name (the
    # marker check above read only the default's), a component one of them reaches deeper than the engine calls,
    # then a node's own rules on every node one of them reaches (the depth check bounds the size first)
    # A default source whose node is none is refused too, though an address naming another source starts the pipe:
    # a call by the plain name cannot
    if not refused:
        sources = start_sources(pipeline)
        named = source_type_problem(pipeline) or not_a_source_sentence(
            _default_source(pipeline), pipeline.get('components')
        )
        refused = [{'message': named}] if named else []
        refused = refused or chain_depth_problems(pipeline, sources)
        refused = refused or node_rule_problems(pipeline.get('components'), reached_ids(pipeline, sources))
    if refused:
        return '; '.join(entry['message'] for entry in refused)

    # The parameters map is frozen into the artifact: it must be valid against the nodes it names
    parameter_errors = validate_parameters(pipeline)
    if parameter_errors:
        return 'parameters: ' + '; '.join(entry['message'] for entry in parameter_errors)
    return None
