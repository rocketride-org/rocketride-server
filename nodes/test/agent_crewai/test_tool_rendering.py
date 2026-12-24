# =============================================================================
# RocketRide Engine
# =============================================================================
# MIT License
# Copyright (c) 2026 Aparavi Software AG
# =============================================================================

"""Exercise CrewAI's actual ReAct prompt renderer outside the unit tests' stub fixture."""

import json

import pytest

from .test_tool_schema import _tools, crewai_base


def test_rendered_tool_list_preserves_fields_and_shares_the_detail_limit(monkeypatch):
    pytest.importorskip('crewai')
    from crewai.utilities.agent_utils import render_text_description_and_args

    guest = {
        'type': 'object',
        'required': ['name'],
        'properties': {
            'name': {'type': 'string'},
            'room': {'type': 'string', 'enum': ['STD', 'DLX']},
            'details': {'type': 'string', 'description': 'x' * 4500},
            'extra': {'anyOf': [{}, {'type': 'null'}]},
            'choice': {'enum': [{'type': 'object'}]},
        },
    }
    schema = {
        'type': 'object',
        'properties': {'guest': {'$ref': '#/$defs/Guest'}, 'floor': {'type': 'integer'}},
        'required': ['guest'],
        '$defs': {'Guest': guest},
    }
    descriptors = [{'name': f'book_{i}', 'description': 'Book a room.', 'inputSchema': schema} for i in range(30)]

    def prompt():
        return render_text_description_and_args([tool.to_structured_tool() for tool in _tools(*descriptors)])

    detailed = prompt()
    monkeypatch.setattr(crewai_base, '_MAX_TOOL_DETAIL_CHARS', 0)
    flat = prompt()
    assert 0 < len(detailed) - len(flat) <= 32_768
    blocks = [json.JSONDecoder().raw_decode(text)[0] for text in detailed.split('Tool Arguments: ')[1:]]
    assert len(blocks) == 30
    for block in blocks:
        assert block['required'] == ['guest']
        assert block['properties']['floor']['description'].startswith('Optional.')
    shown = blocks[0]['properties']['guest']
    assert shown['required'] == ['name']
    assert shown['properties']['room']['enum'] == ['STD', 'DLX']
    # CrewAI can rewrite these valid inputs without raising a rendering error.
    extra = shown['properties']['extra']['anyOf']
    assert 'including arrays' in extra[0]['description']
    assert extra[1] == {'const': None}
    assert json.dumps([{'type': 'object'}]) in shown['properties']['choice']['description']
    assert 'room' not in blocks[-1]['properties']['guest'].get('properties', {})


@pytest.mark.parametrize('structured', [False, True])
def test_rendered_constraints_and_required_null_survive_crewai(structured, monkeypatch):
    pytest.importorskip('crewai')
    from crewai.utilities.agent_utils import render_text_description_and_args
    from jsonschema import Draft202012Validator

    alternatives = [{'enum': ['A', 'B']}, {'enum': ['B', 'C']}]
    props = {
        'choice': {'oneOf': alternatives},
        'code': {'enum': ['A', 'B'], 'not': {'const': 'B'}},
        'options': {'type': 'object', 'patternProperties': {'^x-': {'type': 'string'}}, 'additionalProperties': False},
        'nullable': {'anyOf': [{'type': 'string'}, {'type': 'null'}]},
        'nullable_list': {'type': ['string', 'null']},
    }
    schema = {'properties': props, 'required': list(props)}

    def render():
        tool = _tools({'name': 'check', 'inputSchema': schema})[0]
        prompt = render_text_description_and_args([tool.to_structured_tool() if structured else tool])
        shown = json.JSONDecoder().raw_decode(prompt.split('Tool Arguments: ')[1])[0]
        assert set(shown['required']) == set(props)
        return tool.args_schema, shown['properties']

    model, fields = render()
    choice = fields['choice']
    assert 'anyOf' not in choice
    assert 'exactly one' in choice['description']
    assert json.dumps(alternatives) in choice['description']
    for key, values in {
        'code': ['A', 'B', 'C'],
        'options': [{'x-code': 'ABC'}, {'other': 'ABC'}, {'x-code': 123}],
        'nullable': ['text', None, 5],
        'nullable_list': ['text', None, 5],
    }.items():
        expected = Draft202012Validator(props[key])
        shown = Draft202012Validator(fields[key])
        for value in values:
            assert shown.is_valid(value) == expected.is_valid(value), (key, value)
    args = {'choice': 'A', 'code': 'A', 'options': {'x-code': 'ABC'}, 'nullable': None, 'nullable_list': None}
    assert model.model_validate(args).model_dump() == args
    assert model.model_fields['nullable'].is_required()

    # CrewAI 1.14 otherwise turns a flat dictionary into a closed, empty object.
    monkeypatch.setattr(crewai_base, '_MAX_TOOL_DETAIL_CHARS', 0)
    _, flat = render()
    assert Draft202012Validator(flat['options']).is_valid(args['options'])
    assert 'exactly one' not in flat['choice'].get('description', '')
