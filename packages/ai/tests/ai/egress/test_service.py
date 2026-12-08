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
section that carries it, and refuses a revoked token. It opens no listener
of its own.
"""

from __future__ import annotations

import asyncio
import json

import pytest

from ai.egress.client import ProxyEndpoints
from ai.egress.core import ProxyCoreError
from ai.egress.identity import IdentityError
from ai.egress.service import EgressService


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
    assert EgressService(ports={name: 7481})._configured == {}
    assert len(said) == 1 and name in said[0]


def test_the_task_file_block_round_trips(service):
    token = service.register_engine('e-block')
    block = json.loads(json.dumps(service.task_file_block(token)))
    assert set(block) == {'runtime', 'host', 'ports', 'token'}
    endpoints = ProxyEndpoints.from_task_file(block)
    assert (endpoints.runtime, endpoints.host, endpoints.token, endpoints.ca) == ('spawn', '127.0.0.1', token, None)
    assert dict(endpoints.ports) == service.ports == {}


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
