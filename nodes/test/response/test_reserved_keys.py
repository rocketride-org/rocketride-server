# =============================================================================
# MIT License
# Copyright (c) 2026 Aparavi Software AG
# =============================================================================

"""Node-behavior test: a lane cannot be mapped to a key the result object already uses (#2438).

With ``laneName: result_types`` the node wrote its ``result_types`` dict under the
lane's key and then called ``.append`` on it, which raised ``AttributeError``;
``name``, ``path``, ``metadata``, ``objectId``, ``error`` and ``status`` were
overwritten instead. The node now refuses such a key when it starts, and the
validator warns when the config is checked. Drives the real ``IGlobal``,
``IValidator`` and ``IInstance`` through the engine-resolved schema.
"""

import importlib.util
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

NODES_SRC = Path(__file__).parent.parent.parent / 'src' / 'nodes'
DISCOVERY_PY = Path(__file__).parent.parent / 'framework' / 'discovery.py'
while str(NODES_SRC) in sys.path:
    sys.path.remove(str(NODES_SRC))
sys.path.insert(0, str(NODES_SRC))

from rocketlib import ConfigError, IGlobalBase  # noqa: E402
from response.IInstance import IInstance  # noqa: E402
from response.IValidator import IValidator  # noqa: E402
from ai.common.schema import Answer  # noqa: E402


class _Obj:
    """Minimal engine currentObject: a response dict plus the flags flush() reads."""

    def __init__(self):
        """Start with an empty response and no name, path or metadata."""
        self.response = {}
        self.hasComponentId = False
        self.hasMetadata = False
        self.hasName = False
        self.hasPath = False


def _global(config, logical_type='rocketride.response_text', cls=IGlobalBase):
    """Build the control (the framework IGlobal: the node has none of its own) or the IValidator for ``config``.

    Args:
        config: The connConfig, in the service's path-addressed shape.
        logical_type: The service: ``response_text`` declares ``laneName``, ``response`` declares ``lanes``.
        cls: The class to build.

    Returns:
        The IGlobal or IValidator.
    """
    glb = cls()
    glb.glb = SimpleNamespace(connConfig=config, logicalType=logical_type)
    return glb


def _instance(glb):
    """Build an IInstance bound to one call of the control, with an empty result object.

    Args:
        glb: The control.

    Returns:
        The IInstance.
    """
    inst = IInstance()
    inst.IGlobal = glb
    inst.instance = SimpleNamespace(currentObject=_Obj())
    inst.beginInstance()
    inst.open(None)
    return inst


# Listed here, not read from RESERVED_RESULT_KEYS, so that dropping a key from the node fails this test
_KEYS_THE_RESULT_ALREADY_HOLDS = (
    'result_types',
    'name',
    'path',
    'metadata',
    'objectId',
    'error',
    'status',
    'tokens',
    'controlId',
    'address',
    'traceId',
    'token',
    'resolved',
    'engineKey',
    'converged',
    'ignored',
    'team',
    'version',
    'appId',
    'credentials',
)


@pytest.mark.parametrize('key', _KEYS_THE_RESULT_ALREADY_HOLDS)
def test_a_reserved_lane_name_stops_the_node_with_a_clear_error(key):
    """Every reserved key is refused as the single-lane ``laneName`` when the call begins."""
    with pytest.raises(ValueError, match=f"Result key '{key}' is reserved"):
        _instance(_global({'laneName': key}))


def test_a_reserved_key_in_the_lanes_mapping_is_refused_too():
    """The generic service's ``lanes`` mapping is checked the same way, every key named once."""
    config = {
        'lanes': [
            {'laneId': 'text', 'laneName': 'status'},
            {'laneId': 'answers', 'laneName': 'result_types'},
            {'laneId': 'table', 'laneName': 'status'},
        ]
    }
    with pytest.raises(ValueError, match="Result key 'result_types', 'status' is reserved"):
        _instance(_global(config, 'rocketride.response'))


@pytest.mark.parametrize('key', ['metadata', 'status'])
def test_saving_a_reserved_key_is_refused(key):
    """The validator refuses a reserved key: a node saved with one would fail every call."""
    with pytest.raises(ConfigError, match=f"'{key}' is reserved"):
        _global({'laneName': key}, cls=IValidator).validateConfig()


def test_saving_a_reserved_key_in_the_lanes_mapping_is_refused():
    config = {'lanes': [{'laneId': 'text', 'laneName': 'metadata'}]}
    with pytest.raises(ConfigError, match="'metadata' is reserved"):
        _global(config, 'rocketride.response', cls=IValidator).validateConfig()


