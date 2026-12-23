# Copyright 2026 Aparavi Software AG. MIT License.
"""``scaffold_node``: the files of a local node that loads on the first try.

The literals here follow the tree rather than the docs, because the documented
contract is wrong in three places:

- A service definition must declare ``propertyDefinitions`` and ``properties``
  (the property model): the engine refuses the old ``fields``/``shape`` format
  at load, and ``IGlobalBase.config`` resolves the node's config against the
  schema built from them.
- ``depends()`` is documented as running in ``__init__.py``. The real nodes call
  it from ``IGlobal.beginGlobal``, and third-party imports must follow it.
- The "Adding a New Node" example shows a plain class with a ``process()``
  method, which nothing in the engine calls.

Two the docs omit: a ``services.json`` without ``protocol`` is not registered as
a service at all, and ``register`` must be ``filter`` or ``endpoint`` or the node
loads but can never be instantiated.

The package contract: the engine imports ``<path>.IGlobal`` and
``<path>.IInstance`` as submodules, so ``__init__.py`` is empty.
"""

import json
import keyword
import re
from typing import Any, Dict, Optional

from ai.account.node_deploy import PLATFORM_NAMESPACE

from .errors import ToolError

# Handler and argument per input lane, so the skeleton compiles for the lane it
# was asked for instead of always assuming text.
_LANE_HANDLERS = {
    'text': ('writeText', 'text: str'),
    'documents': ('writeDocuments', 'documents: list'),
    'questions': ('writeQuestions', 'question'),
    'answers': ('writeAnswers', 'answer'),
    'table': ('writeTable', 'table: str'),
    'json': ('writeJson', 'data'),
    'tags': ('writeTag', 'tag'),
}

_NAME_RE = re.compile(r'^[a-z][a-z0-9_]*$')

# Every templated value is a JSON literal (json.dumps), so a quote, a brace or a backslash in it stays inside its
# string and can never change the document's structure.
_SERVICES_JSON = """{{
\t"title": {title},
\t"protocol": {protocol},
\t"classType": [{class_type}],
\t"capabilities": [],
\t"register": "filter",
\t"node": "python",
\t"path": {path},
\t"description": ["TODO: describe what this node does."],
\t"documentation": "https://docs.rocketride.ai",
\t"lanes": {{
\t\t{lane_in}: [{lane_out}]
\t}},
\t"propertyDefinitions": {{}},
\t"properties": []
}}
"""

_INIT_PY = '# Empty by contract: the engine loads nodes.{name}.IGlobal and .IInstance as submodules.\n'

_REQUIREMENTS = '# One pinned dependency per line, installed by depends() in IGlobal.beginGlobal.\n'

_IGLOBAL_PY = '''import os

from rocketlib import IGlobalBase


class IGlobal(IGlobalBase):
    """Per-pipeline state for the {name} node."""

    def beginGlobal(self):
        """Install dependencies once per pipeline run; self.config is the resolved config."""
        from depends import depends  # type: ignore

        # depends() runs here rather than in __init__.py, and any third-party
        # import has to come after it or the first load fails.
        requirements = os.path.dirname(os.path.realpath(__file__)) + '/requirements.txt'
        depends(requirements)

        # Read settings from self.config: the defaults in services.json with the
        # pipeline's values applied, by property name (self.config.limit once
        # "limit" is declared in propertyDefinitions and listed in properties).

    def endGlobal(self):
        """Release whatever beginGlobal acquired."""
'''

_IINSTANCE_PY = '''from rocketlib import IInstanceBase

from .IGlobal import IGlobal


class IInstance(IInstanceBase):
    """Per-object handler for the {name} node."""

    IGlobal: IGlobal

    def {handler}(self, {arg}):
        """TODO: process the incoming {lane_in} and forward the result.

        The engine runs its own forward after this returns unless
        preventDefault() raises, so forwarding explicitly and returning normally
        delivers twice. Keep preventDefault() last if this forwards, and drop it
        entirely if this only mutates in place.
        """
        self.instance.{handler}({arg_name})
        self.preventDefault()
'''


def _class_types(services: Dict[str, Any]) -> set:
    """Every classType in use across the catalog, so the allowed set cannot drift."""
    found = set()
    for service in (services or {}).values():
        types = service.get('classType') if isinstance(service, dict) else None
        if isinstance(types, list):
            found.update(v for v in types if isinstance(v, str))
    return found


