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
Tests of ai.egress.service: the service the server runs its doors on.

Given the server's engines it runs the doors, and none without them; starting
them raises the soft open-file limit to the hard one first, where there is
one. An engine's end closes its door handles and no other engine's.
"""

from __future__ import annotations

import asyncio
import re
import sys
import types

import pytest

from ai.egress.core import ProxyCoreError
from ai.egress.service import EgressService, _raise_open_files


@pytest.fixture
def service():
    """A started service, stopped after the test."""
    started = EgressService(workers=1)
    started.start()
    yield started
    started.stop()


def test_stop_is_safe_before_start_and_twice():
    service = EgressService(workers=1)
    service.stop()
    service.start()
    service.stop()
    service.stop()


def test_an_operator_ca_file_that_does_not_load_refuses_the_start_and_unset_the_service_starts(monkeypatch, tmp_path):
    from ai.common.utils.outbound import CA_FILE_VARIABLE, PROXY_VARIABLE
    from ai.egress.trust import OperatorBundleError

    # A developer's own outbound setting is not this test's
    monkeypatch.delenv(PROXY_VARIABLE, raising=False)
    # A file the setting cannot use: the start is refused, nothing started
    monkeypatch.setenv(CA_FILE_VARIABLE, str(tmp_path / 'missing.pem'))
    refused = EgressService(workers=1)
    with pytest.raises(OperatorBundleError, match='the server does not start'):
        refused.start()
    refused.stop()

    # Unset: the service starts
    monkeypatch.delenv(CA_FILE_VARIABLE)
    started = EgressService(workers=1)
    started.start()
    try:
        assert started.running
    finally:
        started.stop()


def test_a_second_start_is_refused(service):
    with pytest.raises(ProxyCoreError):
        service.start()


@pytest.mark.parametrize('hosted', [False, True])
def test_the_doors_are_told_whether_the_server_is_hosted_and_fail_closed_once_stopped(hosted):
    # The doors' TLS rule: a process setting must fail closed. The service with doors says it at its
    # start, False on a server of one's own (explicitly, the only lenient value) and True on the hosted one; its
    # stop unsays it, so a connection opened after takes the hosted rule, as one opened before anything said it does
    from ai.egress.doors import backend as doors_backend

    doors_backend.set_hosted(None)
    assert doors_backend.hosted_rule() is True, 'never said: the hosted rule'
    service = EgressService(workers=1, hosted=hosted, engine_of=lambda engine: None)

    async def run():
        # Started from the server's loop, as the server starts it: the doors decide there
        service.start()
        try:
            assert doors_backend._HOSTED is hosted
            assert doors_backend.hosted_rule() is hosted
        finally:
            service.stop()

    asyncio.run(run())
    assert doors_backend._HOSTED is None and doors_backend.hosted_rule() is True


def test_the_doors_do_not_open_when_the_service_is_started_from_no_loop():
    # The doors decide on bindings and ask the account on the server's loop; started from none, they would decide on
    # the proxy's thread, so the start is refused, nothing is said about hosting, and nothing is left running
    from ai.egress.doors import backend as doors_backend
    from ai.egress.service import DOORS_NEED_THE_SERVER_LOOP

    doors_backend.set_hosted(None)
    service = EgressService(workers=1, hosted=False, engine_of=lambda engine: None)
    with pytest.raises(ProxyCoreError, match=re.escape(DOORS_NEED_THE_SERVER_LOOP)):
        service.start()
    assert doors_backend._HOSTED is None and doors_backend.hosted_rule() is True
    service.stop()


# ==== The open-file limit the doors need ==============================================

#: The fake resource module's unlimited value, as POSIX spells it.
_INFINITY = -1


def _fake_resource(monkeypatch, soft, hard, fail=None):
    """
    Put a fake ``resource`` module in place of the real one, so the limit is tested on every platform.

    Args:
        monkeypatch: The test's monkeypatch.
        soft: The soft open-file limit getrlimit reports.
        hard: The hard one.
        fail: An exception setrlimit raises, or None to take the limit.

    Returns:
        The list each getrlimit and setrlimit call is appended to.
    """
    calls = []
    fake = types.ModuleType('resource')
    fake.RLIMIT_NOFILE = 7
    fake.RLIM_INFINITY = _INFINITY

    def getrlimit(which):
        calls.append(('getrlimit', which))
        return soft, hard

    def setrlimit(which, limits):
        calls.append(('setrlimit', which, limits))
        if fail is not None:
            raise fail

    fake.getrlimit = getrlimit
    fake.setrlimit = setrlimit
    monkeypatch.setitem(sys.modules, 'resource', fake)
    return calls


def _start_with_doors(service, check=None):
    """Start a service that names its engines from a running loop, as the server does, run ``check``, and stop it."""

    async def run():
        service.start()
        try:
            if check is not None:
                check()
        finally:
            service.stop()

    asyncio.run(run())


def test_a_service_that_opens_no_doors_leaves_the_open_file_limit_alone(monkeypatch):
    calls = _fake_resource(monkeypatch, 1024, 65536)
    service = EgressService(workers=1)
    service.start()
    service.stop()
    assert calls == []


def test_an_unlimited_hard_open_file_limit_raises_the_soft_one_to_a_large_finite_one(monkeypatch):
    # setrlimit does not take an unlimited soft limit everywhere (macOS): the soft one goes to 2**20
    calls = _fake_resource(monkeypatch, 1024, _INFINITY)
    _raise_open_files()
    assert calls == [('getrlimit', 7), ('setrlimit', 7, (1 << 20, _INFINITY))]


@pytest.mark.parametrize('soft, hard', [(_INFINITY, _INFINITY), (65536, 65536), (2 << 20, _INFINITY)])
def test_a_soft_open_file_limit_already_unlimited_or_at_its_target_is_left_as_it_is(monkeypatch, soft, hard):
    calls = _fake_resource(monkeypatch, soft, hard)
    _raise_open_files()
    assert calls == [('getrlimit', 7)]


def test_starting_the_doors_raises_the_soft_open_file_limit_to_the_hard_one(monkeypatch):
    # Each door handle holds a backend connection in the server's process: 1024 is met by about ten busy engines
    calls = _fake_resource(monkeypatch, 1024, 65536)
    service = EgressService(workers=1, engine_of=lambda engine: None)
    running = []
    _start_with_doors(service, lambda: running.append(service._doors is not None))
    assert running == [True]
    assert calls == [('getrlimit', 7), ('setrlimit', 7, (65536, 65536))]


@pytest.mark.parametrize('fail', [ValueError('not permitted'), OSError('not permitted')])
def test_an_open_file_limit_that_cannot_be_raised_is_left_and_the_doors_still_run(monkeypatch, fail):
    calls = _fake_resource(monkeypatch, 1024, 65536, fail=fail)
    service = EgressService(workers=1, engine_of=lambda engine: None)
    running = []
    _start_with_doors(service, lambda: running.append(service._doors is not None))
    assert running == [True]
    assert calls == [('getrlimit', 7), ('setrlimit', 7, (65536, 65536))]


def test_without_a_resource_module_the_open_file_limit_is_a_no_op_and_the_doors_run(monkeypatch):
    # Windows has no resource module, and no soft open-file limit to raise: a None entry makes the import fail
    monkeypatch.setitem(sys.modules, 'resource', None)
    _raise_open_files()
    service = EgressService(workers=1, engine_of=lambda engine: None)
    running = []
    _start_with_doors(service, lambda: running.append(service._doors is not None))
    assert running == [True]


# ==== An engine's end ===================================================================


def test_ending_an_engine_posts_its_doors_end_to_the_cores_loop_and_nothing_once_stopped():
    # Pins end_engine's link to the doors: their end_engine_now runs once, with the engine's id, on the core's loop
    # (posted there with call_soon). Once the service has stopped an end raises nothing and posts nothing
    service = EgressService(workers=1, engine_of=lambda engine: None)
    ended, on_loop = [], []

    def record(engine_id):
        ended.append(engine_id)
        on_loop.append(asyncio.get_running_loop())

    async def flushed():
        return None

    async def run():
        # Started from the server's loop, as the server starts it: the doors decide there
        service.start()
        try:
            core, doors = service._core, service._doors
            doors.end_engine_now = record
            service.end_engine('e-x')
            # The core's loop runs its callbacks in the order they were posted: once a call posted after the
            # end's has run, the end's has too
            core.call(flushed(), 10)
            assert ended == ['e-x'] and on_loop == [core.loop]
        finally:
            service.stop()

        # Stopped: no core and no doors, so nothing is posted and nothing raised
        service.end_engine('e-late')
        assert ended == ['e-x']

    asyncio.run(run())


def test_ending_an_engine_closes_its_open_door_handle_and_leaves_another_engines_open(monkeypatch, tmp_path):
    # Pins the same link with real handles: an ended engine's door handle is closed and leaves the registry, and
    # another engine's handle stays open and still answers. The doors are the real DoorsService the real start builds
    # (its engines and server loop); only what lies past them (the account, the target map, the backends) is the
    # doors tests' fakes, wired as their Rig wires them. Each handle opens through the in-process entry point the
    # start installs (doors.service.answer), the one the data channel's gw command answers through
    from ai.egress.doors import service as doors_service
    from ai.egress.doors.service import KIND_HANDLE_GONE, DoorsService
    from ai.egress.doors.targets import TargetResolver
    from ai.egress.identity import EngineRef
    from tests.ai.egress.doors.test_service import ALICE, FakeAccount, FakeBackend, FakeEngine, _control

    made, built = [], []

    def backend(target):
        return FakeBackend(target, made)

    def doors_wired_like_the_rig(**options):
        doors = DoorsService(
            account=FakeAccount(),
            resolver=TargetResolver(environ={}, root=lambda: tmp_path),
            backends={'database': backend, 'vector': backend, 'graph': backend},
            **options,
        )
        built.append(doors)
        return doors

    monkeypatch.setattr('ai.egress.service.DoorsService', doors_wired_like_the_rig)
    engines = {'e-x': FakeEngine(), 'e-y': FakeEngine()}
    for engine in engines.values():
        engine.admit('c1', _control(), ALICE)
    service = EgressService(workers=1, engine_of=engines.get)

    async def ask(engine_id, command, arguments):
        body, _ = await doors_service.answer(EngineRef(engine_id), command, arguments)
        return body

    async def run():
        # Started from the server's loop, as the server starts it: the doors decide there
        service.start()
        try:
            (doors,) = built
            opening = {'correlationId': 'c1', 'door': 'database', 'scope': '', 'instance': 'i1'}
            mine = (await ask('e-x', 'gw.open', opening))['handle']
            theirs = (await ask('e-y', 'gw.open', opening))['handle']
            gone, kept = made
            assert doors.open_handles('e-x') == doors.open_handles('e-y') == 1

            service.end_engine('e-x')

            async def closed():
                # The end ran before this (the core's loop runs its callbacks in the order they were posted) and
                # started each handle's close as a task: those, to their ends
                await asyncio.gather(*list(doors._closing))

            service._core.call(closed(), 10)
            assert gone.closed and doors.open_handles('e-x') == 0 and mine not in doors._handles
            assert not kept.closed and doors.open_handles('e-y') == 1 and theirs in doors._handles
            # The ended engine's handle is gone to it; the other's still runs its operation
            body = await ask('e-x', 'gw.db.execute', {'correlationId': 'c1', 'handle': mine})
            assert body['error']['kind'] == KIND_HANDLE_GONE
            body = await ask('e-y', 'gw.db.execute', {'correlationId': 'c1', 'handle': theirs})
            assert 'error' not in body and [op for op, _, _ in kept.calls] == ['execute']
        finally:
            service.stop()

    asyncio.run(run())
