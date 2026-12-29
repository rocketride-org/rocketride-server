# =============================================================================
# RocketRide Engine
# =============================================================================
# MIT License
# Copyright (c) 2026 Aparavi Software AG
# =============================================================================

"""Network-free unit tests for the CrewAI tool bridge's generated args_schema.

Bug: every tool call in a crew failed with

    Arguments validation failed: Field required [type=missing]

even for tools whose arguments the model had clearly supplied, and including
CrewAI's own delegation tool.

Root cause: ``crewai/tools/tool_usage.py`` intersects the model's emitted
argument keys with ``args_schema.model_json_schema()["properties"].keys()`` and
**silently drops** everything that does not match::

    acceptable_args = tool.args_schema.model_json_schema()['properties'].keys()
    arguments = {k: v for k, v in calling.arguments.items() if k in acceptable_args}

When nothing matches, ``arguments`` becomes ``{}`` and
``structured_tool.py`` validates that empty dict, reporting every required field
as missing with ``input_value={}``.

Our contribution was typing every field as ``Any``. CrewAI renders the generated
schema into the ReAct prompt as the ``Tool Arguments:`` block, and an ``Any``
field carries no ``"type"`` at all — so the model was shown argument names with
no types, while a second, differently-shaped copy of the schema was appended to
the description. These tests pin the generated schema: real types, no duplicated
schema text, and the exact empty-dict regression.
"""

from __future__ import annotations

import importlib
import json
import sys
import types
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any

import pytest

_NODES_DIR = Path(__file__).resolve().parents[2] / 'src' / 'nodes'
if str(_NODES_DIR) not in sys.path:
    sys.path.insert(0, str(_NODES_DIR))

_STUB_MODULE_NAMES = (
    'rocketlib',
    'crewai',
    'crewai.tools',
    'crewai.utilities.pydantic_schema_utils',
    'ai',
    'ai.common',
    'ai.common.agent',
    'ai.common.utils',
)


def _build_stubs() -> dict:
    from pydantic import BaseModel as PydanticBaseModel

    mod_rocketlib = types.ModuleType('rocketlib')
    mod_rocketlib.ToolDescriptor = dict

    mod_crewai = types.ModuleType('crewai')

    class BaseLLM:
        def __init__(self, model: str = '', temperature=None, **kwargs):
            self.model = model

    mod_crewai.BaseLLM = BaseLLM

    mod_crewai_tools = types.ModuleType('crewai.tools')

    class BaseTool(PydanticBaseModel):
        """Minimal stand-in: real BaseTool is a pydantic model with these fields."""

        name: str = ''
        description: str = ''
        args_schema: Any = None

    mod_crewai_tools.BaseTool = BaseTool
    mod_crewai.tools = mod_crewai_tools
    renderer = types.ModuleType('crewai.utilities.pydantic_schema_utils')

    def generate_model_description(model):
        schema = model.model_json_schema()
        # CrewAI unwraps Pydantic's Optional[T] before counting the displayed detail.
        for name, field in schema['properties'].items():
            branches = field.get('anyOf', [])
            if len(branches) == 2 and branches[-1] == {'type': 'null'}:
                schema['properties'][name] = branches[0]
        return {'json_schema': {'schema': schema}}

    renderer.generate_model_description = generate_model_description

    mod_ai = types.ModuleType('ai')
    mod_ai_common = types.ModuleType('ai.common')
    mod_agent = types.ModuleType('ai.common.agent')

    class AgentBase:
        pass

    class AgentContext:
        pass

    mod_agent.AgentBase = AgentBase
    mod_agent.AgentContext = AgentContext

    mod_utils = types.ModuleType('ai.common.utils')
    mod_utils.safe_str = str

    return {
        'rocketlib': mod_rocketlib,
        'crewai': mod_crewai,
        'crewai.tools': mod_crewai_tools,
        'crewai.utilities.pydantic_schema_utils': renderer,
        'ai': mod_ai,
        'ai.common': mod_ai_common,
        'ai.common.agent': mod_agent,
        'ai.common.utils': mod_utils,
    }


@contextmanager
def _scoped_stubs() -> Iterator[None]:
    original = {name: sys.modules.get(name) for name in _STUB_MODULE_NAMES}
    sys.modules.update(_build_stubs())
    try:
        yield
    finally:
        for name, module in original.items():
            if module is None:
                sys.modules.pop(name, None)
            else:
                sys.modules[name] = module


with _scoped_stubs():
    crewai_base = importlib.import_module('agent_crewai.crewai_base')


@pytest.fixture(autouse=True)
def _stubbed_crewai():
    """`_build_crew_tools` imports crewai and pydantic at call time, not import time."""
    with _scoped_stubs():
        yield


class _Recorder(crewai_base.CrewBase):
    def __init__(self):
        self.calls = []

    def call_tool(self, context, name, args):
        self.calls.append({'context': context, 'name': name, 'args': args})
        return {'ok': True}


def _tools(*descriptors):
    return _Recorder()._build_crew_tools(context=object(), tool_descriptors=list(descriptors))


def _schema_of(input_schema):
    descriptor = {'name': 'demo', 'description': 'Demo tool.', 'inputSchema': input_schema}
    return _tools(descriptor)[0].args_schema


# ---------------------------------------------------------------------------
# Types reach the prompt
# ---------------------------------------------------------------------------


