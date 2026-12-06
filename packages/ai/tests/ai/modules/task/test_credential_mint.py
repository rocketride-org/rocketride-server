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

"""The credential fetch's own token flows: never the proxy's instances, one mint per key, forgotten on a row change."""

import asyncio
import json
import threading

import pytest

from ai.egress.flows._cached import CachedTokenFlow
from ai.egress.identity import Grant
from ai.modules.task import credential_mint


class _CountingFlow(CachedTokenFlow):
    """A client-credentials-like flow whose token exchange is counted and slow, so concurrent mints overlap."""

    name = 'test-counting'
    required = frozenset({'clientSecret'})
    secret = frozenset({'clientSecret'})
    provides = frozenset({'accessToken'})

    def __init__(self, name=None):
        super().__init__()
        self.exchanges = 0

    def _credentials(self, grant):
        return (grant.row_id, 'test'), grant.secrets.get('clientSecret')

    async def _exchange(self, provider, material, client):
        self.exchanges += 1
        await asyncio.sleep(0.05)
        body = {'access_token': f'token-{self.exchanges}', 'expires_in': 3600, 'token_type': 'Bearer'}
        return 200, json.dumps(body).encode()


def _grant(row_id='row-1'):
    return Grant(
        '=control/c', 'node_1', 'testing', '', {'clientSecret': 'client-secret-value'}, (), {}, (), row_id=row_id
    )


@pytest.fixture(autouse=True)
def _clean():
    yield
    credential_mint._flows.clear()
    credential_mint._flow_loops.clear()


@pytest.mark.asyncio
async def test_the_handler_gets_its_own_instance_never_the_proxys():
    proxys = _CountingFlow()

    own = credential_mint.handler_flow(proxys)

    assert own is not proxys and type(own) is type(proxys) and own.name == proxys.name
    assert credential_mint.handler_flow(proxys) is own, 'one instance per flow and loop'


@pytest.mark.asyncio
async def test_concurrent_fetches_mint_once_on_the_handlers_flow():
    own = credential_mint.handler_flow(_CountingFlow())

    answers = await asyncio.gather(*(own.fields(_grant(), None) for _ in range(5)))

    assert own.exchanges == 1
    assert {answer['accessToken'] for answer in answers} == {'token-1'}


@pytest.mark.asyncio
async def test_a_row_forget_from_another_thread_reaches_the_handlers_flow():
    own = credential_mint.handler_flow(_CountingFlow())
    await own.fields(_grant(), None)

    # The keyring command's worker thread, or the server bus's
    thread = threading.Thread(target=credential_mint.forget_row, args=('row-1',))
    thread.start()
    thread.join()
    await asyncio.sleep(0)  # the forget runs on the flow's loop

    answer = await own.fields(_grant(), None)
    assert own.exchanges == 2 and answer['accessToken'] == 'token-2'
