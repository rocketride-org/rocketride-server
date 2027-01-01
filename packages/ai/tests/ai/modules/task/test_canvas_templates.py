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

"""The canvas templates make pipelines the server takes, whichever service fills their slots.

The empty canvas offers templates (``templates.json`` in the shared canvas):
fixed components and slots the person fills with a service of a class. Each
template is filled with every service its dialog offers for each slot (of the
slot's class, not deprecated, taking and giving the lanes the template wires
to the slot; one slot at a time, the others at their first service), with the
config the canvas writes (each node's constant markers, and the default name
of its connection for a node that takes one) and the settings the dialog
asks for, and must pass the check a pipe passes before it is published
(``publish_problem``: its components' configs, its shape, its source), wire
only lanes its nodes give and take, and be able to answer: no node left
without a setting the server refuses a call over.
"""

import json
from pathlib import Path
from typing import Any, Dict, List, Tuple

from rocketlib import IJson, getServiceDefinitions

from ai.common.node_config import node_schema
from ai.connections.catalogue import catalogue_types
from ai.credentials.credential_types import credential_types
from ai.credentials.keyring import default_connection_name
from ai.modules.task.component_checks import publish_problem
from ai.modules.task.pipeline import PIPELINE_FORMAT_SCHEMA
from ai.modules.task.task_credentials import node_credential, node_scopes, unchosen

#: The repository root: packages/ai/tests/ai/modules/task/ is six levels below it.
REPO_ROOT = Path(__file__).resolve().parents[6]

#: The canvas templates, as the empty canvas lists them.
TEMPLATES = (
    REPO_ROOT
    / 'apps'
    / 'shared'
    / 'src'
    / 'tools'
    / 'pipelines'
    / 'panels'
    / 'design'
    / 'canvas'
    / 'templates'
    / 'templates.json'
)

#: The capability bit of a deprecated service, which the template dialog does not offer.
DEPRECATED = 1 << 15


def _templates() -> Dict[str, Dict[str, Any]]:
    """The templates, keyed by slug, in the file's order."""
    return json.loads(TEMPLATES.read_text(encoding='utf-8'))


def _services() -> Dict[str, Dict[str, Any]]:
    """The services the engine resolves, keyed by provider."""
    return IJson.toDict(getServiceDefinitions())['services']


def _config(provider: str) -> Dict[str, Any]:
    """
    The config the canvas writes for a new node of ``provider``.

    Args:
        provider: The node's provider.

    Returns:
        Its constant markers, with its connection's default name first when it takes a connection.
    """
    markers = {}
    for prop in (node_schema(provider) or {}).get('properties') or []:
        if (
            isinstance(prop, dict)
            and prop.get('type') == 'constant'
            and '.' not in str(prop.get('path', ''))
            and 'default' in prop
        ):
            markers[prop['path']] = prop['default']
    decl = node_credential(provider, markers)
    if decl is None:
        return markers
    fields = (catalogue_types().get(decl.type) or {}).get('properties')
    name = default_connection_name(credential_types().get(decl.type).label, fields, decl.credential_modes)
    return {'connection': name, **markers}


def _fits(template: Dict[str, Any], slot: str, service: Dict[str, Any]) -> bool:
    """
    Whether a service fits a slot by its lanes, as the template dialog decides (``slotFit.ts``).

    Args:
        template: The template.
        slot: The slot's key.
        service: The candidate service.

    Returns:
        True when it takes every lane wired into the slot and gives every lane wired out of it.
    """
    lanes = service.get('lanes') or {}
    gives = {
        entry if isinstance(entry, str) else entry.get('type') for outputs in lanes.values() for entry in outputs or []
    }
    ids = {component['id'] for component in template['components'] if component.get('ref') == slot}
    for component in template['components']:
        for wire in component['input']:
            if component['id'] in ids and wire['lane'] not in lanes:
                return False
            if wire['from'] in ids and wire['lane'] not in gives:
                return False
    return True


def _fillings(template: Dict[str, Any], services: Dict[str, Dict[str, Any]]) -> List[Dict[str, str]]:
    """
    The slot fillings a template is checked with: what its dialog offers.

    Args:
        template: The template.
        services: The engine's services.

    Returns:
        Each slot at its first offered service (of its class, not deprecated, fitting its lanes), then each other
        offered service of each slot in turn.
    """
    offered = {
        slot: [
            name
            for name, service in services.items()
            if need['classType'] in (service.get('classType') or [])
            and not (service.get('capabilities') or 0) & DEPRECATED
            and _fits(template, slot, service)
        ]
        for slot, need in template['requires'].items()
    }
    for slot, names in offered.items():
        assert names, f'no service fills the slot {slot}'
    first = {slot: names[0] for slot, names in offered.items()}
    return [first] + [{**first, slot: name} for slot, names in offered.items() for name in names[1:]]


def _leaves(properties: List[Any]) -> List[Dict[str, Any]]:
    """Every leaf of a resolved property list, a group's members included."""
    leaves = []
    for prop in properties or []:
        if not isinstance(prop, dict):
            continue
        if prop.get('type') == 'object' and isinstance(prop.get('properties'), list):
            leaves.extend(_leaves(prop['properties']))
        else:
            leaves.append(prop)
    return leaves