class TestGeneratedTypes:
    @pytest.mark.parametrize(
        'json_type,expected',
        [
            ('string', 'string'),
            ('integer', 'integer'),
            ('number', 'number'),
            ('boolean', 'boolean'),
            ('array', 'array'),
            ('object', ['object']),
        ],
    )
    def test_required_field_carries_its_type(self, json_type, expected):
        schema = _schema_of({'type': 'object', 'required': ['value'], 'properties': {'value': {'type': json_type}}})
        rendered = schema.model_json_schema()['properties']['value']
        assert rendered.get('type') == expected

    def test_every_property_is_typed(self):
        """The regression: an all-Any model renders properties with no "type" key."""
        schema = _schema_of(
            {
                'type': 'object',
                'required': ['deal_id'],
                'properties': {
                    'deal_id': {'type': 'integer', 'description': 'Deal id.'},
                    'term': {'type': 'string'},
                },
            }
        )
        for name, prop in schema.model_json_schema()['properties'].items():
            assert _is_typed(prop), f'{name} rendered without a type: {prop}'

    def test_unknown_type_falls_back_to_any(self):
        schema = _schema_of({'type': 'object', 'required': ['weird'], 'properties': {'weird': {'type': 'nonsense'}}})
        assert schema.model_validate({'weird': {'anything': 1}}).weird == {'anything': 1}

    def test_missing_type_falls_back_to_any(self):
        schema = _schema_of({'type': 'object', 'required': ['x'], 'properties': {'x': {}}})
        assert schema.model_validate({'x': 'anything'}).x == 'anything'

    @pytest.mark.parametrize('json_type', [['string', 'null'], ['integer', 'string'], 123, {'oneOf': []}])
    def test_non_string_type_falls_back_to_any(self, json_type):
        """A JSON Schema union — `"type": ["string", "null"]` — is not a map key.

        Handing that list to dict.get raises TypeError on the unhashable key rather
        than returning the default, so one nullable property would abort the whole
        _build_crew_tools loop instead of leaving that field untyped.
        """
        schema = _schema_of({'type': 'object', 'required': ['x'], 'properties': {'x': {'type': json_type}}})
        assert schema.model_validate({'x': 'anything'}).x == 'anything'
        assert schema.model_validate({'x': None}).x is None


def _is_typed(prop: dict) -> bool:
    """Whether a rendered property advertises a type to the model.

    Required fields carry `type` directly; optional ones render as
    `anyOf: [{type: X}, {type: null}]`, which is equally informative.
    """
    if 'type' in prop:
        return True
    return any('type' in variant for variant in prop.get('anyOf', []))


# ---------------------------------------------------------------------------
# Nested fields and allowed values reach the prompt
# ---------------------------------------------------------------------------

_GUEST = {
    'type': 'object',
    'required': ['name'],
    'properties': {
        'name': {'type': 'string'},
        'loyalty_id': {'type': 'string', 'description': 'Loyalty number.'},
    },
}
_BOOKING = {
    'type': 'object',
    'required': ['guest', 'room'],
    'properties': {
        'guest': _GUEST,
        'room': {'type': 'string', 'enum': ['DLX', 'STD'], 'description': 'Room code.'},
        'extras': {
            'type': 'array',
            'items': {'type': 'object', 'required': ['code'], 'properties': {'code': {'enum': ['PARKING', 'SPA']}}},
        },
    },
}


def _shown(input_schema, name):
    """What the generated model shows for one argument, with the null branch of an optional one removed."""
    prop = _schema_of(input_schema).model_json_schema()['properties'][name]
    return next((v for v in prop.get('anyOf', []) if v.get('type') != 'null'), prop)


