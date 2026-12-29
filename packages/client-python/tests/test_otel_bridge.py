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
Unit tests for the OpenTelemetry bridge run loop and configuration.

These tests use in-process fakes for the client and the mappers, so they run
without the 'rocketride[otel]' extra installed and without a live server
(unlike the integration tests that use the shared conftest client fixture).

Because the client here is a fake, this file cannot see a change to the SDK
internals the bridge depends on — notably the private ``_caller_on_event``
hook the dispatcher is installed on. tests/test_otel_client_contract.py pins
that against the REAL RocketRideClient; keep the two in step.

Covered here:
    - OtelConfig precedence: CLI args > OTEL_* env vars > defaults
    - --headers parsing (first-'=' split, whitespace, padding); the header
      env vars are deferred to the SDK exporters, never parsed into config
    - run_bridge event routing (task/flow/sse -> mapper, status -> metrics)
    - Wildcard monitor subscription (token '*', TASK/SUMMARY/FLOW/SSE)
    - Startup connection / subscription failure -> exit code 2
    - Reconnect loop with capped backoff (no hand-rolled resubscription)
    - Shutdown order: close_all() before exporter shutdown_fn()
    - Provider ownership: only the missing half is built, and providers built
      here are shut down even when the caller supplies its own shutdown_fn
    - --no-metrics: metrics factory never invoked, status events dropped
    - Dispatcher isolation: a raising mapper does not kill the bridge
    - Replay of the recorded wire fixture (tests/fixtures/otel_bridge_events.json)
