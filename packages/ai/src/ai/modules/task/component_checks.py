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

from typing import Any, Dict, List

from rocketlib import ConfigError, resolveConfig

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