class TestNestedSchema:
    """CrewAI showed a nested object as ``{"type": "object"}``, so the model left its fields out."""

    def test_nested_fields_are_shown(self):
        guest = _shown(_BOOKING, 'guest')
        assert guest['properties']['name'] == {'type': 'string'}
        assert guest['properties']['loyalty_id']['type'] == 'string'

    def test_an_optional_nested_field_says_so(self):
        """Keep the hint alongside the schema's actual required list."""
        guest = _shown(_BOOKING, 'guest')
        assert guest['properties']['loyalty_id']['description'] == 'Optional. Loyalty number.'
        assert 'description' not in guest['properties']['name']

    def test_optional_arguments_keep_their_labels_when_crewai_unwraps_them(self):
        schema = {
            'required': ['id'],
            'properties': {
                'id': {'type': 'string', 'description': 'Booking ID.'},
                'floor': {'type': 'integer'},
                'room': _BOOKING['properties']['room'],
                'guest': {'$ref': '#/$defs/Guest'},
            },
            '$defs': {'Guest': {**_GUEST, 'description': 'Who stays.'}},
        }
        model = _schema_of(schema)
        shown = model.model_json_schema()
        # CrewAI rewrites required on the string form of the object type.
        assert shown['type'] == ['object']
        assert shown['required'] == ['id']
        props = shown['properties']
        assert props['id']['description'] == 'Booking ID.'
        assert props['floor']['description'] == 'Optional.'
        for name, label in [('room', 'Optional. Room code.'), ('guest', 'Optional. Who stays.')]:
            assert props[name]['description'] == label
            assert _shown(schema, name)['description'] == label
        assert model.model_validate({'id': 'x'}).guest is None
        assert model.model_validate({'id': 'x', 'room': None}).room is None
        assert schema['$defs']['Guest']['description'] == 'Who stays.'

    def test_optional_literal_hint_survives_a_reference_description(self):
        value = {'type': 'object'}
        schema = {
            'properties': {'mode': {'$ref': '#/$defs/Mode', 'description': 'Choose.'}},
            '$defs': {'Mode': {'const': value}},
        }
        desc = _shown(schema, 'mode')['description']
        assert desc == f'Optional. Choose. The value must equal {json.dumps(value)}.'

    def test_optional_fields_and_maps_survive_crewai_strict_schema_rewriting(self):
        # CrewAI only forces required fields and closes maps on the string form of the object type.
        options = {'type': 'object', 'properties': {'preferences': {'type': 'object', 'additionalProperties': True}}}
        schema = {
            'type': 'object',
            'properties': {
                'guest': _GUEST,
                'guests': {'type': 'array', 'items': {'$ref': '#/$defs/Guest'}},
                'options': options,
            },
            '$defs': {'Guest': _GUEST},
        }
        for guest in (_shown(schema, 'guest'), _shown(schema, 'guests')['items']):
            assert guest['type'] == ['object']
            assert guest['required'] == ['name']
        shown = _shown(schema, 'options')
        assert shown['type'] == ['object']
        assert 'required' not in shown
        assert shown['properties']['preferences']['type'] == ['object']
        assert shown['properties']['preferences']['additionalProperties'] is True
        assert _shown(_BOOKING, 'extras')['items']['type'] == ['object']
        assert _schema_of(schema).model_validate({'guest': {'name': 'Maria'}}).guest == {'name': 'Maria'}

    @pytest.mark.parametrize('via_ref', [False, True])
    def test_extra_keys_are_allowed_unless_explicitly_forbidden(self, via_ref):
        """Preserve an open object even when every named field is required."""
        options = {'type': 'object', 'properties': {'id': {'type': 'string'}}, 'required': ['id']}
        schema = {
            'type': 'object',
            'properties': {'options': {'$ref': '#/$defs/Options'} if via_ref else options},
            'required': ['options'],
            '$defs': {'Options': options},
        }
        shown = _shown(schema, 'options')
        assert shown['type'] == ['object']
        assert 'additionalProperties' not in shown
        assert shown['required'] == ['id']
        args = {'options': {'id': 'x', 'extra': 1}}
        assert _schema_of(schema).model_validate(args).model_dump() == args

        options['additionalProperties'] = False
        closed = _shown(schema, 'options')
        assert closed['type'] == 'object'
        assert closed['additionalProperties'] is False

    def test_allowed_values_are_shown(self):
        assert _shown(_BOOKING, 'room')['enum'] == ['DLX', 'STD']

    def test_array_items_are_shown(self):
        items = _shown(_BOOKING, 'extras')['items']
        assert items['properties']['code']['enum'] == ['PARKING', 'SPA']

    @pytest.mark.parametrize('name', ['anyOf', 'oneOf'])
    def test_union_keyword_as_field_name_leaves_only_that_argument_shallow(self, name):
        # CrewAI mistakes the field for a union and falls back to a description without any arguments.
        filters = {'type': 'object', 'properties': {name: {'type': 'array', 'items': {'type': 'string'}}}}
        schema = {'type': 'object', 'properties': {'filters': filters, 'guest': _GUEST}}

        assert 'properties' not in _shown(schema, 'filters')
        assert _shown(schema, 'filters')['type'] == ['object']
        assert 'loyalty_id' in _shown(schema, 'guest')['properties']
        args = {'filters': {name: ['x']}}
        assert _schema_of(schema).model_validate(args).filters == args['filters']

    @pytest.mark.parametrize('keyword', ['anyOf', 'oneOf'])
    def test_union_keyword_as_schema_is_shown(self, keyword):
        choice = {keyword: [{'type': 'string'}, {'type': 'integer'}]}
        schema = {'type': 'object', 'properties': {'filters': {'type': 'object', 'properties': {'x': choice}}}}
        field = _shown(schema, 'filters')['properties']['x']
        if keyword == 'oneOf':
            assert 'exactly one' in field['description'] and json.dumps(choice[keyword]) in field['description']
        else:
            assert field[keyword] == choice[keyword]

    @pytest.mark.parametrize(
        'key,value',
        [
            ('examples', [{'anyOf': ['sale', 'clearance']}]),
            ('examples', [{'oneOf': 1}]),
            ('examples', [{'$ref': '#/$defs/Discount'}]),
            ('examples', [{'type': 'object'}]),
            ('examples', [{'format': 'blue'}]),
            ('default', {'type': ['number', 'null']}),
            ('enum', [{'type': 'object'}]),
            ('const', {'meta': {'type': 'object'}}),
            ('default', {'tags': {'oneOf': ['sale']}}),
            ('const', {'anyOf': ['sale']}),
            ('enum', [{'anyOf': ['sale']}]),
        ],
    )
    def test_literals_that_look_like_schemas_do_not_reach_the_renderer(self, key, value):
        # CrewAI also walks JSON data as schemas. A literal union key can hide every argument.
        tags = {'type': 'object', 'additionalProperties': True, key: value}
        filters = {'type': 'object', 'properties': {'tags': tags, 'kind': {'enum': ['sale', 'clearance']}}}
        schema = {'type': 'object', 'properties': {'filters': filters, 'guest': _GUEST}}

        shown = _shown(schema, 'filters')['properties']
        assert key not in shown['tags']
        if key in ('const', 'enum'):
            assert json.dumps(value) in shown['tags']['description']
        assert shown['kind']['enum'] == ['sale', 'clearance']
        assert 'loyalty_id' in _shown(schema, 'guest')['properties']
        assert tags[key] == value

    @pytest.mark.parametrize('keyword,choice', [('enum', [{'type': 'object'}]), ('const', {'type': 'object'})])
    def test_reference_description_preserves_literal_choices(self, keyword, choice):
        """Apply choice hints after the nearest description in a reference chain wins."""
        schema = {
            'type': 'object',
            'required': ['mode'],
            'properties': {'mode': {'$ref': '#/$defs/Alias', 'description': 'Choose a mode.'}},
            '$defs': {
                'Alias': {'$ref': '#/$defs/Mode', 'description': 'Alias.'},
                'Mode': {'type': 'object', keyword: choice, 'description': 'Original.'},
            },
        }
        shown = _shown(schema, 'mode')
        assert shown['description'].startswith('Choose a mode.')
        assert shown['description'].count(json.dumps(choice)) == 1
        assert keyword not in shown

    def test_object_choices_remain_visible_without_becoming_schemas(self):
        """Preserve the original description and literal choices without changing validation."""
        values = [{'type': 'object'}, {'type': 'text'}]
        prop = {'type': 'object', 'enum': values, 'description': 'Choose a mode.'}
        schema = {'type': 'object', 'properties': {'mode': prop}, 'required': ['mode']}
        shown = _shown(schema, 'mode')

        assert 'enum' not in shown
        assert shown['description'] == f'Choose a mode. Allowed values are {json.dumps(values)}.'
        assert _schema_of(schema).model_validate({'mode': values[0]}).mode == values[0]

    @pytest.mark.parametrize(
        'value', [{'anyOf': ['sale']}, {'oneOf': 1}, {'$ref': '#/$defs/Discount'}, {'type': 'object'}]
    )
    def test_unsafe_optional_default_is_hidden_but_still_used(self, value):
        filters = {'type': 'object', 'properties': {'category': {'type': 'string'}}, 'default': value}
        model = _schema_of({'type': 'object', 'properties': {'filters': filters, 'guest': _GUEST}})
        props = model.model_json_schema()['properties']

        assert 'default' not in props['filters']
        assert 'category' in props['filters']['anyOf'][0]['properties']
        assert 'guest' in props
        assert model.model_validate({}).filters == value
        assert model.model_validate({'filters': {'category': 'other'}}).filters == {'category': 'other'}

    def test_safe_literals_are_still_shown(self):
        tag = {'type': 'object', 'properties': {'code': {'type': 'string'}}, 'default': {'code': 'sale'}}
        tag['examples'] = [{'code': 'sale'}, {'code': 'clearance'}]
        model = _schema_of({'type': 'object', 'properties': {'tag': tag}})
        shown = model.model_json_schema()['properties']['tag']

        assert shown['default'] == tag['default']
        assert shown['anyOf'][0]['examples'] == tag['examples']

    def test_boolean_fields_keep_their_meaning(self):
        options = {'type': 'object', 'properties': {'blocked': False, 'free': True}}
        schema = {'properties': {'options': options}, 'required': ['options']}
        props = _shown(schema, 'options')['properties']
        assert props['blocked']['not'] == {}
        assert 'Optional' not in props['blocked']['description']
        assert props['free'] == {'description': 'Optional.'}

    @pytest.mark.parametrize('keyword', ['anyOf', 'oneOf'])
    @pytest.mark.parametrize('unrestricted', [{}, True, {'$ref': '#/$defs/Anything'}])
    def test_unrestricted_union_branch_is_not_rewritten_by_crewai(self, keyword, unrestricted):
        choice = {keyword: [unrestricted, {'type': 'null'}]}
        schema = {'properties': {'value': choice}, 'required': ['value'], '$defs': {'Anything': {}}}
        model = _schema_of(schema)
        field = model.model_json_schema()['properties']['value']
        branches = [{'description': 'Any JSON value, including arrays.'}, {'const': None}]
        if keyword == 'oneOf':
            assert 'exactly one' in field['description'] and json.dumps(branches) in field['description']
        else:
            assert field[keyword] == branches
        assert model.model_validate({'value': [1]}).value == [1]

    def test_exclusive_choices_keep_their_rule_and_referenced_alternatives(self):
        alternatives = [{'enum': ['A', 'B']}, {'enum': ['B', 'C']}]
        schema = {
            'properties': {'choice': {'$ref': '#/$defs/Choice', 'description': 'Pick a code.'}},
            '$defs': {'Choice': {'oneOf': [{'$ref': '#/$defs/Left'}, alternatives[1]]}, 'Left': alternatives[0]},
        }
        field = _shown(schema, 'choice')
        assert 'oneOf' not in field and 'anyOf' not in field
        assert field['description'].startswith('Optional. Pick a code.')
        assert 'exactly one' in field['description']
        assert json.dumps(alternatives) in field['description']

    def test_nested_constraints_expand_references_without_changing_validation(self):
        item = {'$ref': '#/$defs/Code'}
        prop = {
            'type': 'object',
            'patternProperties': {'^x-': item},
            'additionalProperties': False,
            'if': {'required': ['x-a']},
            'then': {'required': ['x-b']},
            'else': {'not': {'required': ['x-c']}},
        }
        code = {'enum': ['A', 'B'], 'not': {'const': 'B'}}
        schema = {
            'properties': {'options': prop, 'codes': {'type': 'array', 'contains': item}},
            '$defs': {'Code': code},
        }
        shown = _shown(schema, 'options')
        assert shown['patternProperties']['^x-'] == code
        assert shown['type'] == ['object'] and shown['additionalProperties'] is False
        for keyword in ('if', 'then', 'else'):
            assert shown[keyword] == prop[keyword]
        assert _shown(schema, 'codes')['contains'] == code
        assert _schema_of(schema).model_validate({'options': {'extra': 1}}).options == {'extra': 1}
        assert prop['patternProperties']['^x-'] == {'$ref': '#/$defs/Code'}

    def test_unsupported_schema_does_not_leave_misleading_detail(self):
        prop = {'type': 'string', 'enum': ['A', 'B'], 'unknownKeyword': {'const': 'A'}}
        schema = {'properties': {'code': prop, 'guest': _GUEST}}
        assert 'enum' not in _shown(schema, 'code')
        assert 'loyalty_id' in _shown(schema, 'guest')['properties']

    @pytest.mark.parametrize('keyword', ['if', 'not'])
    def test_exclusive_predicate_falls_back_instead_of_matching_every_value(self, keyword):
        prop = {'type': 'object', keyword: {'oneOf': [{'required': ['a']}, {'required': ['b']}]}}
        field = _shown({'properties': {'value': prop}}, 'value')
        assert field['type'] == ['object']
        assert keyword not in field

    @pytest.mark.parametrize(
        'prop',
        [
            {'type': 'object', 'not': {'$ref': '#/$defs/Node'}},
            {'type': 'array', 'contains': {'oneOf': [{'enum': ['A', 'B']}, {'enum': ['B', 'C']}]}, 'maxContains': 1},
        ],
        ids=['recursive-not', 'counted-contains'],
    )
    def test_a_loosened_predicate_falls_back_instead_of_refusing_valid_values(self, prop):
        node = {'type': 'object', 'required': ['p'], 'properties': {'p': {'$ref': '#/$defs/Node'}}}
        field = _shown({'properties': {'value': prop}, 'required': ['value'], '$defs': {'Node': node}}, 'value')
        assert not {'not', 'contains', 'maxContains'} & field.keys()

    def test_required_nullable_reference_keeps_a_null_choice(self):
        prop = {'anyOf': [{'type': 'string'}, {'$ref': '#/$defs/Null'}]}
        schema = {'properties': {'x': prop}, 'required': ['x'], '$defs': {'Null': {'type': 'null'}}}
        field = _schema_of(schema).model_json_schema()['properties']['x']
        assert field['anyOf'] == [{'type': 'string'}, {'const': None}]
        assert _schema_of(schema).model_validate({'x': None}).x is None

    def test_expansion_stops_before_formatting_an_oversized_referenced_literal(self, monkeypatch):
        monkeypatch.setattr(crewai_base, '_MAX_TOOL_DETAIL_CHARS', 256)
        schema = {
            'properties': {'item': {'$ref': '#/$defs/Item'}, 'room': {'enum': ['STD', 'DLX']}},
            '$defs': {'Item': {'const': {'anyOf': ['x' * 300]}}},
            'required': ['item', 'room'],
        }

        def unexpected_formatting(value):
            pytest.fail('oversized literal reached the renderer')

        budget = crewai_base._ExpansionBudget()
        with monkeypatch.context() as patch:
            patch.setattr(crewai_base, '_conflicts_with_renderer', unexpected_formatting)
            assert crewai_base._shown_schema(schema['properties']['item'], schema, budget) is None
        assert crewai_base._shown_schema(schema['properties']['room'], schema, budget) == {'enum': ['STD', 'DLX']}

    def test_failed_expansions_share_the_work_budget_across_arguments(self, monkeypatch):
        monkeypatch.setattr(crewai_base, '_MAX_TOOL_DETAIL_CHARS', 100)
        schema = {'$defs': {'Long': {'enum': ['x' * 70]}}}
        prop = {'anyOf': [{'$ref': '#/$defs/Long'}, {'$ref': '#/$defs/Long'}]}
        budget = crewai_base._ExpansionBudget()
        for _ in range(16):
            assert crewai_base._shown_schema(prop, schema, budget) is None
        assert crewai_base._shown_schema({'enum': ['short']}, schema, budget) is None

    def test_detail_is_shared_across_thirty_tools_and_resets_for_each_build(self):
        field = {'type': 'string', 'enum': ['x' * 4500]}
        schema = {'properties': {'code': field}, 'required': ['code']}
        descriptors = [{'name': f'tool_{i}', 'inputSchema': schema} for i in range(30)]
        tools = _tools(*descriptors)
        assert len(tools) == 30
        fields = [tool.args_schema.model_json_schema()['properties']['code'] for tool in tools]
        assert 'enum' in fields[0] and 'enum' not in fields[-1]
        assert sum(len(f['enum'][0]) for f in fields if 'enum' in f) <= 32_768
        assert all(f['type'] == 'string' for f in fields)
        assert _shown(schema, 'code')['enum'] == field['enum']

    def test_renderer_failure_keeps_flat_arguments_and_restores_space_for_the_next_tool(self, monkeypatch):
        monkeypatch.setattr(crewai_base, '_MAX_TOOL_DETAIL_CHARS', 1000)
        renderer = sys.modules['crewai.utilities.pydantic_schema_utils']
        render = renderer.generate_model_description
        calls = []

        def reject_first(model):
            calls.append(model)
            if len(calls) == 1:
                raise ValueError('unsupported schema')
            return render(model)

        monkeypatch.setattr(renderer, 'generate_model_description', reject_first)
        schema = {'properties': {'code': {'type': 'string', 'enum': ['x' * 600]}}, 'required': ['code']}
        first, second = _tools(*[{'name': name, 'inputSchema': schema} for name in ('first', 'second')])
        assert len(calls) == 2
        assert 'enum' not in first.args_schema.model_json_schema()['properties']['code']
        assert first.args_schema.model_validate({'code': 'ok'}).code == 'ok'
        assert 'enum' in second.args_schema.model_json_schema()['properties']['code']

    def test_rendered_overhead_only_trims_arguments_that_do_not_fit(self, monkeypatch):
        monkeypatch.setattr(crewai_base, '_MAX_TOOL_DETAIL_CHARS', 1000)
        field = {'type': 'string', 'enum': ['x' * 410]}
        schema = {'properties': {'first': field, 'second': field}, 'required': ['first', 'second']}
        fields = _schema_of(schema).model_json_schema()['properties']
        assert fields['first']['enum'] == field['enum']
        assert fields['second']['type'] == 'string'
        assert 'enum' not in fields['second']

    def test_failed_expansions_share_the_work_budget_across_tools(self, monkeypatch):
        monkeypatch.setattr(crewai_base, '_MAX_TOOL_DETAIL_CHARS', 100)
        ref = {'$ref': '#/$defs/Long'}
        schema = {'properties': {'item': {'anyOf': [ref, ref]}}, '$defs': {'Long': {'enum': ['x' * 70]}}}
        tools = [{'name': f'bad_{i}', 'inputSchema': schema} for i in range(16)]
        small = {'properties': {'code': {'enum': ['short']}}, 'required': ['code']}
        last = _tools(*tools, {'name': 'last', 'inputSchema': small})[-1]
        assert 'enum' not in last.args_schema.model_json_schema()['properties']['code']
        assert _shown(small, 'code')['enum'] == ['short']

    def test_budget_limits_repeated_reference_text_across_arguments(self, monkeypatch):
        # Even a handful of references can repeat a long description or enum across the prompt.
        monkeypatch.setattr(crewai_base, '_MAX_TOOL_DETAIL_CHARS', 1000)
        ref = {'type': 'string', '$ref': '#/$defs/Code'}
        schema = {
            'type': 'object',
            'properties': {'first': ref, 'second': ref, 'room': {'type': 'string', 'enum': ['STD', 'DLX']}},
            '$defs': {'Code': {'type': 'string', 'enum': ['x' * 600]}},
        }

        assert 'enum' in _shown(schema, 'first')
        assert 'enum' not in _shown(schema, 'second')
        assert _shown(schema, 'second')['type'] == 'string'
        assert _shown(schema, 'room')['enum'] == ['STD', 'DLX']

    def test_small_reference_graph_cannot_repeat_a_long_enum_throughout_the_prompt(self):
        defs = {
            f'D{i}': {'type': 'object', 'properties': {k: {'$ref': f'#/$defs/D{i + 1}'} for k in ('left', 'right')}}
            for i in range(6)
        }
        defs['D6'] = {'type': 'string', 'enum': [f'product-classification-{i:03}' for i in range(100)]}
        schema = {
            'type': 'object',
            'properties': {'filters': {'$ref': '#/$defs/D0'}, 'guest': _GUEST},
            'required': ['filters', 'guest'],
            '$defs': defs,
        }

        model = _schema_of(schema)
        props = model.model_json_schema()['properties']
        assert 'properties' not in props['filters']
        assert 'loyalty_id' in props['guest']['properties']
        args = {'filters': {'left': {'right': 'x'}}, 'guest': {'name': 'Maria'}}
        assert model.model_validate(args).model_dump() == args

    def test_large_integers_use_the_budget_before_literal_formatting(self, monkeypatch):
        monkeypatch.setattr(crewai_base, '_MAX_TOOL_DETAIL_CHARS', 128)
        schema = {'$defs': {'Code': {'const': {'type': 'object', 'code': -(10**180)}}}}
        budget = crewai_base._ExpansionBudget()

        def unexpected_formatting(value):
            pytest.fail('large integer reached literal formatting')

        monkeypatch.setattr(crewai_base, '_conflicts_with_renderer', unexpected_formatting)
        assert crewai_base._shown_schema({'$ref': '#/$defs/Code'}, schema, budget) is None

    def test_schema_count_resets_per_argument_but_work_is_shared(self, monkeypatch):
        monkeypatch.setattr(crewai_base, '_MAX_SHOWN_SCHEMAS', 1)
        budget = crewai_base._ExpansionBudget()
        budget.charge('ok')
        remaining = budget.remaining
        assert crewai_base._shown_schema({'items': {'type': 'string'}}, {}, budget) is None
        assert crewai_base._shown_schema({'enum': ['A']}, {}, budget) == {'enum': ['A']}
        assert budget.remaining < remaining

    @pytest.mark.parametrize('nested', [False, True])
    def test_reference_and_sibling_constraints_both_apply(self, nested):
        code = {'$ref': '#/$defs/Alias', 'enum': ['B', 'C'], 'description': 'Booking code.'}
        prop = {'type': 'object', 'properties': {'code': code}, 'required': ['code']} if nested else code
        schema = {
            'properties': {'value': prop},
            'required': ['value'],
            '$defs': {'Alias': {'$ref': '#/$defs/Code'}, 'Code': {'type': 'string', 'enum': ['A', 'B']}},
        }
        shown = _shown(schema, 'value')
        item = shown['properties']['code'] if nested else shown
        assert item['description'] == 'Booking code.'
        assert [part['enum'] for part in item['allOf']] == [['A', 'B'], ['B', 'C']]
        assert 'enum' not in item
        # Validation remains the host's job.
        value = {'code': 'C'} if nested else 'C'
        assert _schema_of(schema).model_validate({'value': value}).value == value

    @pytest.mark.parametrize('sibling', [{}, {'type': 'object'}, {'type': ['object']}])
    def test_repeated_object_type_does_not_close_a_reference(self, sibling):
        schema = {
            'properties': {'guest': {'$ref': '#/$defs/Guest', **sibling}},
            'required': ['guest'],
            '$defs': {'Guest': _GUEST},
        }
        # A separate bare object branch becomes a closed, empty object when CrewAI renders it.
        guest = _shown(schema, 'guest')
        assert 'allOf' not in guest
        assert guest['type'] == ['object']
        assert guest['required'] == ['name']
        assert guest['properties']['name'] == {'type': 'string'}

    def test_reference_and_sibling_keep_both_numeric_bounds(self):
        schema = {
            'properties': {'count': {'$ref': '#/$defs/Count', 'minimum': 1}},
            '$defs': {'Count': {'type': 'integer', 'minimum': 3}},
        }
        assert [part['minimum'] for part in _shown(schema, 'count')['allOf']] == [3, 1]

    def test_references_are_replaced(self):
        schema = {
            'type': 'object',
            'required': ['guest'],
            'properties': {'guest': {'$ref': '#/$defs/Guest'}},
            '$defs': {'Guest': {**_GUEST, 'description': 'Who stays.'}},
        }
        guest = _shown(schema, 'guest')
        assert guest['properties']['name'] == {'type': 'string'}
        assert guest['description'] == 'Who stays.'
        assert '$ref' not in str(guest)

    def test_a_type_that_holds_itself_ends(self):
        schema = {
            'type': 'object',
            'properties': {'tree': {'$ref': '#/$defs/Node'}},
            '$defs': {
                'Node': {
                    'type': 'object',
                    'properties': {'children': {'type': 'array', 'items': {'$ref': '#/$defs/Node'}}},
                }
            },
        }
        assert _shown(schema, 'tree')['properties']['children']['items'] == {'type': ['object']}

    @pytest.mark.parametrize('ref', ['#/$defs/Missing', 'https://example.com/guest.json'])
    def test_a_reference_that_cannot_be_followed_leaves_the_plain_type(self, ref):
        schema = {'type': 'object', 'required': ['guest'], 'properties': {'guest': {'type': 'object', '$ref': ref}}}
        assert _shown(schema, 'guest')['type'] == ['object']
        assert '$ref' not in str(_shown(schema, 'guest'))

    def test_a_reference_that_also_declares_fields_leaves_the_plain_type(self):
        """Both sets of fields apply: showing only one would hide the other from the model."""
        guest = {'$ref': '#/$defs/Guest', 'properties': {'tag': {'type': 'string'}}, 'required': ['tag']}
        schema = {'type': 'object', 'required': ['guest'], 'properties': {'guest': guest}, '$defs': {'Guest': _GUEST}}
        assert not {'properties', 'allOf'} & _shown(schema, 'guest').keys()

    def test_references_that_double_at_each_step_are_not_expanded(self):
        defs = {
            f'D{i}': {'type': 'object', 'properties': {k: {'$ref': f'#/$defs/D{i + 1}'} for k in ('a', 'b')}}
            for i in range(40)
        }
        defs['D40'] = {'type': 'string'}
        schema = {'type': 'object', 'required': ['x'], 'properties': {'x': {'$ref': '#/$defs/D0'}}, '$defs': defs}
        assert 'properties' not in _shown(schema, 'x')
        assert _schema_of(schema).model_validate({'x': {'a': 1}}).x == {'a': 1}

    def test_validation_stays_as_loose_as_before(self):
        """The host tool judges nested values: refusing them here would hide its own message."""
        given = {'guest': {'loyalty_id': 7, 'extra': True}, 'room': 'PENTHOUSE', 'extras': [{'code': 'x'}]}
        assert _schema_of(_BOOKING).model_validate(given).model_dump() == given

    def test_the_tools_own_schema_is_not_changed(self):
        before = json.dumps(_BOOKING)
        _schema_of(_BOOKING).model_json_schema()
        assert json.dumps(_BOOKING) == before