"""

import asyncio
import sys
import json
import os
from pathlib import Path
from types import SimpleNamespace

import pytest

from rocketride.otelbridge.bridge import MONITOR_TYPES, run_bridge
from rocketride.otelbridge.config import (
    DEFAULT_PROTOCOL,
    DEFAULT_SERVICE_NAME,
    ENV_OTLP_ENDPOINT,
    ENV_OTLP_HEADERS,
    ENV_SERVICE_NAME,
    InsecureTransportError,
    InvalidOtelHeadersError,
    OtelConfig,
    credential_header_names,
    effective_endpoint,
    endpoint_credential_locations,
    parse_headers,
    redact_endpoint,
    validate_env_headers,
    validate_transport_security,
)

FIXTURE_PATH = Path(__file__).parent / 'fixtures' / 'otel_bridge_events.json'


# =========================================================================
# FAKES
# =========================================================================


class FakeClient:
    """Minimal stand-in for RocketRideClient as seen by run_bridge."""

    def __init__(self, connected: bool = False, connect_failures: int = 0):
        self._connected = connected
        self.connect_failures = connect_failures
        self.connect_calls = 0
        self.monitor_calls = []
        self._caller_on_event = None

    def is_connected(self) -> bool:
        return self._connected

    async def connect(self):
        self.connect_calls += 1
        if self.connect_failures > 0:
            self.connect_failures -= 1
            raise ConnectionError('connection refused')
        self._connected = True

    async def add_monitor(self, key, types):
        self.monitor_calls.append((dict(key), list(types)))

    async def emit(self, event: str, body: dict):
        """Deliver one DAP event envelope to the attached handler."""
        handler = self._caller_on_event
        if handler is not None:
            await handler({'type': 'event', 'event': event, 'seq': 0, 'body': body})


class FakeMapper:
    """Records handle_event/close_all calls; optional shared order log."""

    def __init__(self, order_log=None):
        self.events = []
        self.closed = False
        self._order_log = order_log

    def handle_event(self, event_name, body):
        self.events.append((event_name, body))

    def close_all(self):
        self.closed = True
        if self._order_log is not None:
            self._order_log.append('close_all')


class FakeMetrics:
    """Records handle_status calls."""

    def __init__(self):
        self.statuses = []

    def handle_status(self, body):
        self.statuses.append(body)


async def _wait_until(predicate, timeout: float = 2.0):
    """Poll until predicate() is truthy or fail the test after timeout."""
    deadline = asyncio.get_running_loop().time() + timeout
    while not predicate():
        if asyncio.get_running_loop().time() > deadline:
            pytest.fail('timed out waiting for condition')
        await asyncio.sleep(0.005)


def _start_bridge(client, config=None, mapper=None, metrics=None, **kwargs):
    """Start run_bridge as a task; returns (task, stop_event, mapper, metrics)."""
    config = config or OtelConfig()
    mapper = mapper if mapper is not None else FakeMapper()
    metrics = metrics if metrics is not None else FakeMetrics()
    stop_event = kwargs.pop('stop_event', asyncio.Event())
    task = asyncio.ensure_future(
        run_bridge(
            client,
            config,
            lambda: mapper,
            lambda: metrics,
            stop_event=stop_event,
            poll_interval=kwargs.pop('poll_interval', 0.01),
            **kwargs,
        )
    )
    return task, stop_event, mapper, metrics


# =========================================================================
# CONFIG: precedence and header parsing
# =========================================================================


class TestOtelConfig:
    def test_defaults_when_no_args_no_env(self):
        config = OtelConfig.from_args_env(SimpleNamespace(), env={})
        # endpoint stays None so the OTLP exporters' own env/default
        # semantics apply (http://localhost:4318 for http, 4317 for grpc).
        assert config.endpoint is None
        assert config.protocol == DEFAULT_PROTOCOL == 'http'
        assert config.service_name == DEFAULT_SERVICE_NAME == 'rocketride-engine'
        assert config.include_content is False
        assert config.no_metrics is False
        assert config.headers == {}

    def test_signal_specific_env_left_to_the_sdk_exporters(self):
        # OTEL_EXPORTER_OTLP_TRACES/METRICS_ENDPOINT must reach the SDK
        # exporters: the bridge keeps endpoint None rather than clobbering
        # them with a hardcoded default (the exporters read them directly;
        # see test_otel_setup.py for the exporter-level proof).
        env = {'OTEL_EXPORTER_OTLP_TRACES_ENDPOINT': 'http://traces.example:4318/v1/traces'}
        config = OtelConfig.from_args_env(SimpleNamespace(), env=env)
        assert config.endpoint is None

    def test_env_used_when_args_absent(self, monkeypatch):
        # OTEL_SERVICE_NAME is the ONE env var resolved here; the endpoint
        # variables are left to the SDK exporters (see the test below).
        monkeypatch.setenv(ENV_SERVICE_NAME, 'env-service')
        config = OtelConfig.from_args_env(SimpleNamespace())
        assert config.service_name == 'env-service'

    def test_generic_endpoint_env_left_to_the_sdk_exporters(self, monkeypatch):
        # OTEL_EXPORTER_OTLP_ENDPOINT must NOT be pre-read into an explicit
        # exporter endpoint: that would silently override the signal-specific
        # OTEL_EXPORTER_OTLP_TRACES/METRICS_ENDPOINT, inverting the OTLP spec
        # order exactly as pre-parsing the header variable once did.
        monkeypatch.setenv(ENV_OTLP_ENDPOINT, 'https://generic.example:4318')
        monkeypatch.setenv('OTEL_EXPORTER_OTLP_TRACES_ENDPOINT', 'https://traces.example:4318/v1/traces')
        config = OtelConfig.from_args_env(SimpleNamespace())
        assert config.endpoint is None
        # The SDK's resolution order is mirrored (read-only) for the startup
        # line and the transport-security check: signal-specific wins.
        assert effective_endpoint(config, os.environ, 'traces') == 'https://traces.example:4318/v1/traces'
        assert effective_endpoint(config, os.environ, 'metrics') == 'https://generic.example:4318'

    def test_explicit_endpoint_arg_still_wins(self):
        config = OtelConfig.from_args_env(
            SimpleNamespace(endpoint='https://args.example:4318'),
            env={ENV_OTLP_ENDPOINT: 'https://env.example:4318'},
        )
        assert config.endpoint == 'https://args.example:4318'

    def test_header_env_vars_left_to_the_sdk_exporters(self):
        # OTEL_EXPORTER_OTLP_HEADERS must NOT be pre-parsed into explicit
        # exporter headers: an explicit header set would silently override the
        # signal-specific OTEL_EXPORTER_OTLP_TRACES/METRICS_HEADERS variables,
        # whose precedence the SDK exporters resolve themselves (see
        # test_otel_setup.py for the exporter-level proof).
        env = {
            ENV_OTLP_HEADERS: 'x-api-key=generic',
            'OTEL_EXPORTER_OTLP_TRACES_HEADERS': 'x-api-key=traces-specific',
        }
        config = OtelConfig.from_args_env(SimpleNamespace(), env=env)
        assert config.headers == {}

    def test_args_override_env(self):
        env = {
            ENV_OTLP_ENDPOINT: 'https://env.example:4318',  # noqa: RUF100 - ignored by design
            ENV_OTLP_HEADERS: 'a=env',
            ENV_SERVICE_NAME: 'env-service',
        }
        args = SimpleNamespace(
            endpoint='https://args.example:4318',
            protocol='grpc',
            service_name='args-service',
            headers='x-api-key=key123,Langsmith-Project=proj',
            include_content=True,
            no_metrics=True,
        )
        config = OtelConfig.from_args_env(args, env=env)
        assert config.endpoint == 'https://args.example:4318'
        assert config.protocol == 'grpc'
        assert config.service_name == 'args-service'
        assert config.headers == {'x-api-key': 'key123', 'Langsmith-Project': 'proj'}
        assert config.include_content is True
        assert config.no_metrics is True

    def test_header_value_keeps_base64_padding(self):
        # Basic auth values end in '=' padding; split must be on the FIRST '='
        headers = parse_headers('Authorization=Basic cGstbGY6c2stbGY=,x-api-key=k')
        assert headers == {'Authorization': 'Basic cGstbGY6c2stbGY=', 'x-api-key': 'k'}

    def test_header_parsing_edge_cases(self):
        assert parse_headers(None) == {}
        assert parse_headers('') == {}
        assert parse_headers(' a = 1 , , no-equals , b=2, =nokey ') == {'a': '1', 'b': '2'}


# =========================================================================
# BRIDGE: subscription, routing, resilience, shutdown
# =========================================================================


class TestRunBridge:
    @pytest.mark.full
    async def test_subscribes_wildcard_and_routes_events(self):
        client = FakeClient(connected=True)
        task, stop_event, mapper, metrics = _start_bridge(client)
        await _wait_until(lambda: client.monitor_calls)

        await client.emit('apaevt_task', {'action': 'begin', 'projectId': 'p', 'source': 's'})
        await client.emit('apaevt_flow', {'id': 0, 'op': 'begin', 'pipes': ['x'], 'component': 'x'})
        await client.emit('apaevt_sse', {'pipeId': 1, 'type': 'thinking'})
        await client.emit('apaevt_status_update', {'state': 3})
        await client.emit('apaevt_unrelated', {'ignored': True})

        stop_event.set()
        assert await task == 0

        # Wildcard token scope with the four monitor event types, exactly once
        assert client.monitor_calls == [({'token': '*'}, list(MONITOR_TYPES))]
        assert list(MONITOR_TYPES) == ['TASK', 'SUMMARY', 'FLOW', 'SSE']

        # task/flow/sse -> span mapper; status -> metrics; unrelated dropped
        assert [name for name, _ in mapper.events] == ['apaevt_task', 'apaevt_flow', 'apaevt_sse']
        assert metrics.statuses == [{'state': 3}]
        assert mapper.closed is True

    async def test_startup_connect_failure_returns_2(self, capsys):
        client = FakeClient(connected=False, connect_failures=99)
        exit_code = await run_bridge(client, OtelConfig(), lambda: FakeMapper(), lambda: FakeMetrics())
        assert exit_code == 2
        assert client.connect_calls == 1  # no retry storm at startup
        assert client.monitor_calls == []
        assert 'unable to connect' in capsys.readouterr().err

    async def test_startup_connect_failure_logs_the_hint(self, capsys):
        class HintedError(Exception):
            hint = 'set ROCKETRIDE_APIKEY'

        class HintedClient(FakeClient):
            async def connect(self):
                self.connect_calls += 1
                raise HintedError('No authorization provided')

        exit_code = await run_bridge(
            HintedClient(connected=False), OtelConfig(), lambda: FakeMapper(), lambda: FakeMetrics()
        )
        assert exit_code == 2
        assert 'hint: set ROCKETRIDE_APIKEY' in capsys.readouterr().err

    async def test_subscription_failure_returns_2(self, capsys):
        class FailingMonitorClient(FakeClient):
            async def add_monitor(self, key, types):
                raise RuntimeError('subscribe denied')

        client = FailingMonitorClient(connected=True)
        exit_code = await run_bridge(client, OtelConfig(), lambda: FakeMapper(), lambda: FakeMetrics())
        assert exit_code == 2
        assert 'monitor subscription failed' in capsys.readouterr().err

    @pytest.mark.full
    async def test_reconnects_with_backoff_without_resubscribing(self):
        client = FakeClient(connected=True)
        task, stop_event, mapper, metrics = _start_bridge(client, initial_backoff=0.01, max_backoff=0.02)
        await _wait_until(lambda: client.monitor_calls)

        # Simulate a dropped connection whose first two reconnects fail
        client._connected = False
        client.connect_failures = 2
        await _wait_until(lambda: client.is_connected())

        stop_event.set()
        assert await task == 0

        # Two failed attempts + one success
        assert client.connect_calls == 3
        # The SDK owns resubscription (EventMixin replays monitors on
        # reconnect); the bridge must not hand-roll a second add_monitor.
        assert len(client.monitor_calls) == 1

    @pytest.mark.full
    async def test_shutdown_closes_spans_before_flushing_exporters(self):
        order = []
        client = FakeClient(connected=True)
        mapper = FakeMapper(order_log=order)
        task, stop_event, _, _ = _start_bridge(client, mapper=mapper, shutdown_fn=lambda: order.append('shutdown'))
        await _wait_until(lambda: client.monitor_calls)

        stop_event.set()
        assert await task == 0
        assert order == ['close_all', 'shutdown']

    @pytest.mark.full
    async def test_no_metrics_never_builds_metrics_and_drops_status(self):
        invoked = []
        client = FakeClient(connected=True)
        mapper = FakeMapper()

        def metrics_factory():
            invoked.append(True)
            return FakeMetrics()

        stop_event = asyncio.Event()
        task = asyncio.ensure_future(
            run_bridge(
                client,
                OtelConfig(no_metrics=True),
                lambda: mapper,
                metrics_factory,
                stop_event=stop_event,
                poll_interval=0.01,
            )
        )
        await _wait_until(lambda: client.monitor_calls)

        await client.emit('apaevt_status_update', {'state': 3})
        await client.emit('apaevt_flow', {'id': 0, 'op': 'begin'})

        stop_event.set()
        assert await task == 0
        assert invoked == []  # metrics factory must not be called
        assert [name for name, _ in mapper.events] == ['apaevt_flow']

    @pytest.mark.full
    async def test_mapper_exception_is_logged_not_fatal(self, capsys):
        class ExplodingMapper(FakeMapper):
            def handle_event(self, event_name, body):
                super().handle_event(event_name, body)
                raise ValueError('mapper boom')

        client = FakeClient(connected=True)
        mapper = ExplodingMapper()
        task, stop_event, _, metrics = _start_bridge(client, mapper=mapper)
        await _wait_until(lambda: client.monitor_calls)

        # Both events are still delivered despite the first one raising
        await client.emit('apaevt_flow', {'id': 0, 'op': 'begin'})
        await client.emit('apaevt_flow', {'id': 0, 'op': 'end'})
        await client.emit('apaevt_status_update', {'state': 3})

        stop_event.set()
        assert await task == 0
        assert len(mapper.events) == 2
        assert metrics.statuses == [{'state': 3}]
        assert 'mapper boom' in capsys.readouterr().err

    @pytest.mark.full
    async def test_chains_and_restores_previous_event_handler(self):
        client = FakeClient(connected=True)
        seen = []

        async def previous_handler(message):
            seen.append(message['event'])

        client._caller_on_event = previous_handler
        task, stop_event, mapper, _ = _start_bridge(client)
        await _wait_until(lambda: client.monitor_calls)

        await client.emit('apaevt_flow', {'id': 0, 'op': 'begin'})

        stop_event.set()
        assert await task == 0
        # The pre-existing handler kept receiving events while bridged...
        assert seen == ['apaevt_flow']
        # ...and is restored once the bridge exits
        assert client._caller_on_event is previous_handler

    @pytest.mark.full
    async def test_fixture_replay_routes_all_recorded_events(self):
        records = json.loads(FIXTURE_PATH.read_text(encoding='utf-8'))
        assert len(records) == 24

        client = FakeClient(connected=True)
        task, stop_event, mapper, metrics = _start_bridge(client)
        await _wait_until(lambda: client.monitor_calls)

        for record in records:
            await client.emit(record['event'], record['body'])

        stop_event.set()
        assert await task == 0

        expected_span_events = [r['event'] for r in records if r['event'] != 'apaevt_status_update']
        expected_status_count = sum(1 for r in records if r['event'] == 'apaevt_status_update')

        assert [name for name, _ in mapper.events] == expected_span_events
        assert len(metrics.statuses) == expected_status_count
        assert len(mapper.events) + len(metrics.statuses) == 24


# =========================================================================
# TRANSPORT SECURITY: cleartext-credential guard and endpoint redaction
# =========================================================================


class TestRedactEndpoint:
    def test_strips_userinfo_and_query(self):
        redacted = redact_endpoint('https://user:s3cr3t@collector.example:4318/v1/traces?sig=abc123#frag')
        assert 's3cr3t' not in redacted
        assert 'user' not in redacted
        assert 'abc123' not in redacted
        assert 'frag' not in redacted
        assert redacted == 'https://collector.example:4318/v1/traces?<redacted>'

    def test_keeps_scheme_host_port_and_ingest_path(self):
        assert redact_endpoint('https://cloud.langfuse.com/api/public/otel') == (
            'https://cloud.langfuse.com/api/public/otel'
        )

    def test_handles_scheme_less_grpc_endpoint(self):
        assert redact_endpoint('localhost:4317') == 'localhost:4317'

    def test_empty_endpoint_is_empty_string(self):
        assert redact_endpoint(None) == ''
        assert redact_endpoint('') == ''


class TestValidateTransportSecurity:
    def _config(self, **overrides):
        base = dict(endpoint=None, protocol='http', headers={}, no_metrics=False, allow_insecure=False)
        base.update(overrides)
        return SimpleNamespace(**base)

    def test_credential_header_over_remote_http_is_refused(self):
        config = self._config(endpoint='http://collector.example:4318', headers={'x-api-key': 'k'})
        with pytest.raises(InsecureTransportError) as excinfo:
            validate_transport_security(config, env={})
        message = str(excinfo.value)
        assert 'x-api-key' in message  # names only...
        assert 'k' not in message.split('credential headers:')[0]  # ...never values

    def test_loopback_http_is_allowed(self):
        for host in ('localhost', '127.0.0.1', '[::1]', 'jaeger.localhost'):
            config = self._config(endpoint=f'http://{host}:4318', headers={'Authorization': 'Basic x'})
            validate_transport_security(config, env={})

    def test_https_is_allowed(self):
        config = self._config(endpoint='https://collector.example:4318', headers={'x-api-key': 'k'})
        validate_transport_security(config, env={})

    def test_non_credential_headers_over_http_are_allowed(self):
        config = self._config(endpoint='http://collector.example:4318', headers={'Langsmith-Project': 'p'})
        validate_transport_security(config, env={})

    def test_env_headers_are_checked_too(self):
        # The bridge does not FORWARD these (the SDK does), but it must still
        # see them to decide whether the transport is safe.
        config = self._config(endpoint='http://collector.example:4318')
        for var in (
            'OTEL_EXPORTER_OTLP_HEADERS',
            'OTEL_EXPORTER_OTLP_TRACES_HEADERS',
            'OTEL_EXPORTER_OTLP_METRICS_HEADERS',
        ):
            with pytest.raises(InsecureTransportError):
                validate_transport_security(config, env={var: 'Authorization=Basic cGs6c2s='})

    @pytest.mark.parametrize(
        ('raw_header', 'decoded_name'),
        [
            ('%41uthorization=Basic%20secret', 'Authorization'),
            ('x-api%2Dkey=secret', 'x-api-key'),
            ('%20%41uthorization%20=Basic%20secret', 'Authorization'),
        ],
    )
    def test_percent_encoded_env_header_names_are_refused(self, raw_header, decoded_name):
        # The OTel SDK percent-decodes env header names before sending them on
        # the wire, so encoded credential names must trip the cleartext guard.
        config = self._config(endpoint='http://collector.example:4318')
        for var in (
            'OTEL_EXPORTER_OTLP_HEADERS',
            'OTEL_EXPORTER_OTLP_TRACES_HEADERS',
            'OTEL_EXPORTER_OTLP_METRICS_HEADERS',
        ):
            assert decoded_name in credential_header_names(config, {var: raw_header})
            with pytest.raises(InsecureTransportError) as excinfo:
                validate_transport_security(config, env={var: raw_header})
            assert decoded_name in str(excinfo.value)
            assert 'secret' not in str(excinfo.value)

    def test_liberal_only_env_header_keeps_its_name_literal(self):
        # The SDK decodes a name only when the whole pair matches its strict
        # format; a value with a space matches only the liberal one, so the
        # header goes on the wire named '%41uthorization', not 'Authorization'.
        raw_header = '%41uthorization=Bearer tok'
        config = self._config(endpoint='http://remote.example:4318')
        for var in (
            'OTEL_EXPORTER_OTLP_HEADERS',
            'OTEL_EXPORTER_OTLP_TRACES_HEADERS',
            'OTEL_EXPORTER_OTLP_METRICS_HEADERS',
        ):
            assert credential_header_names(config, {var: raw_header}) == []
            validate_transport_security(config, env={var: raw_header})

        sdk_re = pytest.importorskip('opentelemetry.util.re')
        assert list(sdk_re.parse_env_headers(raw_header, liberal=True)) == ['%41uthorization']

    def test_signal_specific_env_endpoint_is_checked(self):
        config = self._config(headers={'x-api-key': 'k'})
        with pytest.raises(InsecureTransportError) as excinfo:
            validate_transport_security(
                config, env={'OTEL_EXPORTER_OTLP_TRACES_ENDPOINT': 'http://remote:4318/v1/traces'}
            )
        assert 'traces' in str(excinfo.value)

    def test_metrics_endpoint_ignored_when_metrics_disabled(self):
        config = self._config(headers={'x-api-key': 'k'}, no_metrics=True)
        env = {
            'OTEL_EXPORTER_OTLP_TRACES_ENDPOINT': 'https://secure:4318/v1/traces',
            'OTEL_EXPORTER_OTLP_METRICS_ENDPOINT': 'http://remote:4318/v1/metrics',
        }
        validate_transport_security(config, env=env)
        with pytest.raises(InsecureTransportError):
            validate_transport_security(self._config(headers={'x-api-key': 'k'}), env=env)

    def test_a_header_set_for_one_signal_is_not_held_against_the_other(self):
        """
        Each signal is judged by the headers its own exporter sends.

        Failed first: the traces header was held against the metrics endpoint (and the metrics header against
        traces, even with metrics off), so both of the first two calls raised InsecureTransportError.
        """
        endpoints = {
            'OTEL_EXPORTER_OTLP_TRACES_ENDPOINT': 'https://secure.example:4318/v1/traces',
            'OTEL_EXPORTER_OTLP_METRICS_ENDPOINT': 'http://remote.example:4318/v1/metrics',
        }
        # A traces-only credential over HTTPS; the remote HTTP metrics endpoint is sent none
        traces_only = {**endpoints, 'OTEL_EXPORTER_OTLP_TRACES_HEADERS': 'X-Honeycomb-Team=placeholder'}
        validate_transport_security(self._config(), env=traces_only)

        # A metrics-only credential with metrics off: no exporter sends it
        metrics_off = {
            'OTEL_EXPORTER_OTLP_ENDPOINT': 'http://remote.example:4318',
            'OTEL_EXPORTER_OTLP_METRICS_HEADERS': 'X-Honeycomb-Team=placeholder',
        }
        validate_transport_security(self._config(no_metrics=True), env=metrics_off)

        # Still refused when the signal that sends the credential goes over remote HTTP, naming that signal alone
        metrics_only = {**endpoints, 'OTEL_EXPORTER_OTLP_METRICS_HEADERS': 'X-Honeycomb-Team=placeholder'}
        with pytest.raises(InsecureTransportError) as excinfo:
            validate_transport_security(self._config(), env=metrics_only)
        message = str(excinfo.value)
        assert 'metrics -> ' in message and 'traces -> ' not in message
        assert 'X-Honeycomb-Team' in message and 'placeholder' not in message

    def test_headers_resolve_in_the_exporters_order(self):
        """
        Explicit headers replace the signal's variable, which replaces the generic one, as in the OTLP exporters.

        Failed first: every source was added together, so the generic credential that the metrics exporter
        never sends (its own variable replaces it) refused the first call.
        """
        remote = {'OTEL_EXPORTER_OTLP_METRICS_ENDPOINT': 'http://remote.example:4318/v1/metrics'}
        shadowed = {
            **remote,
            'OTEL_EXPORTER_OTLP_TRACES_ENDPOINT': 'https://secure.example:4318/v1/traces',
            'OTEL_EXPORTER_OTLP_HEADERS': 'x-api-key=k',
            'OTEL_EXPORTER_OTLP_METRICS_HEADERS': 'x-scope-orgid=tenant',
        }
        validate_transport_security(self._config(), env=shadowed)

        # The generic variable is what a signal sends when it has none of its own
        with pytest.raises(InsecureTransportError):
            validate_transport_security(self._config(), env={**remote, 'OTEL_EXPORTER_OTLP_HEADERS': 'x-api-key=k'})
        # Explicit headers go to every signal, whatever the variables say
        with pytest.raises(InsecureTransportError):
            validate_transport_security(self._config(headers={'x-api-key': 'k'}), env=shadowed)

    def test_default_endpoint_is_loopback_and_allowed(self):
        config = self._config(headers={'x-api-key': 'k'})
        validate_transport_security(config, env={})

    def test_scheme_less_grpc_is_tls_unless_insecure_env_says_otherwise(self):
        config = self._config(endpoint='collector.example:4317', protocol='grpc', headers={'x-api-key': 'k'})
        validate_transport_security(config, env={})
        with pytest.raises(InsecureTransportError):
            validate_transport_security(config, env={'OTEL_EXPORTER_OTLP_INSECURE': 'true'})

    def test_allow_insecure_opt_out(self):
        config = self._config(endpoint='http://collector.example:4318', headers={'x-api-key': 'k'}, allow_insecure=True)
        validate_transport_security(config, env={})

    # Endpoint URLs that carry a credential themselves, with no credential header.
    _URL_CREDENTIAL_CASES = (
        ('http://user:s3cr3t@collector.example:4318', 'userinfo'),
        ('http://tok3n@collector.example:4318', 'userinfo'),
        ('http://collector.example:4318/?api_key=s3cr3t', 'api_key'),
    )

    def test_url_credentials_over_remote_http_are_refused(self):
        """A credential in the endpoint URL over plain HTTP to a remote host is refused, naming where it sits, never its value."""
        for endpoint, where in self._URL_CREDENTIAL_CASES:
            with pytest.raises(InsecureTransportError) as excinfo:
                validate_transport_security(self._config(endpoint=endpoint), env={})
            message = str(excinfo.value)
            assert where in message  # names where the credential sits...
            assert 's3cr3t' not in message and 'tok3n' not in message  # ...never the value

    def test_url_credentials_in_env_endpoint_are_refused(self):
        """A credential in the OTEL_EXPORTER_OTLP_ENDPOINT URL over remote HTTP is refused like one in the config."""
        env = {'OTEL_EXPORTER_OTLP_ENDPOINT': 'http://collector.example:4318/?token=s3cr3t'}
        with pytest.raises(InsecureTransportError):
            validate_transport_security(self._config(), env=env)

    def test_url_credentials_over_https_are_allowed(self):
        """The same credential-bearing URLs over HTTPS are allowed."""
        for endpoint, _where in self._URL_CREDENTIAL_CASES:
            validate_transport_security(self._config(endpoint=endpoint.replace('http://', 'https://')), env={})

    def test_url_credentials_to_loopback_are_allowed(self):
        """The same credential-bearing URLs over plain HTTP to loopback are allowed."""
        for endpoint, _where in self._URL_CREDENTIAL_CASES:
            loopback = endpoint.replace('collector.example', '127.0.0.1')
            validate_transport_security(self._config(endpoint=loopback), env={})

    def test_url_credentials_with_allow_insecure_are_allowed(self):
        """The allow-insecure opt-out lets credential-bearing URLs go over remote HTTP."""
        for endpoint, _where in self._URL_CREDENTIAL_CASES:
            validate_transport_security(self._config(endpoint=endpoint, allow_insecure=True), env={})

    def test_non_credential_query_over_http_is_allowed(self):
        """A query parameter that names no credential does not refuse a remote HTTP endpoint."""
        config = self._config(endpoint='http://collector.example:4318/?project=p')
        validate_transport_security(config, env={})

    # The headers OTLP backends authenticate with, as each documents them
    _AUTH_HEADERS = (
        'Authorization',
        'Proxy-Authorization',
        'x-api-key',
        'api-key',
        'dd-api-key',
        'x-otlp-api-key',
        'x-goog-api-key',
        'X-Honeycomb-Team',
        'lightstep-access-token',
        'x-sf-token',
        'signoz-access-token',
        'signoz-ingestion-key',
        'X-License-Key',
        'X-Insert-Key',
        'x-amz-security-token',
        'Cookie',
        'x-client-secret',
        'x-password',
        'x-credential',
        'x-signature',
        'x-request-sig',
    )

    # Routing and tenancy headers that carry no secret
    _NON_CREDENTIAL_HEADERS = ('x-scope-orgid', 'x-signal', 'Langsmith-Project', 'x-honeycomb-dataset', 'Content-Type')

    def test_every_backend_auth_header_over_remote_http_is_refused(self):
        """Each backend's authentication header over remote HTTP is refused, naming the header, never its value."""
        for name in self._AUTH_HEADERS:
            config = self._config(endpoint='http://collector.example:4318', headers={name: 's3cr3t'})
            with pytest.raises(InsecureTransportError) as excinfo:
                validate_transport_security(config, env={})
            message = str(excinfo.value)
            assert name in message and 's3cr3t' not in message

    def test_routing_and_tenant_headers_over_remote_http_are_allowed(self):
        """Routing, tenancy and content headers carry no secret and are allowed over remote HTTP."""
        for name in self._NON_CREDENTIAL_HEADERS:
            config = self._config(endpoint='http://collector.example:4318', headers={name: 'v'})
            validate_transport_security(config, env={})

    def test_key_and_sig_query_parameters_are_credentials_and_signal_is_not(self):
        """``key`` and ``sig`` query parameters are credentials; names that only contain them as text are not."""
        # Google's ?key= API key and an Azure SAS URL's ?sig= signature, as whole word parts only
        assert endpoint_credential_locations('http://collector.example/?key=s3cr3t') == ['query parameter key']
        assert endpoint_credential_locations('http://collector.example/?sv=1&sig=s3cr3t') == ['query parameter sig']
        assert endpoint_credential_locations('http://collector.example/?signal=traces&monkey=1') == []

    def test_allow_insecure_resolved_from_flag_and_env(self):
        args = SimpleNamespace(insecure=True)
        assert OtelConfig.from_args_env(args, env={}).allow_insecure is True
        assert OtelConfig.from_args_env(SimpleNamespace(), env={'ROCKETRIDE_OTEL_ALLOW_INSECURE': '1'}).allow_insecure
        assert OtelConfig.from_args_env(SimpleNamespace(), env={}).allow_insecure is False


