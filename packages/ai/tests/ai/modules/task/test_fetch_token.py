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

"""A binding's fetch token proves a credential fetch comes from the binding it names (credential call, §4.0)."""

import re

import pytest

from ai.modules.task import fetch_token
from ai.modules.task.fetch_token import FETCH_TOKEN_KEY, binding_token, token_matches


def test_a_binding_token_is_opaque_url_safe_text_of_fixed_length():
    token = binding_token('3f9c2a1e-correlation')

    assert re.fullmatch(r'[A-Za-z0-9_-]{43}', token), token
    assert '3f9c2a1e' not in token
    assert FETCH_TOKEN_KEY == 'fetchToken'


def test_each_binding_has_its_own_token_and_the_same_binding_always_the_same():
    assert binding_token('binding-a') == binding_token('binding-a')
    assert binding_token('binding-a') != binding_token('binding-b')


def test_only_the_bindings_own_token_matches():
    """Another binding's token, a guess, or a token for the right binding from another process's key: no match."""
    mine, theirs = binding_token('binding-a'), binding_token('binding-b')

    assert token_matches('binding-a', mine)
    assert not token_matches('binding-a', theirs)
    assert not token_matches('binding-b', mine)
    assert not token_matches('binding-a', mine[:-1] + ('A' if mine[-1] != 'A' else 'B'))


@pytest.mark.parametrize(
    ('correlation_id', 'token'),
    [
        ('', 'x'),
        ('binding-a', ''),
        (None, 'x'),
        ('binding-a', None),
        (42, 'x'),
        ('binding-a', b'bytes'),
        ('binding-a', ['list']),
    ],
)
def test_a_missing_or_malformed_token_is_no_match(correlation_id, token):
    """A missing or malformed token is refused exactly as a wrong one is, never raised."""
    assert token_matches(correlation_id, token) is False


def test_another_process_key_makes_different_tokens(monkeypatch):
    """The key is this process's own: tokens minted under another key never match here."""
    here = binding_token('binding-a')
    monkeypatch.setattr(fetch_token, '_KEY', b'\x00' * 32)

    assert binding_token('binding-a') != here
    assert not token_matches('binding-a', here)