# ---------------------------------------------------------------------------
# Validation behaviour
# ---------------------------------------------------------------------------


class TestValidation:
    def test_required_stays_required(self):
        schema = _schema_of({'type': 'object', 'required': ['deal_id'], 'properties': {'deal_id': {'type': 'integer'}}})
        assert schema.model_json_schema()['required'] == ['deal_id']

    def test_the_reported_regression(self):
        """Validating {} against a schema with required fields is what produced the error."""
        schema = _schema_of({'type': 'object', 'required': ['deal_id'], 'properties': {'deal_id': {'type': 'integer'}}})
        with pytest.raises(Exception, match='deal_id'):
            schema.model_validate({})
        assert schema.model_validate({'deal_id': 7}).deal_id == 7

    def test_string_digits_coerce_to_integer(self):
        """Any blocked this: a model emitting "7" could not be repaired."""
        schema = _schema_of({'type': 'object', 'required': ['deal_id'], 'properties': {'deal_id': {'type': 'integer'}}})
        assert schema.model_validate({'deal_id': '7'}).deal_id == 7

    def test_optional_field_may_be_omitted_or_null(self):
        schema = _schema_of(
            {
                'type': 'object',
                'required': ['term'],
                'properties': {'term': {'type': 'string'}, 'limit': {'type': 'integer'}},
            }
        )
        assert schema.model_validate({'term': 'acme'}).limit is None
        assert schema.model_validate({'term': 'acme', 'limit': None}).limit is None
        assert schema.model_validate({'term': 'acme', 'limit': 5}).limit == 5

    def test_declared_default_is_preserved(self):
        schema = _schema_of({'type': 'object', 'properties': {'status': {'type': 'string', 'default': 'open'}}})
        assert schema.model_validate({}).status == 'open'

    def test_unknown_keys_are_ignored_not_rejected(self):
        schema = _schema_of({'type': 'object', 'required': ['term'], 'properties': {'term': {'type': 'string'}}})
        assert schema.model_validate({'term': 'acme', 'stray': 1}).term == 'acme'