# =========================================================================
# SIGNAL OWNERSHIP
# =========================================================================


class TestSignalOwnership:
    @pytest.mark.skipif(
        sys.platform == 'win32',
        reason='asyncio loop signal handlers are not supported on Windows (ProactorEventLoop)',
    )
    @pytest.mark.full
    async def test_pre_existing_loop_signal_handler_is_not_stolen(self):
        import signal as signal_module

        loop = asyncio.get_running_loop()
        loop.add_signal_handler(signal_module.SIGTERM, lambda: None)
        embedder_handle = loop._signal_handlers[signal_module.SIGTERM]
        try:
            stop_event = asyncio.Event()
            client = FakeClient(connected=True)
            mapper = FakeMapper()
            task = asyncio.create_task(
                run_bridge(
                    client,
                    OtelConfig(),
                    mapper_factory=lambda: mapper,
                    metrics_factory=lambda: FakeMetrics(),
                    stop_event=stop_event,
                    poll_interval=0.01,
                )
            )
            await asyncio.sleep(0.05)
            stop_event.set()
            assert await task == 0
            # The embedder's callback survived the bridge's whole lifecycle:
            # never replaced during the run, never removed on cleanup.
            assert loop._signal_handlers.get(signal_module.SIGTERM) is embedder_handle
        finally:
            loop.remove_signal_handler(signal_module.SIGTERM)

    @pytest.mark.full
    async def test_install_signal_handlers_false_registers_nothing(self):
        import signal as signal_module

        loop = asyncio.get_running_loop()
        before = dict(getattr(loop, '_signal_handlers', {}))
        stop_event = asyncio.Event()
        task = asyncio.create_task(
            run_bridge(
                FakeClient(connected=True),
                OtelConfig(),
                mapper_factory=lambda: FakeMapper(),
                metrics_factory=lambda: FakeMetrics(),
                stop_event=stop_event,
                install_signal_handlers=False,
                poll_interval=0.01,
            )
        )
        await asyncio.sleep(0.05)
        assert signal_module.SIGINT not in getattr(loop, '_signal_handlers', {})
        stop_event.set()
        assert await task == 0
        assert dict(getattr(loop, '_signal_handlers', {})) == before


