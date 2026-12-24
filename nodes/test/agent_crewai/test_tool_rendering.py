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
    assert 'including arrays' in shown['properties']['extra']['description']
    assert json.dumps([{'type': 'object'}]) in shown['properties']['choice']['description']
    assert 'room' not in blocks[-1]['properties']['guest'].get('properties', {})
