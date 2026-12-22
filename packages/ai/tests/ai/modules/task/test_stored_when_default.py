# =============================================================================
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
A ``when`` key read from a config that does not resolve takes the default the resolver takes.

A declared default that is a deprecated choice is never the default: the first
choice that is not deprecated takes its place (``rocketlib.config.default_of``).
A config the resolver refuses (here, one holding an unknown key) is read as
stored, each key's default taken from the schema, by the same rule, so the two
readings of one ``when`` agree.
"""

from __future__ import annotations

from typing import Any, Dict

from ai.modules.task.task_credentials import _stored_when_values, when_holds

#: A mode selector whose declared default is its deprecated branch, and a list setting likewise
SCHEMA: Dict[str, Any] = {
    'properties': [
        {
            'name': 'auth',
            'path': 'auth',
            'type': 'string',
            'title': 'Sign in with',
            'default': 'legacy',
            'enum': {
                'legacy': {
                    'title': 'Legacy key',
                    'deprecated': True,
                    'properties': [{'name': 'kind', 'path': 'legacy.kind', 'type': 'constant', 'default': 1}],
                },
                'account': {
                    'title': 'Account',
                    'properties': [{'name': 'kind', 'path': 'account.kind', 'type': 'constant', 'default': 2}],
                },
            },
        },
        {
            'name': 'region',
            'path': 'region',
            'type': 'string',
            'title': 'Region',
            'default': 'eu-old',
            'enum': [['eu-old', 'EU (old)', {'deprecated': True}], ['eu', 'EU'], ['us', 'US']],
        },
    ],
    'params': [],
    'capabilities': 0,
}

#: A config the resolver refuses: it holds a key the schema does not declare
UNRESOLVED = {'bogus': 1}

WHEN = (('auth', ('account',)), ('region', ('eu',)))


def test_an_unresolved_config_takes_the_first_choice_that_is_not_deprecated():
    assert _stored_when_values(WHEN, 'x', UNRESOLVED, SCHEMA) == {'auth': 'account', 'region': 'eu'}


def test_the_when_holds_alike_resolved_and_unresolved():
    assert when_holds(WHEN, 'x', {}, SCHEMA) is True
    assert when_holds(WHEN, 'x', UNRESOLVED, SCHEMA) is True


def test_a_stored_deprecated_choice_is_read_as_stored():
    stored = {**UNRESOLVED, 'auth': 'legacy', 'region': 'eu-old'}
    assert _stored_when_values(WHEN, 'x', stored, SCHEMA) == {'auth': 'legacy', 'region': 'eu-old'}
    assert when_holds(WHEN, 'x', stored, SCHEMA) is False