# =========================================================================
# PROVIDER OWNERSHIP
# =========================================================================


class _StubTracer:
    """Stand-in for the SDK tracer build_providers would return."""


class _StubMeter:
    """Stand-in for the SDK meter build_providers would return."""


def _stub_provider_build(monkeypatch, build_calls, provider_shutdown):
    """
    Stub the provider/mapper construction run_bridge performs internally.

    ``run_bridge`` resolves ``build_providers``, ``FlowSpanMapper`` and
    ``MetricsMapper`` from their modules at call time (lazy imports), so
    replacing the module attributes is enough to exercise that branch — this
    module stays runnable without the 'otel' extra, as its docstring promises.
    """
    import rocketride.otelbridge.mapper as mapper_module
    import rocketride.otelbridge.setup as setup_module

    def fake_build_providers(config, *, with_tracer=True, with_meter=True):
        build_calls.append({'with_tracer': with_tracer, 'with_meter': with_meter})
        return (
            _StubTracer() if with_tracer else None,
            _StubMeter() if with_meter else None,
            provider_shutdown,
        )

    monkeypatch.setattr(setup_module, 'build_providers', fake_build_providers)
    monkeypatch.setattr(mapper_module, 'FlowSpanMapper', lambda tracer, **kwargs: FakeMapper())
    monkeypatch.setattr(mapper_module, 'MetricsMapper', lambda meter: FakeMetrics())