def test_a_lane_listed_twice_is_judged_by_its_last_entry_as_the_node_reads_it():
    """
    Failing first: the rule judged every entry of ``lanes``, while the node keeps the last complete entry per lane
    (configured_keys), so a lane remapped from a reserved key to an ordinary one was refused at save and at each call.
    The services file declares ``lanes`` keyed by ``laneId`` (itemKey), so the rule now judges the entries the node
    uses, read through the engine's own services loader here.
    """
    remapped = {'lanes': [{'laneId': 'text', 'laneName': 'metadata'}, {'laneId': 'text', 'laneName': 'my_text'}]}
    _global(remapped, 'rocketride.response', cls=IValidator).validateConfig()
    _instance(_global(remapped, 'rocketride.response'))

    reversed_ = {'lanes': [{'laneId': 'text', 'laneName': 'my_text'}, {'laneId': 'text', 'laneName': 'metadata'}]}
    with pytest.raises(ConfigError, match="'metadata' is reserved"):
        _global(reversed_, 'rocketride.response', cls=IValidator).validateConfig()
    with pytest.raises(ValueError, match="'metadata' is reserved"):
        _instance(_global(reversed_, 'rocketride.response'))


def test_valid_keys_validate_silently():
    """An ordinary custom key validates, and the shape-only check never looks at the key."""
    _global({'laneName': 'my_answers'}, cls=IValidator).validateConfig()
    _global({'laneName': 'status'}, cls=IValidator).validateConfig(syntaxOnly=True)


def test_a_custom_key_still_collects_every_lane():
    """A valid custom key gets a list for each lane, and result_types maps it back."""
    # One call of a control whose lanes all write under the key 'out'
    glb = _global({'laneName': 'out'})
    inst = _instance(glb)
    answer = Answer()
    answer.setAnswer('42')

    # One write on each lane; the text is written into the result by the flush
    inst.writeTable('| a |')
    inst.writeAnswers(answer)
    inst.writeJson({'k': 1})
    inst.writeText('hello')
    inst.flush()

    # Every lane under the one key, in the order written; the answer as the whole Answer in its items form
    response = inst.instance.currentObject.response
    written_answer = {
        'answer': [{'type': 'text', 'value': '42'}],
        'expectJson': False,
        'tokens': None,
        'stopReason': 'end_turn',
    }
    assert response['out'] == ['| a |', written_answer, {'k': 1}, 'hello\n\n']
    assert response['result_types'] == {'out': 'text'}


def test_unmapped_lanes_use_their_lane_type():
    """With no key configured, each lane keeps its own name, as before."""
    glb = _global({'lanes': [{'laneId': 'table', 'laneName': 'grid'}]}, 'rocketride.response')
    inst = _instance(glb)

    inst.writeTable('| a |')
    inst.writeJson({'k': 1})

    response = inst.instance.currentObject.response
    assert response['grid'] == ['| a |']
    assert response['json'] == [{'k': 1}]
    assert response['result_types'] == {'grid': 'table', 'json': 'json'}


def _default_lane_names():
    """Return ``(services file, default laneName)`` for every response service that sets a default.

    Read with the repo's JSONC reader: the services files have comments and trailing commas.

    Returns:
        ``(services file, logical type, default laneName)`` triples, sorted by file name.
    """
    spec = importlib.util.spec_from_file_location('_response_discovery', DISCOVERY_PY)
    discovery = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(discovery)
    found = []
    for path in sorted((NODES_SRC / 'response').glob('services*.json')):
        service = discovery._parse_service_json(str(path))
        assert service is not None, f'{path.name} did not parse'
        default = service.get('propertyDefinitions', {}).get('laneName', {}).get('default')
        if default:
            found.append((path.name, service['protocol'].replace('://', ''), default))
    return found


_DEFAULT_LANE_NAMES = _default_lane_names()


def test_the_services_still_set_defaults_to_check():
    """Guard the test below: with no defaults found it would check nothing and pass."""
    assert _DEFAULT_LANE_NAMES


@pytest.mark.parametrize(
    ('services_file', 'logical_type', 'lane_name'),
    _DEFAULT_LANE_NAMES,
    ids=[name for name, _, _ in _DEFAULT_LANE_NAMES],
)
def test_no_service_default_result_key_is_reserved(services_file, logical_type, lane_name):
    """A service's default key must stay usable: reserving it would stop every pipeline that keeps the default."""
    inst = _instance(_global({}, logical_type))
    assert inst._lane_name == lane_name
