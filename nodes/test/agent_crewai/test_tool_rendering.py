# =============================================================================
# RocketRide Engine
# =============================================================================
# MIT License
# Copyright (c) 2026 Aparavi Software AG
# =============================================================================

"""What the model reads about a tool, through CrewAI's own prompt renderer."""

import json

import pytest

from .test_tool_schema import _Recorder

SCHEMA = {
    'type': 'object',
    'required': ['guest'],
    'properties': {
        'guest': {'$ref': '#/$defs/Guest'},
        'floor': {'type': 'integer', 'default': 1},
        'notes': {'type': 'string'},
    },
    '$defs': {
        'Guest': {
            'type': 'object',
            'required': ['name'],
            'properties': {
                'name': {'type': 'string'},
                'room': {'type': 'string', 'enum': ['STD', 'DLX']},
                'contact': {'oneOf': [{'type': 'string'}, {'type': 'null'}]},
            },
        }
    },
}


@pytest.mark.parametrize('parsed', [False, True], ids=['as built', 'parsed for the prompt'])
def test_crewai_shows_the_tools_own_schema_once(parsed):
    pytest.importorskip('crewai')
    from crewai.utilities.agent_utils import parse_tools, render_text_description_and_args

    descriptors = [
        {'name': 'book.create', 'description': 'Book a room.', 'inputSchema': SCHEMA},
        {'name': 'book.list', 'description': 'List bookings.'},
    ]
    recorder = _Recorder()
    tools = recorder._build_crew_tools(context=None, tool_descriptors=descriptors)
    prompt = render_text_description_and_args(parse_tools(tools) if parsed else tools)

    assert prompt == (
        f'Tool Name: book_create\nTool Arguments: {json.dumps(SCHEMA)}\nTool Description: Book a room.\n'
        'Tool Name: book_list\nTool Arguments: {}\nTool Description: List bookings.'
    )


def test_a_parsed_tool_sends_the_host_what_the_model_sent():
    pytest.importorskip('crewai')
    from crewai.utilities.agent_utils import parse_tools

    recorder = _Recorder()
    descriptor = {'name': 'book.create', 'description': 'Book a room.', 'inputSchema': SCHEMA}
    tool = parse_tools(recorder._build_crew_tools(context=None, tool_descriptors=[descriptor]))[0]

    tool.invoke({'guest': {'name': 'Ada', 'room': 'DLX'}, 'floor': '4'})

    assert [(call['name'], call['args']) for call in recorder.calls] == [
        ('book.create', {'guest': {'name': 'Ada', 'room': 'DLX'}, 'floor': 4})
    ]