def _lane_names(services: Dict[str, Any]) -> set:
    """Every lane name in use, on either side of a catalog lane map."""
    found = set()
    for service in (services or {}).values():
        lanes = service.get('lanes') if isinstance(service, dict) else None
        if not isinstance(lanes, dict):
            continue
        found.update(k for k in lanes if isinstance(k, str))
        for outs in lanes.values():
            if isinstance(outs, list):
                found.update(v for v in outs if isinstance(v, str))
    return found


def _bad(message: str, hint: str) -> ToolError:
    return ToolError('BadRequest', message, hint)


async def scaffold_node(
    client: Any,
    name: str,
    lane_in: str = 'text',
    lane_out: Optional[str] = None,
    class_type: Optional[str] = None,
) -> Dict[str, Any]:
    """Render the files of a local node skeleton that loads on the first try; nothing is written.

    The node runs only on an engine started with --nodes=<the nodes folder it is in>, or that it is
    published to (RocketRide Cloud loads none), so never scaffold one for an app headed for the store:
    store apps use catalog nodes only.

    Args:
        name: Lowercase identifier, e.g. my_node.
        lane_in: Input lane the node handles (default text).
        lane_out: Output lane it emits (default: lane_in).
        class_type: Component class (default: lane_in).

    Returns:
        ``name``, ``provider``, ``files`` (path to content) and ``next_steps``.
    """
    if not _NAME_RE.match(name) or keyword.iskeyword(name):
        raise _bad(
            f'name must be a lowercase Python identifier, got {name!r}',
            'the engine imports nodes.<name>, so it has to be importable',
        )
    lane_out = lane_in if lane_out is None else lane_out
    class_type = lane_in if class_type is None else class_type
    if lane_in not in _LANE_HANDLERS:
        raise _bad(f'no handler template for lane {lane_in!r}', f'supported lanes: {", ".join(sorted(_LANE_HANDLERS))}')

    # Validate against the live catalog so the allowed sets follow the engine rather than a list
    # here that drifts as nodes are added. An empty catalog checks nothing, so it refuses.
    catalog = ((await client.get_services()) or {}).get('services') or {}
    known_types = _class_types(catalog)
    known_lanes = _lane_names(catalog)
    if not known_types or not known_lanes:
        raise _bad(
            'the engine reported no components, so class_type and the lanes cannot be checked',
            'try again once the engine has loaded its nodes (list_components shows them)',
        )
    if class_type not in known_types:
        raise _bad(
            f'unknown class_type {class_type!r}',
            f'call list_components, or use one in service today: {", ".join(sorted(known_types))}',
        )
    for label, lane in (('lane_in', lane_in), ('lane_out', lane_out)):
        if lane not in known_lanes:
            raise _bad(f'unknown {label} {lane!r}', f'lanes in service today: {", ".join(sorted(known_lanes))}')

    handler, arg = _LANE_HANDLERS[lane_in]
    title = name.replace('_', ' ').title()
    # A node the engine is started with (--nodes) stands beside the ones the platform ships, under their namespace
    provider = f'{PLATFORM_NAMESPACE}.{name}'

    files = {
        f'nodes/{name}/__init__.py': _INIT_PY.format(name=name),
        f'nodes/{name}/services.json': _SERVICES_JSON.format(
            title=json.dumps(title),
            protocol=json.dumps(f'{provider}://'),
            class_type=json.dumps(class_type),
            path=json.dumps(f'nodes.{name}'),
            lane_in=json.dumps(lane_in),
            lane_out=json.dumps(lane_out),
        ),
        f'nodes/{name}/IGlobal.py': _IGLOBAL_PY.format(name=name),
        f'nodes/{name}/IInstance.py': _IINSTANCE_PY.format(
            name=name, handler=handler, arg=arg, arg_name=arg.split(':')[0], lane_in=lane_in
        ),
        f'nodes/{name}/requirements.txt': _REQUIREMENTS,
    }

    return {
        'name': name,
        'provider': provider,
        'files': files,
        'next_steps': [
            "Write these paths relative to a folder of your own, not the engine's: the engine does not look for "
            'new nodes in its own nodes/ folder.',
            'Start the engine with --nodes=<that folder>/nodes, or restart it if it already runs with that option: '
            'node manifests are read once at startup.',
            'Or publish it to the engine, the only way when its tasks run in containers or pods: '
            'see "Add your own nodes" in the self-hosting guide.',
            'The node runs only on that engine: RocketRide Cloud loads none, '
            'and store review rejects pipelines that use one, so an app for the store stays on catalog nodes.',
            f'Reference the node in a .pipe as "provider": "{provider}", since the provider is the protocol.',
        ],
    }
