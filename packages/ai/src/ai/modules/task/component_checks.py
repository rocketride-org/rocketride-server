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
store is checked like any other.
"""

from typing import Any, Dict, Iterable, List, Optional, Set

from rocketlib import ConfigError, reserved_problems, resolveConfig

from ai.common.node_config import node_schema

from .address import validate_segment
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
        asked, and a config its node's schema refuses (the resolver's words, after the provider).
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


#: The warning validate adds when it can check node rules on no node: they are checked from a source
NO_SOURCE_NODE_RULES = 'Node rules (a reserved value, say) are checked from a source: pass one to check them.'


def reached_ids(pipeline: Dict[str, Any], sources: Iterable[str]) -> Optional[Set[str]]:
    """
    The ids of the components a start from any of ``sources`` would build: the engine's own walk, never a second one.

    The walk (``engine_key.pipeline_stack``, the engine's ``computePipelineStack``) is the source, every component its
    data reaches over input lanes, then every component a member invokes over a control connection, with that one's
    own consumers, until nothing more joins. A pipeline the walk cannot resolve (an unknown provider, a connection to
    no component) gives no set for that source: it is not an error here, since the ordinary checks name what is wrong.

    Args:
        pipeline: The whole pipeline (``components``).
        sources: The entry components to walk from.

    Returns:
        The reached ids, or None when this process has no engine to walk with (the node rules are then not applied).
    """
    from .engine_key import pipeline_stack

    reached: Set[str] = set()
    for source in sources:
        try:
            stack = pipeline_stack(pipeline, source)
        except Exception:
            continue
        if stack is None:
            return None
        reached.update(str(entry.get('id')) for entry in stack.get('components') or [] if entry.get('id'))
    return reached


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
