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
A credential type's standard name: its label made a name the name rule keeps (``keyring.standard_name``).

Every character the rule refuses becomes a space, and the result is cleaned as a stored name is, so
``SharePoint (app)`` gives ``SharePoint app``. Every label a node declares gives a name.

A node's default connection name (``keyring.default_connection_name``): the standard name, then the title of
the one credential mode the node takes when it takes exactly one of a type with modes (``Google API key``).
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from ai.credentials import keyring


def _standard_name():
    """The function under test, read so a keyring without it fails on the assertion that it exists."""
    found = getattr(keyring, 'standard_name', None)
    assert callable(found), 'ai.credentials.keyring has no standard_name'
    return found


@pytest.mark.parametrize(
    'label, name',
    [
        ('Anthropic', 'Anthropic'),
        ('Azure Blob', 'Azure Blob'),
        ('SharePoint (app)', 'SharePoint app'),
        ('Microsoft 365 users (app)', 'Microsoft 365 users app'),
        ('Persistent memory (Redis)', 'Persistent memory Redis'),
        ('Z.ai_GLM-4', 'Z.ai_GLM-4'),
        ('Search & crawl / v2', 'Search crawl v2'),
        ('  Qdrant  ', 'Qdrant'),
        ('Café', 'Caf'),
    ],
)
def test_a_label_becomes_a_name_the_name_rule_keeps(label, name):
    standard_name = _standard_name()

    assert standard_name(label) == name
    # Already clean: storing it changes nothing
    assert keyring.clean_name(standard_name(label)) == standard_name(label)


@pytest.mark.parametrize('label', ['()', '', '   ', 'x' * 65, None, 7])
def test_a_label_that_holds_no_name_is_refused(label):
    standard_name = _standard_name()

    with pytest.raises(ValueError):
        standard_name(label)


def test_every_label_a_node_declares_gives_a_name():
    standard_name = _standard_name()
    types = json.loads(Path(__file__).with_name('credential_types.json').read_text(encoding='utf-8'))

    names = {kind: standard_name(resolved['label']) for kind, resolved in types.items()}

    assert names['sharepoint'] == 'SharePoint app'
    assert all(keyring.clean_name(name) == name for name in names.values())


# ==== A node's default connection name ====================================================


def _moded_fields() -> list:
    """A resolved type's fields with a credential mode selector: a sign-in, a key (titled) and a bare mode."""
    return [
        {'name': 'url', 'path': 'url', 'type': 'string'},
        {
            'name': 'credentialMode',
            'path': 'credentialMode',
            'type': 'string',
            'enum': {
                'user': {'title': 'Sign in as a user', 'properties': []},
                'apiKey': {'title': 'API key (Gemini)', 'properties': []},
                'bare': {'properties': []},
            },
        },
    ]


def test_a_node_taking_one_mode_names_its_connection_the_standard_name_then_the_modes_title():
    # The title is made a name as the standard name is: the parentheses become spaces, the run of them one
    assert keyring.default_connection_name('Google', _moded_fields(), ['apiKey']) == 'Google API key Gemini'
    assert keyring.default_connection_name('Microsoft 365', _moded_fields(), ('user',)) == (
        'Microsoft 365 Sign in as a user'
    )
    # A branch without a title: the mode itself
    assert keyring.default_connection_name('Google', _moded_fields(), ['bare']) == 'Google bare'


def test_a_node_taking_only_the_types_default_mode_names_the_bare_standard_name():
    # The bare name is the default mode's: Excel takes a Microsoft 365 sign-in alone, and one sign-in named
    # "Microsoft 365" serves it and the nodes that take every mode
    fields = _moded_fields()
    fields[1]['default'] = 'user'
    assert keyring.default_connection_name('Microsoft 365', fields, ['user']) == 'Microsoft 365'
    # Any other single mode still takes its title
    assert keyring.default_connection_name('Google', fields, ['bare']) == 'Google bare'


@pytest.mark.parametrize('modes', [None, [], ['user', 'apiKey']])
def test_a_node_taking_every_mode_or_several_names_the_bare_standard_name(modes):
    assert keyring.default_connection_name('SharePoint (app)', _moded_fields(), modes) == 'SharePoint app'


def test_a_type_without_modes_names_the_bare_standard_name_whatever_the_node_lists():
    fields = [{'name': 'apikey', 'path': 'apikey', 'type': 'string', 'secret': True}]

    assert keyring.default_connection_name('OpenAI', fields, ['apiKey']) == 'OpenAI'
    assert keyring.default_connection_name('OpenAI', None, ['apiKey']) == 'OpenAI'
    # A mode the type does not have (the server refuses that node at load): the bare name too
    assert keyring.default_connection_name('Google', _moded_fields(), ['serviceAccount']) == 'Google'


def test_a_default_name_the_name_rule_cannot_keep_is_refused():
    with pytest.raises(ValueError):
        keyring.default_connection_name('x' * 60, _moded_fields(), ['user'])
    with pytest.raises(ValueError):
        keyring.default_connection_name('()', _moded_fields(), None)


def test_the_shipped_gemini_and_firestore_nodes_name_their_google_connection_by_their_one_mode():
    """The shipped Google form: Gemini takes its API key mode alone, Firestore its service account mode alone."""
    types = json.loads(Path(__file__).with_name('credential_types.json').read_text(encoding='utf-8'))
    google = types['google']

    assert keyring.default_connection_name(google['label'], google['properties'], ['apiKey']) == 'Google API key'
    assert keyring.default_connection_name(google['label'], google['properties'], ['serviceAccount']) == (
        'Google Service account'
    )
    assert keyring.default_connection_name(google['label'], google['properties'], ['user', 'serviceAccount']) == (
        'Google'
    )