async def _run_until_subscribed(client, config=None, **kwargs):
    """Run run_bridge to steady state, then stop it; returns its exit code."""
    stop_event = asyncio.Event()
    task = asyncio.ensure_future(
        run_bridge(
            client,
            config or OtelConfig(),
            stop_event=stop_event,
            poll_interval=0.01,
            **kwargs,
        )
    )
    await _wait_until(lambda: client.monitor_calls)
    stop_event.set()
    return await task


class TestProviderOwnership:
    """
    Providers built inside run_bridge must be built only when needed, and
    always shut down — including when the caller brings its own shutdown_fn.
    """

    @pytest.mark.full
    async def test_caller_shutdown_fn_does_not_orphan_the_providers(self, monkeypatch):
        """The regression: a caller-supplied shutdown_fn used to REPLACE the providers'."""
        order = []
        _stub_provider_build(monkeypatch, [], lambda: order.append('provider'))

        code = await _run_until_subscribed(
            FakeClient(connected=True),
            # No mapper_factory -> run_bridge builds the trace half itself.
            metrics_factory=lambda: FakeMetrics(),
            shutdown_fn=lambda: order.append('caller'),
        )

        assert code == 0
        # Caller first (it may want to flush what it owns), providers after.
        assert order == ['caller', 'provider']

    @pytest.mark.full
    async def test_provider_shutdown_runs_when_caller_shutdown_raises(self, monkeypatch, capsys):
        """try/finally: a raising caller must not strand the bridge's own providers."""
        order = []
        _stub_provider_build(monkeypatch, [], lambda: order.append('provider'))

        def exploding_shutdown():
            order.append('caller')
            raise RuntimeError('caller shutdown boom')

        code = await _run_until_subscribed(
            FakeClient(connected=True),
            metrics_factory=lambda: FakeMetrics(),
            shutdown_fn=exploding_shutdown,
        )

        assert code == 0
        assert order == ['caller', 'provider']
        # The caller's failure is reported, not swallowed silently.
        assert 'caller shutdown boom' in capsys.readouterr().err

    @pytest.mark.full
    async def test_provider_shutdown_is_adopted_when_no_caller_shutdown(self, monkeypatch):
        order = []
        _stub_provider_build(monkeypatch, [], lambda: order.append('provider'))

        code = await _run_until_subscribed(
            FakeClient(connected=True),
            metrics_factory=lambda: FakeMetrics(),
        )

        assert code == 0
        assert order == ['provider']

    @pytest.mark.full
    async def test_only_the_metric_half_is_built_when_a_span_mapper_is_supplied(self, monkeypatch):
        """A supplied mapper_factory must not cost a TracerProvider + export thread."""
        build_calls = []
        _stub_provider_build(monkeypatch, build_calls, lambda: None)

        code = await _run_until_subscribed(
            FakeClient(connected=True),
            mapper_factory=lambda: FakeMapper(),
        )

        assert code == 0
        assert build_calls == [{'with_tracer': False, 'with_meter': True}]

    @pytest.mark.full
    async def test_only_the_trace_half_is_built_when_a_metrics_mapper_is_supplied(self, monkeypatch):
        build_calls = []
        _stub_provider_build(monkeypatch, build_calls, lambda: None)

        code = await _run_until_subscribed(
            FakeClient(connected=True),
            metrics_factory=lambda: FakeMetrics(),
        )

        assert code == 0
        assert build_calls == [{'with_tracer': True, 'with_meter': False}]

    @pytest.mark.full
    async def test_no_metrics_builds_the_trace_half_only(self, monkeypatch):
        """--no-metrics: nothing needs a meter, so none is requested."""
        build_calls = []
        _stub_provider_build(monkeypatch, build_calls, lambda: None)

        code = await _run_until_subscribed(FakeClient(connected=True), config=OtelConfig(no_metrics=True))

        assert code == 0
        assert build_calls == [{'with_tracer': True, 'with_meter': False}]

    @pytest.mark.full
    async def test_both_factories_supplied_builds_no_providers(self, monkeypatch):
        build_calls = []
        _stub_provider_build(monkeypatch, build_calls, lambda: None)

        code = await _run_until_subscribed(
            FakeClient(connected=True),
            mapper_factory=lambda: FakeMapper(),
            metrics_factory=lambda: FakeMetrics(),
        )

        assert code == 0
        assert build_calls == []


