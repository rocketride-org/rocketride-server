# =============================================================================
# MIT License
# Copyright (c) 2024 RocketRide Inc.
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

"""Unit tests for ai.egress.identity: the cache in front of the proxy's two questions."""

from __future__ import annotations


import pytest

from ai.egress.identity import Grant

CONTROL = '0123456789abcdef0123456789abcdef'
GRANT = Grant(f'=control/{CONTROL}', 'work', 'openai', 'https://api.openai.com', {'apikey': 'sk-real'})


def test_a_grant_from_no_row_carries_an_empty_row_id():
    assert GRANT.row_id == ''


def test_a_grant_never_prints_its_secret():
    assert 'sk-real' not in repr(GRANT)


def test_a_grants_fields_are_frozen_and_a_secret_field_wins_over_a_plain_one():
    secrets, fields = {'apikey': 'sk-real'}, {'apikey': 'plain', 'project': 'p7'}
    grant = Grant('=control/x', 'work', 'openai', 'https://api.openai.com', secrets, ('read',), fields, ('docs',))
    secrets['apikey'] = 'changed'
    assert (grant.value('apikey'), grant.value('project'), grant.value('nothing')) == ('sk-real', 'p7', None)
    with pytest.raises(TypeError):
        grant.secrets['apikey'] = 'x'
    assert grant.targets == ('docs',) and 'sk-real' not in repr(grant)


def test_a_grant_takes_its_secrets_as_fields_never_a_bare_key():
    with pytest.raises(ValueError):
        Grant('=control/x', 'work', 'openai', 'https://api.openai.com', 'sk-real')
