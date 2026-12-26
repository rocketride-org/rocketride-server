# =============================================================================
# MIT License
# Copyright (c) 2026 Aparavi Software AG
#
# Permission is hereby granted, free of charge, to any person obtaining a copy
# of this software and associated documentation files (the "Software"), to deal
# in the Software without restriction, including without limitation the rights
# to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
# copies of the Software, and to permit persons to whom the Software is
# furnished to do so, subject to the following conditions:
#
# The above copyright notice and this permission notice shall be included in
# all copies or substantial portions of the Software.
#
# THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
# IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
# FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
# AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
# LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
# OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
# SOFTWARE.
# =============================================================================

"""
The generate tool every media node offers an agent: its descriptor and its input.

``MediaBase`` declares the tool with ``@tool_function`` as ``generate_media``, one name for every media
node, as every agent node offers ``run_agent``: the agent's host names each tool ``<node id>.<tool>``,
so the node's id tells two media nodes apart, and the description says what this one makes.

- **Input.** A ``description`` and the per-call settings the node's services file lets a model set: each
  ``param`` whose ``tool`` flag is true (the engine gives it the ``param`` flag's value unless the file
  says ``"tool": false``). Each is offered with its type, its words and its bounds.
- **Output.** The Answer's wire form, ``{"answer": [{"type": "image", "value": {"mimeType", "path",
  "url", "urlExpires"}}, ...], ...}``: the shape the agent base registers as produced media. Its
  ``mimeType`` property is what makes the agent ask its model for the list of items (``has_media_tools``).
"""

from __future__ import annotations

import json
from typing import Any, Dict, List, Tuple

#: The tool input's one fixed argument: what to make.
DESCRIPTION_ARG = 'description'

#: The JSON Schema types a per-call setting is offered to a model as.
_JSON_TYPES = ('string', 'integer', 'number', 'boolean', 'array')

#: What each kind's tool makes, for its description.
_PURPOSE = {
    'image': 'Generate an image from a description of it.',
    'audio': 'Generate audio from a description: for a speech model, the words to say and how to say them.',
    'video': 'Generate a short video from a description of it.',
}

#: The tool's output: the Answer's wire form, each item a text or a stored media file. The ``mimeType``
#: property is what the agent base reads as "this tool makes media" (``has_media_tools``).
MEDIA_TOOL_OUTPUT_SCHEMA: Dict[str, Any] = {
    'type': 'object',
    'properties': {
        'answer': {
            'type': 'array',
            'description': "The items made, in order: text, and each media file stored in the caller's .tmp.",
            'items': {
                'type': 'object',
                'properties': {
                    'type': {'type': 'string', 'description': 'text, image, audio or video'},
                    'value': {
                        'description': "A text item's text; a media item's stored file.",
                        'properties': {
                            'mimeType': {'type': 'string'},
                            'path': {'type': 'string', 'description': 'The file, under .tmp: list it to show it.'},
                            'url': {'type': 'string'},
                            'urlExpires': {'type': 'string'},
                        },
                    },
                },
            },
        },
        'stopReason': {'type': 'string'},
        'tokens': {'type': ['object', 'null']},
    },
}


def tool_params(settings: Any) -> List[Dict[str, Any]]:
    """
    The descriptors of the per-call settings a model may set through the tool.

    Args:
        settings: The node's settings view; its ``params`` are the engine's descriptors of its ``param`` leaves.

    Returns:
        Each descriptor whose ``tool`` flag is true, in the services file's order.
    """
    return [param for param in settings.params if param.get('tool') is True]


def tool_description(kind: str) -> str:
    """
    What the tool of a node of this kind does, for the model.

    Args:
        kind: The node's media kind.

    Returns:
        The description ``tool.query`` lists.
    """
    return (
        f'{_PURPOSE[kind]} The {kind} is stored as a file and returned by its path, never as data: list that '
        'path in your answer to give the file to the person, or pass it to a tool that takes a file.'
    )


def tool_input_schema(kind: str, params: List[Dict[str, Any]]) -> Dict[str, Any]:
    """
    The tool's input: the description, then each setting a model may set, with its type, its words and its bounds.

    Args:
        kind: The node's media kind.
        params: The settable settings' descriptors (:func:`tool_params`).

    Returns:
        The JSON Schema of the tool's input.
    """
    properties: Dict[str, Any] = {
        DESCRIPTION_ARG: {'type': 'string', 'description': f'What to make, in words. {_PURPOSE[kind]}'}
    }
    for param in params:
        schema: Dict[str, Any] = {'type': param['type']} if param.get('type') in _JSON_TYPES else {}
        words = [str(param[key]) for key in ('title', 'description') if param.get(key)]
        if words:
            schema['description'] = ': '.join(words)
        for key in ('enum', 'minimum', 'maximum', 'default'):
            if param.get(key) is not None:
                schema[key] = param[key]
        properties[param['field']] = schema
    return {
        'type': 'object',
        'required': [DESCRIPTION_ARG],
        'properties': properties,
        'additionalProperties': False,
    }


def tool_arguments(args: Any, params: List[Dict[str, Any]]) -> Tuple[str, Dict[str, Any]]:
    """
    Read a tool call's input: the description, and the settings it sets, each one a model may set.

    Only which settings are named is checked here; their values are checked by the node's settings view
    when ``mediaAnswer`` lays them over the node's settings.

    Args:
        args: The tool input: an object, or JSON text of one (some hosts hand the input on as text).
        params: The settable settings' descriptors (:func:`tool_params`).

    Returns:
        The description, and the call's settings by name.

    Raises:
        ValueError: The input is not an object, has no description, or sets a setting a model may not set.
    """
    if isinstance(args, str):
        try:
            args = json.loads(args)
        except ValueError:
            args = None
    if not isinstance(args, dict):
        raise ValueError('The media tool takes a JSON object')
    description = args.get(DESCRIPTION_ARG)
    if not isinstance(description, str) or not description.strip():
        raise ValueError(f'The media tool needs "{DESCRIPTION_ARG}": what to make, in words')
    values = {key: value for key, value in args.items() if key != DESCRIPTION_ARG}
    settable = {param['field'] for param in params}
    refused = sorted(set(values) - settable)
    if refused:
        raise ValueError(
            f'The media tool does not take {", ".join(refused)}; it takes {DESCRIPTION_ARG}'
            + (f' and {", ".join(sorted(settable))}' if settable else '')
        )
    return description, values