def _asked(provider: str, config: Dict[str, Any]) -> Dict[str, Any]:
    """
    The settings the template dialog asks for (``unsetSettings.ts``), each given a value as a person types one.

    A typed leaf (text or a number, not a choice or a secret) is asked for when nothing is stored for it, it has no
    default, and it is required or a setting the node's connection narrows (no connection allowing exactly one value
    is held when a template is made).

    Args:
        provider: The slot's service.
        config: The config the canvas writes for it.

    Returns:
        The values, by path.
    """
    decl = node_credential(provider, config)
    narrowed = {scope.field for scope in decl.scopes} if decl is not None else set()
    asked = {}
    for leaf in _leaves((node_schema(provider) or {}).get('properties') or []):
        path, kind = leaf.get('path'), leaf.get('type')
        if not path or kind not in ('string', 'number', 'integer') or 'enum' in leaf or leaf.get('secret'):
            continue
        if path in config:
            continue
        if leaf.get('default') not in (None, ''):
            continue
        if leaf.get('required') or (leaf.get('name') or path.rsplit('.', 1)[-1]) in narrowed:
            asked[path] = 1 if kind in ('number', 'integer') else 'typed-by-the-person'
    return asked


def _pipeline(template: Dict[str, Any], filling: Dict[str, str]) -> Dict[str, Any]:
    """The pipeline the canvas makes of a template with its slots filled, and the dialog's asked settings given."""
    components = []
    for component in template['components']:
        provider = component.get('provider') or filling[component['ref']]
        config = _config(provider)
        if component.get('ref'):
            config.update(_asked(provider, config))
        made = {'id': component['id'], 'provider': provider, 'config': config}
        if component['input']:
            made['input'] = component['input']
        if component['control']:
            made['control'] = component['control']
        components.append(made)
    return {'components': components, 'project_id': 'template_check', 'schema': PIPELINE_FORMAT_SCHEMA}


def _lane_problems(pipeline: Dict[str, Any], services: Dict[str, Dict[str, Any]]) -> List[str]:
    """
    Each data lane wired that its upstream node does not give or its node does not take.

    Args:
        pipeline: The pipeline.
        services: The engine's services, whose ``lanes`` map each input lane to the lanes it gives.

    Returns:
        One line per fault.
    """
    by_id = {component['id']: component for component in pipeline['components']}
    problems = []
    for component in pipeline['components']:
        takes = set((services[component['provider']].get('lanes') or {}).keys())
        for wire in component.get('input') or []:
            upstream = services[by_id[wire['from']]['provider']].get('lanes') or {}
            gives = {lane for outputs in upstream.values() for lane in outputs}
            if wire['lane'] not in gives or wire['lane'] not in takes:
                problems.append(
                    f'{component["id"]} takes {wire["lane"]} from {wire["from"]}: given {sorted(gives)}, taken {sorted(takes)}'
                )
    return problems


def _unanswerable(pipeline: Dict[str, Any]) -> List[str]:
    """
    Each setting a node is left without that it needs to answer, as the server judges it.

    A scoped setting with no stored value and no declared default is refused at use unless the node's connection
    allows exactly one value (the validation's warning, ``unchosen``). It is judged here against a connection that
    allows every value, the connection a person adds by default.

    Args:
        pipeline: The pipeline.

    Returns:
        One line per setting left empty.
    """
    empty = []
    for component in pipeline['components']:
        decl = node_credential(component['provider'], component['config'])
        if decl is None:
            continue
        scopes = node_scopes(decl, component['config'], component['id'], node_schema(component['provider']))
        every = {scope.field: '*' for scope in decl.scopes}
        empty.extend(f'{component["id"]} has no {setting}' for setting in unchosen(every, scopes))
    return empty


def test_every_template_filled_with_any_offered_service_is_a_pipeline_the_server_takes():
    services = _services()
    refused: List[Tuple[str, Dict[str, str], str]] = []
    for slug, template in _templates().items():
        for filling in _fillings(template, services):
            pipeline = _pipeline(template, filling)
            problem = publish_problem(pipeline)
            if problem:
                refused.append((slug, filling, problem))
            refused.extend((slug, filling, lane) for lane in _lane_problems(pipeline, services))
            refused.extend((slug, filling, empty) for empty in _unanswerable(pipeline))
    assert refused == []


def test_the_first_template_is_chat_with_a_model_a_chat_source_a_model_and_its_answers():
    slug, template = next(iter(_templates().items()))
    assert slug == 'chat-with-model'
    services = _services()
    pipeline = _pipeline(template, {'llm': 'rocketride.llm_anthropic'})
    assert [(c['id'], c['provider']) for c in pipeline['components']] == [
        ('chat_1', 'rocketride.chat'),
        ('llm_1', 'rocketride.llm_anthropic'),
        ('response_answers_1', 'rocketride.response_answers'),
    ]
    assert services['rocketride.chat'].get('sourceKind') == 'request'
    assert pipeline['components'][1]['config'] == {'connection': 'Anthropic'}
    assert publish_problem(pipeline) is None
