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
A field's ``reserved`` declaration (rocketlib.reserved_problems): the values it may not take, in its own sentence.

It is not part of resolving a config, so ``resolveConfig`` passes a reserved value; the rule is applied where a node
is about to be called.
"""

import pytest

from rocketlib import reserved_problems, resolveConfig

RULE = {
    'values': ['metadata', 'status', 'tokens'],
    'message': 'Result key {keys} is reserved: the result already holds {reserved}. Choose another key.',
}

#: A response-like node: a top-level result key, and an array of lanes each with its own result key
RESULTS = {
    'properties': [
        {'name': 'laneName', 'path': 'laneName', 'type': 'string', 'reserved': RULE},
        {
            'name': 'lanes',
            'path': 'lanes',
            'type': 'array',
            'default': [],
            'item': {
                'name': 'lane',
                'properties': [
                    {'name': 'laneId', 'path': 'lanes[].laneId', 'type': 'string'},
                    {'name': 'laneName', 'path': 'lanes[].laneName', 'type': 'string', 'reserved': RULE},
                ],
            },
        },
    ]
}


#: The same node with its lanes as a mapping (``itemKey``): one entry per laneId, the last complete one counts
KEYED = {'properties': [RESULTS['properties'][0], {**RESULTS['properties'][1], 'itemKey': 'laneId'}]}

SENTENCE = "Result key 'metadata' is reserved: the result already holds metadata, status, tokens. Choose another key."


@pytest.mark.parametrize(
    'lanes, problems',
    [
        # A lane listed twice: the last complete entry is the one the node uses
        ([{'laneId': 'text', 'laneName': 'metadata'}, {'laneId': 'text', 'laneName': 'answer'}], []),
        ([{'laneId': 'text', 'laneName': 'answer'}, {'laneId': 'text', 'laneName': 'metadata'}], [SENTENCE]),
        # An entry naming no lane is never used
        ([{'laneName': 'metadata'}, {'laneId': 'text', 'laneName': 'answer'}], []),
        # An incomplete later entry does not replace the earlier one the node still uses
        ([{'laneId': 'text', 'laneName': 'metadata'}, {'laneId': 'text', 'laneName': ''}], [SENTENCE]),
        # Different lanes are each used
        ([{'laneId': 'json', 'laneName': 'metadata'}, {'laneId': 'text', 'laneName': 'answer'}], [SENTENCE]),
    ],
    ids=['earlier-replaced', 'last-reserved', 'no-lane-unused', 'incomplete-keeps-earlier', 'two-lanes'],
)
def test_a_keyed_array_is_judged_by_the_entries_the_node_uses(lanes, problems):
    # Failing first (earlier-replaced, no-lane-unused): every element was judged, so an entry the node never uses
    # refused a config whose lanes are all ordinary keys
    assert reserved_problems(resolveConfig(KEYED, {'lanes': lanes})) == problems


def test_an_array_without_a_key_still_judges_every_element():
    view = resolveConfig(
        RESULTS, {'lanes': [{'laneId': 'text', 'laneName': 'metadata'}, {'laneId': 'text', 'laneName': 'answer'}]}
    )

    assert reserved_problems(view) == [SENTENCE]


def test_a_reserved_value_resolves_and_is_named_in_the_declarations_sentence():
    view = resolveConfig(RESULTS, {'laneName': 'metadata'})

    assert reserved_problems(view) == [
        "Result key 'metadata' is reserved: the result already holds metadata, status, tokens. Choose another key."
    ]


def test_the_same_declaration_on_a_field_and_inside_array_items_is_answered_in_one_sentence():
    view = resolveConfig(
        RESULTS,
        {
            'laneName': 'status',
            'lanes': [{'laneId': 'text', 'laneName': 'metadata'}, {'laneId': 'json', 'laneName': 'status'}],
        },
    )

    assert reserved_problems(view) == [
        "Result key 'metadata', 'status' is reserved: the result already holds metadata, status, tokens. "
        'Choose another key.'
    ]


def test_values_the_declaration_does_not_list_pass():
    view = resolveConfig(RESULTS, {'laneName': 'answers', 'lanes': [{'laneId': 'text', 'laneName': 'my_text'}]})

    assert reserved_problems(view) == []


def test_a_declaration_without_values_or_a_sentence_holds_nothing():
    schema = {
        'properties': [
            {'name': 'key', 'path': 'key', 'type': 'string', 'reserved': {'values': ['x']}},
            {'name': 'other', 'path': 'other', 'type': 'string', 'reserved': {'message': 'no {keys}'}},
        ]
    }

    assert reserved_problems(resolveConfig(schema, {'key': 'x', 'other': 'x'})) == []


class _TupleLanes:
    """A resolved view whose array value is a tuple: the same descriptors, ``lanes`` given as a tuple of items."""

    def __init__(self, lanes):
        self._view = resolveConfig(RESULTS, {})
        self._lanes = lanes

    def to_dict(self):
        return {**self._view.to_dict(), 'lanes': self._lanes}

    def descriptor_of(self, key):
        return self._view.descriptor_of(key)


def test_an_array_given_as_a_tuple_has_its_items_checked():
    # Failing first: the array guard took a list only, so the items of a tuple array were never read
    view = _TupleLanes(({'laneId': 'text', 'laneName': 'metadata'},))

    assert reserved_problems(view) == [
        "Result key 'metadata' is reserved: the result already holds metadata, status, tokens. Choose another key."
    ]
