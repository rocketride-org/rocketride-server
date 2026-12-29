# =============================================================================
# MIT License
# Copyright (c) 2026 Aparavi Software AG
# =============================================================================

"""tool_pipe returning the sub-pipeline's answer: the first answer's text, read as an Answer.

The response node writes each answer whole (its items, stopReason, error,
tokens). The tool returns the text of the first one to the agent; a failed
model call fails the tool call. An older string entry still reads as text.
"""

import importlib

import pytest


def _extract():
    """The node's return-value reader."""
    return importlib.import_module('nodes.tool_pipe.IInstance')._extract_return_value


def test_an_answer_of_items_returns_its_text_only():
    """Text, an image, text: the agent gets the text items joined; the image is not text."""
    result = {
        'answers': [
            {
                'answer': [
                    {'type': 'text', 'value': 'Here is '},
                    {'type': 'image', 'value': {'mimeType': 'image/png', 'path': '.tmp/run-1/chart.png'}},
                    {'type': 'text', 'value': 'the chart.'},
                ],
                'expectJson': False,
                'tokens': None,
                'stopReason': 'end_turn',
            }
        ]
    }

    assert _extract()(result, 'answers') == 'Here is the chart.'


def test_a_json_answer_returns_its_json_text():
    """A JSON answer's text is its JSON, as getText() gives it."""
    result = {'answers': [{'answer': [{'type': 'json', 'value': {'total': 5}}], 'expectJson': True, 'tokens': None}]}

    assert _extract()(result, 'answers') == '{"total": 5}'


def test_a_failed_answer_fails_the_tool_call():
    """An answer with an error has no text: the tool raises with the error's message, never returns ''."""
    result = {
        'answers': [
            {
                'answer': [],
                'expectJson': False,
                'tokens': None,
                'error': {'code': 'provider_error', 'message': 'the model provider call failed (RateLimitError)'},
            }
        ]
    }

    with pytest.raises(RuntimeError, match='RateLimitError'):
        _extract()(result, 'answers')


def test_an_older_engines_string_entry_fails_the_call_and_no_answer_is_empty():
    """An older engine's string entry is not an answer of this release: the tool call fails; no answer at all is ''."""
    with pytest.raises(ValueError, match='not an answer of this release'):
        _extract()({'answers': ['plain']}, 'answers')
    assert _extract()({'answers': []}, 'answers') == ''
