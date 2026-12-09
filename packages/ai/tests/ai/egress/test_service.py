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
Tests of ai.egress.service: the engine-token service the server runs.

It mints each engine launch's token, writes the task file's ``egress``
section that carries it, and refuses a revoked token. Given the server's
engines it opens the doors listener (R7), and none without them; opening
it raises the soft open-file limit to the hard one first, where there is one.
"""

from __future__ import annotations

import asyncio
import json
import re
import sys
import types

import pytest

from ai.egress.client import ProxyEndpoints
from ai.egress.core import ProxyCore, ProxyCoreError
from ai.egress.identity import IdentityError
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


def test_an_operator_bundle_that_does_not_load_refuses_the_start_and_one_that_does_is_the_gates(monkeypatch, tmp_path):
    from ai.egress.doors import pg_gate
    from ai.egress.trust import LEGACY_BUNDLES, OPERATOR_BUNDLE, OperatorBundleError

    monkeypatch.setattr(pg_gate, '_ROOTS', None)
    # A developer's own CA settings (AWS_CA_BUNDLE, SSL_CERT_FILE, ...) are not this test's
    for name in LEGACY_BUNDLES:
        monkeypatch.delenv(name, raising=False)
    # A path that does not load: the start is refused, nothing started
    monkeypatch.setenv(OPERATOR_BUNDLE, str(tmp_path / 'missing.pem'))
    refused = EgressService(workers=1)
    with pytest.raises(OperatorBundleError, match='the server does not start'):
        refused.start()
    refused.stop()

    # Unset: the service starts, and the gate trusts the system's roots alone
    monkeypatch.delenv(OPERATOR_BUNDLE)
    started = EgressService(workers=1)
    started.start()
    try:
        assert pg_gate._ROOTS is not None and pg_gate._ROOTS.files == ()
    finally:
        started.stop()


def test_a_second_start_is_refused(service):
    with pytest.raises(ProxyCoreError):
        service.start()


def test_a_stopped_service_has_no_ports():
    with pytest.raises(ProxyCoreError):
        EgressService(workers=1).ports


@pytest.mark.parametrize('host', ['192.168.1.5', '10.0.0.1', 'proxy.example', '2001:db8::1'])
def test_a_bind_address_engines_could_not_be_recognised_from_is_refused(host):
    with pytest.raises(ValueError):
        EgressService(host=host)


@pytest.mark.parametrize(
    'host, engine_host',
    [('127.0.0.1', '127.0.0.1'), ('::1', '::1'), ('localhost', 'localhost'), ('0.0.0.0', '127.0.0.1'), ('::0', '::1')],
)
def test_a_wildcard_is_reached_at_loopback_whatever_its_spelling(host, engine_host):
    assert EgressService(host=host)._engine_host == engine_host


@pytest.mark.parametrize('name', ['http', 'connect', 'grpc', 'postgres', 'redis'])
def test_a_port_for_a_listener_the_service_does_not_open_is_warned_of_and_left_out(name, monkeypatch):
    # An install that still maps a proxy listener keeps starting: the mapping is ignored, with a warning
    said = []
    monkeypatch.setattr('ai.egress.service.warning', said.append)
    assert EgressService(ports={name: 7481})._configured == {'doors': 0}
    assert len(said) == 1 and name in said[0]


def test_a_port_for_the_doors_listener_is_kept():
    assert EgressService(ports={'doors': 7481})._configured == {'doors': 7481}


def test_the_task_file_block_round_trips(service):
    token = service.register_engine('e-block')
    block = json.loads(json.dumps(service.task_file_block(token)))
    assert set(block) == {'runtime', 'host', 'ports', 'token'}
    endpoints = ProxyEndpoints.from_task_file(block)
    assert (endpoints.runtime, endpoints.host, endpoints.token, endpoints.ca) == ('spawn', '127.0.0.1', token, None)
    assert dict(endpoints.ports) == service.ports == {}


def test_the_doors_listener_opens_when_the_server_names_its_engines_and_the_task_file_names_its_port():
    # Started from the server's loop, as the server starts it: the doors decide there
    service = EgressService(workers=1, engine_of=lambda engine: None)

    async def run():
        service.start()
        try:
            token = service.register_engine('e-doors')
            block = service.task_file_block(token)
            assert set(service.ports) == {'doors'} and service.ports['doors'] > 0
            assert block['ports'] == service.ports
            # A revoked engine's handles close on the proxy's loop; with none open, nothing is left to close
            service.revoke_engine('e-doors')
        finally:
            service.stop()

    asyncio.run(run())


def test_revoking_an_engine_posts_its_doors_end_to_the_proxys_loop_and_nothing_once_stopped():
    # Pins revoke_engine's hand-written link to the doors: the token is refused, and the doors' end_engine_now runs
    # once, with the engine's id, on the proxy's loop (posted there with call_soon). Once the service has stopped a
    # revoke raises nothing and posts nothing, and still refuses the token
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
            token = service.register_engine('e-x')
            service.revoke_engine('e-x')
            # The proxy's loop runs its callbacks in the order they were posted: once a call posted after the
            # revoke's has run, the revoke's has too
            core.call(flushed(), 10)
            assert ended == ['e-x'] and on_loop == [core.loop]
            with pytest.raises(IdentityError) as refused:
                await service._tasks.engine_for(token, '127.0.0.1')
            assert refused.value.status == 401
        finally:
            service.stop()

        # Stopped: no core and no doors, so nothing is posted and nothing raised; the token is refused all the same
        token = service.register_engine('e-late')
        service.revoke_engine('e-late')
        assert ended == ['e-x']
        with pytest.raises(IdentityError):
            await service._tasks.engine_for(token, '127.0.0.1')

    asyncio.run(run())


def test_revoking_an_engine_ends_its_open_door_handle_and_leaves_another_engines_open(monkeypatch, tmp_path):
    # Pins the same link with real handles: a revoked engine's door handle is closed and leaves the registry, and
    # another engine's handle stays open and still answers. The doors are the real DoorsService the real start builds
    # (its identity, engines and server loop); only what lies past them (the account, the target map, the backends)
    # is the doors tests' fakes, wired as their Rig wires them. Each handle opens through the in-process entry point
    # the start installs (doors.service.answer): run on the proxy's loop, decided on the server's, as the listener's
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

            service.revoke_engine('e-x')

            async def closed():
                # The end ran before this (the proxy's loop runs its callbacks in the order they were posted) and
                # started each handle's close as a task: those, to their ends
                await asyncio.gather(*list(doors._shutters))

            service._core.call(closed(), 10)
            assert gone.closed and doors.open_handles('e-x') == 0 and mine not in doors._handles
            assert not kept.closed and doors.open_handles('e-y') == 1 and theirs in doors._handles
            # The revoked engine's handle is gone to it; the other's still runs its operation
            body = await ask('e-x', 'gw.db.execute', {'correlationId': 'c1', 'handle': mine})
            assert body['error']['kind'] == KIND_HANDLE_GONE
            body = await ask('e-y', 'gw.db.execute', {'correlationId': 'c1', 'handle': theirs})
            assert 'error' not in body and [op for op, _, _ in kept.calls] == ['execute']
        finally:
            service.stop()

    asyncio.run(run())


@pytest.mark.parametrize('hosted', [False, True])
def test_the_doors_gates_are_told_whether_the_server_is_hosted_and_fail_closed_once_stopped(hosted):
    # The gate's TLS rule: a process setting must fail closed. The service with doors says it at its
    # start, False on a server of one's own (explicitly, the only lenient value) and True on the hosted one; its
    # stop unsays it, so a gate opened after takes the hosted rule, as one opened before anything said it does
    from ai.egress.doors import pg_gate

    pg_gate.set_hosted(None)
    assert pg_gate.hosted_rule() is True, 'never said: the hosted rule'
    service = EgressService(workers=1, hosted=hosted, engine_of=lambda engine: None)

    async def run():
        # Started from the server's loop, as the server starts it: the doors decide there
        service.start()
        try:
            assert pg_gate._HOSTED is hosted
            assert pg_gate.hosted_rule() is hosted
        finally:
            service.stop()

    asyncio.run(run())
    assert pg_gate._HOSTED is None and pg_gate.hosted_rule() is True


def test_the_doors_do_not_open_when_the_service_is_started_from_no_loop():
    # The doors decide on bindings and ask the account on the server's loop; started from none, they would decide on
    # the proxy's thread, so the start is refused, nothing is said about hosting, and nothing is left running
    from ai.egress.doors import pg_gate
    from ai.egress.service import DOORS_NEED_THE_SERVER_LOOP

    pg_gate.set_hosted(None)
    service = EgressService(workers=1, hosted=False, engine_of=lambda engine: None)
    with pytest.raises(ProxyCoreError, match=re.escape(DOORS_NEED_THE_SERVER_LOOP)):
        service.start()
    assert pg_gate._HOSTED is None and pg_gate.hosted_rule() is True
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


def test_opening_the_doors_raises_the_soft_open_file_limit_to_the_hard_one_before_the_listener_opens(monkeypatch):
    # Each door handle holds a backend connection in the server's process: 1024 is met by about ten busy engines
    calls = _fake_resource(monkeypatch, 1024, 65536)
    opened = ProxyCore.add_tcp_listener

    def add_tcp_listener(self, name, *args, **kwargs):
        calls.append(('listener', name))
        return opened(self, name, *args, **kwargs)

    monkeypatch.setattr(ProxyCore, 'add_tcp_listener', add_tcp_listener)
    _start_with_doors(EgressService(workers=1, engine_of=lambda engine: None))
    assert calls == [('getrlimit', 7), ('setrlimit', 7, (65536, 65536)), ('listener', 'doors')]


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


@pytest.mark.parametrize('fail', [ValueError('not permitted'), OSError('not permitted')])
def test_an_open_file_limit_that_cannot_be_raised_is_left_and_the_doors_still_open(monkeypatch, fail):
    calls = _fake_resource(monkeypatch, 1024, 65536, fail=fail)
    service = EgressService(workers=1, engine_of=lambda engine: None)
    ports = []
    _start_with_doors(service, lambda: ports.append(service.ports['doors']))
    assert ports and ports[0] > 0
    assert calls == [('getrlimit', 7), ('setrlimit', 7, (65536, 65536))]


def test_without_a_resource_module_the_open_file_limit_is_a_no_op_and_the_doors_open(monkeypatch):
    # Windows has no resource module, and no soft open-file limit to raise: a None entry makes the import fail
    monkeypatch.setitem(sys.modules, 'resource', None)
    _raise_open_files()
    service = EgressService(workers=1, engine_of=lambda engine: None)
    ports = []
    _start_with_doors(service, lambda: ports.append(service.ports['doors']))
    assert ports and ports[0] > 0


@pytest.mark.parametrize('runtime', ['docker', 'k8s'])
def test_docker_and_k8s_are_not_wired_yet(service, runtime):
    with pytest.raises(ValueError, match='not wired'):
        service.task_file_block('token', runtime)


def test_an_unknown_runtime_is_refused(service):
    with pytest.raises(ValueError, match='Unknown'):
        service.task_file_block('token', 'vm')


def test_an_engine_is_known_by_its_token_until_it_is_revoked(service):
    token = service.register_engine('e-1')
    engine = asyncio.run(service._tasks.engine_for(token, '127.0.0.1'))
    assert engine.engine_id == 'e-1'
    service.revoke_engine('e-1')
    with pytest.raises(IdentityError) as refused:
        asyncio.run(service._tasks.engine_for(token, '127.0.0.1'))
    assert refused.value.status == 401


def test_registering_an_engine_again_replaces_its_token(service):
    first = service.register_engine('e-2')
    second = service.register_engine('e-2')
    assert first != second
    with pytest.raises(IdentityError):
        asyncio.run(service._tasks.engine_for(first, '127.0.0.1'))
    assert asyncio.run(service._tasks.engine_for(second, '::1')).engine_id == 'e-2'


def test_a_token_from_another_machine_is_refused(service):
    token = service.register_engine('e-3')
    with pytest.raises(IdentityError, match='this machine'):
        asyncio.run(service._tasks.engine_for(token, '10.0.0.7'))
