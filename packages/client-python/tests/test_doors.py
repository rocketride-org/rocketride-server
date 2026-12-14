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

"""Unit tests for DoorsApi: the ``rrext_doors_probe`` arguments ``probe`` sends and the result it returns, as the TypeScript SDK's."""

import pytest

from rocketride.doors import DoorsApi

#: A graph door's probe: reached, AGE installed, the graph missing.
RESULT = {
    'ok': False,
    'message': 'the graph door of @org: 1 of 3 checks failed',
    'results': [
        {'scope': '@org', 'ok': True, 'message': 'the database was reached'},
        {'scope': '@org', 'ok': True, 'message': 'Apache AGE is installed'},
        {'scope': '@org', 'ok': False, 'message': "AGE graph 'kb' does not exist yet in the tenant database"},
    ],
}


class FakeClient:
    """Async fake whose ``call`` records the command and kwargs and answers a fixed body."""

    def __init__(self, body):
        self.body = body
        self.calls = []

    async def call(self, command, **kwargs):
        """Record the call and return the body."""
        self.calls.append((command, kwargs))
        return self.body


@pytest.mark.asyncio
async def test_probe_sends_the_door_scope_and_graph_and_returns_the_rows():
    fake = FakeClient(RESULT)
    assert await DoorsApi(fake).probe('graph', '@org', graph='kb') == RESULT
    assert fake.calls == [('rrext_doors_probe', {'door': 'graph', 'scope': '@org', 'graph': 'kb'})]


@pytest.mark.asyncio
async def test_probe_without_a_scope_or_graph_leaves_both_out_so_the_servers_default_applies():
    fake = FakeClient(
        {'ok': True, 'results': [{'scope': '@org', 'ok': True, 'message': 'reached (postgres): SELECT 1 answered'}]}
    )
    await DoorsApi(fake).probe('database')
    await DoorsApi(fake).probe('vector', None)
    assert fake.calls == [
        ('rrext_doors_probe', {'door': 'database'}),
        ('rrext_doors_probe', {'door': 'vector'}),
    ]


@pytest.mark.asyncio
async def test_probe_sends_an_empty_scope_as_given_the_callers_own_database():
    fake = FakeClient({'ok': True, 'results': []})
    await DoorsApi(fake).probe('vector', '')
    assert fake.calls == [('rrext_doors_probe', {'door': 'vector', 'scope': ''})]


@pytest.mark.asyncio
async def test_probe_returns_a_server_with_no_doors_as_unavailable():
    fake = FakeClient({'ok': False, 'available': False, 'message': 'this server runs no doors listener'})
    assert (await DoorsApi(fake).probe('database'))['available'] is False