# ---------------------------------------------------------------------------
# The argument filter CrewAI applies before validating
# ---------------------------------------------------------------------------


class TestArgumentFilterSurvival:
    """crewai/tools/tool_usage.py keeps only keys the schema declares."""

    def test_real_parameter_names_survive_the_filter(self):
        schema = _schema_of(
            {
                'type': 'object',
                'required': ['deal_id'],
                'properties': {'deal_id': {'type': 'integer'}, 'limit': {'type': 'integer'}},
            }
        )
        acceptable = schema.model_json_schema()['properties'].keys()
        emitted = {'deal_id': 7, 'limit': 5}
        assert {k: v for k, v in emitted.items() if k in acceptable} == emitted

    def test_zero_arg_tool_advertises_no_parameters(self):
        """The old fallback declared a bogus required `input` field for these."""
        for empty in ({'type': 'object', 'properties': {}}, {}, None, 'not a schema'):
            schema = _schema_of(empty)
            assert schema.model_json_schema().get('properties', {}) == {}


# ---------------------------------------------------------------------------
# Malformed descriptors must not take down the whole tool list
# ---------------------------------------------------------------------------


class TestMalformedSchemas:
    @pytest.mark.parametrize(
        'input_schema',
        [
            {'type': 'object', 'properties': 'not a dict'},
            {'type': 'object', 'properties': {'x': 'not a dict'}, 'required': ['x']},
            {'type': 'object', 'properties': {'x': {'type': 'string'}}, 'required': None},
            {'type': 'object', 'properties': {'': {'type': 'string'}}},
        ],
    )
    def test_does_not_raise(self, input_schema):
        assert _schema_of(input_schema) is not None

    def test_a_bad_descriptor_does_not_drop_the_good_ones(self):
        tools = _tools(
            {
                'name': 'good',
                'description': 'ok',
                'inputSchema': {'type': 'object', 'properties': {'a': {'type': 'string'}}},
            },
            {'name': 'bad', 'description': 'broken', 'inputSchema': {'properties': 'nope'}},
        )
        assert [t.name for t in tools] == ['good', 'bad']