class TestValidateEnvHeaders:
    """Malformed OTEL_EXPORTER_OTLP_*HEADERS values fail cleanly without echoing secrets."""

    @pytest.mark.parametrize(
        ('var', 'raw', 'expected_header'),
        [
            ('OTEL_EXPORTER_OTLP_HEADERS', 'Authorization=Bearer qa;test-val-aaaa', 'Authorization'),
            ('OTEL_EXPORTER_OTLP_TRACES_HEADERS', 'x-api-key=a"test-val-aaaa', 'x-api-key'),
            ('OTEL_EXPORTER_OTLP_METRICS_HEADERS', 'x-api-key=é test-val-aaaa', 'x-api-key'),
            ('OTEL_EXPORTER_OTLP_HEADERS', r'x-api-key=a\test-val-aaaa', 'x-api-key'),
            ('OTEL_EXPORTER_OTLP_HEADERS', 'test-val-aaaa', None),
            ('OTEL_EXPORTER_OTLP_HEADERS', 'bad secret=test-val-aaaa', None),
        ],
    )
    def test_rejects_unparseable_env_headers_without_leaking_value(self, var, raw, expected_header):
        cfg = OtelConfig(endpoint='http://127.0.0.1:4318')
        with pytest.raises(InvalidOtelHeadersError) as excinfo:
            validate_env_headers(cfg, env={var: raw})
        msg = str(excinfo.value)
        assert var in msg
        assert 'test-val-aaaa' not in msg
        assert 'bad secret' not in msg
        if expected_header:
            assert expected_header in msg

    def test_allows_valid_env_headers_and_skips_overridden_vars(self):
        cfg = OtelConfig(endpoint='http://127.0.0.1:4318')
        validate_env_headers(cfg, env={'OTEL_EXPORTER_OTLP_HEADERS': 'Authorization=Bearer%20ok,x-api-key=abc 123'})
        # Explicit --headers overrides all env header vars
        validate_env_headers(
            OtelConfig(endpoint='http://127.0.0.1:4318', headers={'Authorization': 'Bearer a;secret'}),
            env={'OTEL_EXPORTER_OTLP_HEADERS': 'Authorization=a;secret'},
        )
        # Metrics-only invalid env var ignored when --no-metrics is set
        validate_env_headers(
            OtelConfig(endpoint='http://127.0.0.1:4318', no_metrics=True),
            env={'OTEL_EXPORTER_OTLP_METRICS_HEADERS': 'x-api-key=a;secret'},
        )
        # Generic invalid env var shadowed when both signals set their own valid vars
        validate_env_headers(
            cfg,
            env={
                'OTEL_EXPORTER_OTLP_HEADERS': 'Authorization=a;secret',
                'OTEL_EXPORTER_OTLP_TRACES_HEADERS': 'x-api-key=ok',
                'OTEL_EXPORTER_OTLP_METRICS_HEADERS': 'x-api-key=ok',
            },
        )
        # Explicitly empty signal header var overrides the generic env var for HTTP (matches OTel SDK behavior)
        validate_env_headers(
            OtelConfig(endpoint='http://127.0.0.1:4318', no_metrics=True),
            env={
                'OTEL_EXPORTER_OTLP_TRACES_HEADERS': '',
                'OTEL_EXPORTER_OTLP_HEADERS': 'x-scope-orgid=tenant;inactive',
            },
        )
        # For gRPC, an empty signal header var falls back to the generic env var, so generic headers must be validated
        with pytest.raises(InvalidOtelHeadersError):
            validate_env_headers(
                OtelConfig(endpoint='http://127.0.0.1:4317', protocol='grpc', no_metrics=True),
                env={
                    'OTEL_EXPORTER_OTLP_TRACES_HEADERS': '',
                    'OTEL_EXPORTER_OTLP_HEADERS': 'x-scope-orgid=tenant;inactive',
                },
            )
        # Transport security matches the same HTTP empty-override vs gRPC fallback rules
        from rocketride.otelbridge.config import InsecureTransportError, validate_transport_security

        validate_transport_security(
            OtelConfig(endpoint='http://collector.example.com:4318', protocol='http', no_metrics=True),
            env={
                'OTEL_EXPORTER_OTLP_TRACES_HEADERS': '',
                'OTEL_EXPORTER_OTLP_HEADERS': '%41uthorization=Bearer%20dummy',
            },
        )
        with pytest.raises(InsecureTransportError):
            validate_transport_security(
                OtelConfig(endpoint='http://collector.example.com:4317', protocol='grpc', no_metrics=True),
                env={
                    'OTEL_EXPORTER_OTLP_TRACES_HEADERS': '',
                    'OTEL_EXPORTER_OTLP_HEADERS': '%41uthorization=Bearer%20dummy',
                },
            )
        # Absent signal header var still falls back to and validates the generic env var
        with pytest.raises(InvalidOtelHeadersError):
            validate_env_headers(
                OtelConfig(endpoint='http://127.0.0.1:4318', no_metrics=True),
                env={'OTEL_EXPORTER_OTLP_HEADERS': 'x-scope-orgid=tenant;inactive'},
            )
        # Unused exporter's headers are skipped when with_meter=False or with_tracer=False
        validate_env_headers(
            cfg,
            env={'OTEL_EXPORTER_OTLP_METRICS_HEADERS': 'x-api-key=a;secret'},
            with_meter=False,
        )
        validate_env_headers(
            cfg,
            env={'OTEL_EXPORTER_OTLP_TRACES_HEADERS': 'x-api-key=a;secret'},
            with_tracer=False,
        )

    def test_header_name_detail_never_echoes_values_or_control_char_names(self):
        from rocketride.otelbridge.config import _header_name_detail

        assert _header_name_detail('Authorization=Bearer super;secret') == " (header 'Authorization')"
        assert _header_name_detail('x-api-key=value-secret') == " (header 'x-api-key')"
        assert _header_name_detail('secret-without-equals') == ''
        assert _header_name_detail('bad%00name=secret') == ''
        assert _header_name_detail('bad%0aname=secret') == ''
        assert _header_name_detail('bad\x07name=secret') == ''
        assert _header_name_detail('bad space=secret') == ''
        assert _header_name_detail('=secret') == ''


