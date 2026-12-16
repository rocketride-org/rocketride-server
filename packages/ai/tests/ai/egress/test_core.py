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

"""
Unit tests for ai.egress.core: the proxy's own thread, loop, pool and listeners.

These tests open real sockets on 127.0.0.1 with ports the system picks.
"""

from __future__ import annotations

import threading

import pytest

from ai.egress.core import ProxyCore, ProxyCoreError


@pytest.fixture
def core():
    proxy = ProxyCore(workers=4, name='egress-test')
    proxy.start()
    try:
        yield proxy
    finally:
        proxy.stop()


def test_the_loop_runs_on_a_thread_of_its_own(core):
    async def where():
        return threading.current_thread().name

    assert core.call(where(), 5) == 'egress-test-loop'
    assert threading.current_thread().name != 'egress-test-loop'


def test_blocking_calls_run_on_the_worker_pool(core):
    async def run():
        return await core.run_blocking(lambda: threading.current_thread().name)

    assert core.call(run(), 5).startswith('egress-test-worker')


def test_start_twice_is_refused_and_stop_twice_is_safe():
    proxy = ProxyCore(workers=1)
    proxy.start()
    with pytest.raises(ProxyCoreError):
        proxy.start()
    proxy.stop()
    proxy.stop()
    with pytest.raises(ProxyCoreError):
        _ = proxy.loop