# ---------------------------------------------------------------------------
# Description
# ---------------------------------------------------------------------------


class TestDescription:
    def test_schema_is_not_duplicated_into_the_description(self):
        tool = _tools(
            {
                'name': 'deal_get',
                'description': 'Get a single deal by id.',
                'inputSchema': {
                    'type': 'object',
                    'required': ['deal_id'],
                    'properties': {'deal_id': {'type': 'integer'}},
                },
            }
        )[0]
        assert 'Tool input schema (JSON)' not in tool.description
        assert tool.description == 'Get a single deal by id.'

    def test_missing_description_gets_a_fallback(self):
        tool = _tools({'name': 'thing', 'inputSchema': {}})[0]
        assert tool.name in tool.description

    def test_repr_is_a_one_liner(self):
        tool = _tools({'name': 'deal_get', 'description': 'Line one.\nLine two.', 'inputSchema': {}})[0]
        assert repr(tool) == "Tool(name='deal_get', description='Line one.')"


# ---------------------------------------------------------------------------
# Forwarding
# ---------------------------------------------------------------------------


class TestForwarding:
    def test_run_forwards_validated_args_to_the_host(self):
        recorder = _Recorder()
        tool = recorder._build_crew_tools(
            context='ctx',
            tool_descriptors=[
                {
                    'name': 'deal_get',
                    'description': 'd',
                    'inputSchema': {'type': 'object', 'properties': {'deal_id': {'type': 'integer'}}},
                }
            ],
        )[0]

        assert tool._run(deal_id=7) == '{"ok": true}'
        assert recorder.calls == [{'context': 'ctx', 'name': 'deal_get', 'args': {'deal_id': 7}}]

    def test_host_errors_come_back_as_structured_output(self):
        class _Boom(_Recorder):
            def call_tool(self, context, name, args):
                raise RuntimeError('host exploded')

        tool = _Boom()._build_crew_tools(
            context='ctx', tool_descriptors=[{'name': 't', 'description': 'd', 'inputSchema': {}}]
        )[0]
        out = tool._run()
        assert 'host exploded' in out
        assert 'RuntimeError' in out