class TestStopCancelsHungConnect:
    """R15-C05-05-b1: stop_event must interrupt a hanging connect() promptly and flush spans."""

    @pytest.mark.asyncio
    async def test_stop_interrupts_hung_reconnect_and_closes_spans(self):
        connect_started = asyncio.Event()
        connect_cancelled = False

        class HangingReconnectClient(FakeClient):
            async def connect(self):
                nonlocal connect_cancelled
                self.connect_calls += 1
                connect_started.set()
                try:
                    await asyncio.sleep(60)
                except asyncio.CancelledError:
                    connect_cancelled = True
                    raise

        client = HangingReconnectClient(connected=True)
        stop_event = asyncio.Event()
        mapper = FakeMapper()
        flushed = False

        def shutdown():
            nonlocal flushed
            flushed = True

        task = asyncio.create_task(
            run_bridge(
                client,
                OtelConfig(no_metrics=True),
                mapper_factory=lambda: mapper,
                shutdown_fn=shutdown,
                stop_event=stop_event,
                install_signal_handlers=False,
                poll_interval=0.01,
            )
        )
        await _wait_until(lambda: client.monitor_calls)
        client._connected = False
        await asyncio.wait_for(connect_started.wait(), timeout=2.0)

        stop_event.set()
        rc = await asyncio.wait_for(task, timeout=2.0)
        assert rc == 0
        assert connect_cancelled is True
        assert mapper.closed is True
        assert flushed is True

    @pytest.mark.asyncio
    async def test_stop_interrupts_hung_startup_connect(self):
        connect_started = asyncio.Event()

        class HangingStartupClient(FakeClient):
            async def connect(self):
                self.connect_calls += 1
                connect_started.set()
                await asyncio.sleep(60)

        client = HangingStartupClient(connected=False)
        stop_event = asyncio.Event()
        mapper = FakeMapper()

        task = asyncio.create_task(
            run_bridge(
                client,
                OtelConfig(no_metrics=True),
                mapper_factory=lambda: mapper,
                shutdown_fn=lambda: None,
                stop_event=stop_event,
                install_signal_handlers=False,
            )
        )
        await asyncio.wait_for(connect_started.wait(), timeout=2.0)
        stop_event.set()
        rc = await asyncio.wait_for(task, timeout=2.0)
        assert rc == 0
        assert mapper.closed is True

    @pytest.mark.asyncio
    async def test_await_or_stop_propagates_caller_cancellation_during_cleanup(self):
        from rocketride.otelbridge.bridge import _await_or_stop

        in_cleanup = asyncio.Event()
        release_cleanup = asyncio.Event()

        class SlowCancelStopEvent(asyncio.Event):
            async def wait(self):
                try:
                    await super().wait()
                except asyncio.CancelledError:
                    in_cleanup.set()
                    await release_cleanup.wait()
                    raise

        async def fast_op():
            return None

        stop_event = SlowCancelStopEvent()
        runner = asyncio.create_task(_await_or_stop(fast_op(), stop_event))
        await asyncio.wait_for(in_cleanup.wait(), timeout=2.0)

        runner.cancel()
        release_cleanup.set()
        with pytest.raises(asyncio.CancelledError):
            await asyncio.wait_for(runner, timeout=2.0)


