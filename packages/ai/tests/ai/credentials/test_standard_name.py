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