class TestOtelLogRedaction:
    """Export error logs and bridge stderr never leak signed query strings or URL userinfo."""

    def test_scrub_urls_redacts_query_and_userinfo_without_crossing_query_or_fragment(self):
        from rocketride.otelbridge.setup import scrub_urls

        # Signed urllib3 relative path (report repro shape)
        assert (
            scrub_urls(
                "Transient error HTTPConnectionPool(host='127.0.0.1', port=1): "
                'Max retries exceeded with url: /otel?sig=qa-r14-secret/v1/traces (Caused by NewConnectionError)'
            )
            == "Transient error HTTPConnectionPool(host='127.0.0.1', port=1): "
            'Max retries exceeded with url: /otel?<redacted> (Caused by NewConnectionError)'
        )

        # Pathless URL with '@' in query string must keep host intact and redact query only
        assert (
            scrub_urls('export failed for https://collector.example.com:4318?email=alice@example.com&sig=s3cr3t')
            == 'export failed for https://collector.example.com:4318?<redacted>'
        )

        # Pathless URL with BOTH userinfo and '@' in query string
        assert (
            scrub_urls('https://admin:p@ss@collector.example.com:4318?email=alice@example.com&sig=s3cr3t')
            == 'https://<redacted>@collector.example.com:4318?<redacted>'
        )

        # Pathless URL with '@' in fragment must not mis-redact host as userinfo
        assert (
            scrub_urls('https://collector.example.com:4318#frag@ment') == 'https://collector.example.com:4318#frag@ment'
        )

        # Idempotent on already-redacted URLs and leaves normal prose question marks untouched
        already = 'endpoint http://<redacted>@127.0.0.1:4318/otel?<redacted> failed? yes'
        assert scrub_urls(already) == already

        # Query parameters containing valid RFC 3986 parens must not leak trailing parameters
        assert (
            scrub_urls('https://collector.example/otel?tag=(prod)&api_key=DEMO')
            == 'https://collector.example/otel?<redacted>'
        )
        assert (
            scrub_urls('(https://collector.example/otel?tag=(prod)&api_key=DEMO)')
            == '(https://collector.example/otel?<redacted>)'
        )
        assert (
            scrub_urls('(https://collector.example/otel?sig=secret)') == '(https://collector.example/otel?<redacted>)'
        )

        # Apostrophes inside URL userinfo must still be redacted while single-quoted URLs do not bleed
        assert scrub_urls("https://user:p'w@collector.example/otel") == 'https://<redacted>@collector.example/otel'
        assert (
            scrub_urls("url='https://collector.example:4318',email='a@b.example'")
            == "url='https://collector.example:4318',email='a@b.example'"
        )
        assert (
            scrub_urls('first https://u1:p1@a.example/x?k=1 and second https://u2:p2@b.example/y?k=2')
            == 'first https://<redacted>@a.example/x?<redacted> and second https://<redacted>@b.example/y?<redacted>'
        )

        # Long alphabetic hostname must scan linearly without quadratic backtracking
        long_url = 'https://user@' + 'a' * 32000 + '.example/otel'
        assert scrub_urls(long_url) == 'https://<redacted>@' + 'a' * 32000 + '.example/otel'

    def test_log_filter_scrubs_exporter_args_and_exc_info_and_ignores_other_loggers(self):
        import io
        import logging

        from rocketride.otelbridge.setup import _OTEL_LOG_FILTER, install_otel_log_redaction

        install_otel_log_redaction()
        # Idempotent: calling twice does not duplicate filter entries
        install_otel_log_redaction()
        otel_logger = logging.getLogger('opentelemetry.exporter.otlp.proto.http.trace_exporter')
        assert otel_logger.filters.count(_OTEL_LOG_FILTER) == 1

        buf = io.StringIO()
        handler = logging.StreamHandler(buf)
        otel_logger.addHandler(handler)
        prev_propagate = otel_logger.propagate
        otel_logger.propagate = False
        try:
            otel_logger.warning(
                'Transient error %s encountered while exporting spans batch, retrying in %.2fs.',
                RuntimeError('Max retries exceeded with url: /otel?sig=secret-123/v1/traces (%20)'),
                0.95,
            )
            try:
                raise RuntimeError('POST https://user:pw@collector.local:4318?sig=secret-456 failed')
            except RuntimeError:
                otel_logger.exception('export exception')
        finally:
            otel_logger.removeHandler(handler)
            otel_logger.propagate = prev_propagate

        logged = buf.getvalue()
        assert 'secret-123' not in logged
        assert 'secret-456' not in logged
        assert 'user:pw' not in logged
        assert '/otel?<redacted>' in logged
        assert 'retrying in 0.95s.' in logged
        assert 'https://<redacted>@collector.local:4318?<redacted>' in logged

        # Unrelated loggers are untouched even if the filter runs on a shared handler
        other_buf = io.StringIO()
        other_handler = logging.StreamHandler(other_buf)
        other_handler.addFilter(_OTEL_LOG_FILTER)
        other_logger = logging.getLogger('unrelated.app.logger')
        other_logger.addHandler(other_handler)
        other_prev = other_logger.propagate
        other_logger.propagate = False
        try:
            other_logger.warning('keep https://example.com?keep=1 verbatim')
        finally:
            other_logger.removeHandler(other_handler)
            other_logger.propagate = other_prev
        assert 'keep=1' in other_buf.getvalue()

    def test_replace_query_handles_long_trailing_delimiters_in_linear_time(self):
        """Long runs of trailing unbalanced closing delimiters are redacted in linear time while preserving balance.

        Counts the reads of the query text instead of timing the call: one pass of character reads and
        a fixed number of ``count`` scans, whatever the length of the run.
        """
        from rocketride.otelbridge.setup import _URL_QUERY_RE, _replace_query, scrub_urls

        many_parens = '/v1/traces?sig=demo' + (')' * 20000)
        assert scrub_urls(many_parens) == '/v1/traces?<redacted>' + (')' * 20000)

        reads = {'index': 0, 'count': 0}

        class CountedText(str):
            """Query text that counts each character read and each ``count`` scan."""

            def __getitem__(self, key):
                if isinstance(key, slice):
                    return CountedText(super().__getitem__(key))
                reads['index'] += 1
                return super().__getitem__(key)

            def count(self, *args):
                reads['count'] += 1
                return super().count(*args)

        class CountedMatch:
            """A match whose text is ``CountedText``, as ``_URL_QUERY_RE.sub`` hands ``_replace_query`` one."""

            def __init__(self, text):
                self._text = CountedText(text)

            def group(self, index=0):
                return self._text

        for run in (2_000, 20_000):
            reads.update(index=0, count=0)
            query = _URL_QUERY_RE.search('/v1/traces?sig=demo' + (')' * run)).group(0)
            assert _replace_query(CountedMatch(query)) == '?<redacted>' + (')' * run)
            # One read per trailing delimiter (plus the one that stops the walk), four scans in all
            assert reads['index'] <= run + 2, reads
            assert reads['count'] == 4, reads

        # Balanced query delimiters stay inside the redacted span; unbalanced trailing ones stay outside
        assert scrub_urls('see (/v1/traces?f=(a)&k=[1])') == 'see (/v1/traces?<redacted>)'
        assert scrub_urls('see [/v1/traces?f=(a)&k=[1]]') == 'see [/v1/traces?<redacted>]'
