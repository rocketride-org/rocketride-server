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
Unit tests for rocketride.otelbridge.setup (provider/exporter construction).

Covers OTLP endpoint semantics (base URL + per-signal path appending, env var
fallbacks), header pass-through, provider construction, the lazy-import
guarantee (module import never requires the 'otel' extra, verified in a
subprocess with opentelemetry blocked), and the gRPC-extra error path.

Both halves of the 'otel' extra — the SDK and the OTLP/HTTP exporter — are
REQUIRED dependencies of this module and imported unconditionally. They are
declared in tests/requirements.txt, which the client-python:setup-test-deps
build step installs into the engine interpreter before this suite runs, and for
a source checkout by the 'dev'/'test' extras of
packages/client-python/pyproject.toml. A missing dependency must fail
collection here: the previous importorskip guards meant an environment
carrying opentelemetry-api/sdk without the exporter (or neither) quietly
dropped this file's coverage while CI stayed green.
"""

import os
import subprocess
import sys
from dataclasses import dataclass, field
from pathlib import Path
from typing import Dict, Optional

import pytest

# Imported for its side effect of proving the OTLP/HTTP exporter is installed:
# the tests below reach it through rocketride.otelbridge.setup's lazy imports,
# where an absent exporter surfaces as OtelNotInstalledError rather than as a
# collection error naming the missing package.
import opentelemetry.exporter.otlp.proto.http  # noqa: F401 - dependency assertion
from rocketride.otelbridge.setup import (
    InsecureTransportError,
    OtelNotInstalledError,
    _build_metric_exporter,
    _build_span_exporter,
    _no_redirect_session,
    _resolve_endpoint,
    build_providers,
    missing_otel_message,
)

SRC_DIR = Path(__file__).parent.parent / 'src'


@dataclass
class BridgeConfigStub:
    """Minimal stand-in matching the OtelConfig attribute surface."""

    endpoint: Optional[str] = None
    protocol: str = 'http'
    service_name: str = 'rocketride-engine'
    include_content: bool = False
    no_metrics: bool = False
    headers: Dict[str, str] = field(default_factory=dict)
    allow_insecure: bool = False


def _exporter_headers(exporter):
    """Headers an OTLP/HTTP exporter sends (1.45 moved them onto ``_client``)."""
    client = getattr(exporter, '_client', None)
    return dict(client._headers if client is not None else exporter._headers)


def _exporter_session(exporter):
    """The requests session an OTLP/HTTP exporter posts through, across versions."""
    client = getattr(exporter, '_client', None)
    return client._transport._session if client is not None else exporter._session


# =========================================================================
# ENDPOINT SEMANTICS
# =========================================================================


def test_resolve_endpoint_appends_signal_path():
    assert _resolve_endpoint('http://localhost:4318', 'v1/traces') == 'http://localhost:4318/v1/traces'


def test_resolve_endpoint_tolerates_trailing_slash():
    assert _resolve_endpoint('http://localhost:4318/', 'v1/traces') == 'http://localhost:4318/v1/traces'


def test_resolve_endpoint_keeps_full_signal_path_verbatim():
    full = 'http://localhost:4318/v1/traces'
    assert _resolve_endpoint(full, 'v1/traces') == full


def test_resolve_endpoint_supports_vendor_base_paths():
    """Langfuse/LangSmith users paste base ingest URLs; the signal path is appended."""
    assert (
        _resolve_endpoint('https://cloud.langfuse.com/api/public/otel', 'v1/traces')
        == 'https://cloud.langfuse.com/api/public/otel/v1/traces'
    )
    assert (
        _resolve_endpoint('https://api.smith.langchain.com/otel', 'v1/traces')
        == 'https://api.smith.langchain.com/otel/v1/traces'
    )


def test_resolve_endpoint_preserves_query_and_fragment():
    """Per-signal paths are appended to the URL path before any query string or fragment."""
    assert (
        _resolve_endpoint('http://127.0.0.1:14390/otel?sig=abc', 'v1/traces')
        == 'http://127.0.0.1:14390/otel/v1/traces?sig=abc'
    )
    assert (
        _resolve_endpoint('http://127.0.0.1:14390/otel/?sig=abc#frag', 'v1/metrics')
        == 'http://127.0.0.1:14390/otel/v1/metrics?sig=abc#frag'
    )
    assert (
        _resolve_endpoint('http://127.0.0.1:14390/otel/v1/traces?sig=abc', 'v1/traces')
        == 'http://127.0.0.1:14390/otel/v1/traces?sig=abc'
    )
    assert (
        _resolve_endpoint('http://127.0.0.1:14390?sig=abc', 'v1/traces') == 'http://127.0.0.1:14390/v1/traces?sig=abc'
    )


def test_partial_install_missing_http_exporter_raises_friendly_hint(monkeypatch):
    """api/sdk present but exporter absent must raise OtelNotInstalledError, not ModuleNotFoundError."""
    # A None entry in sys.modules makes 'import x' raise ImportError — the
    # standard way to simulate the partial install CI exhibits (api/sdk pulled
    # in transitively, exporter package absent).
    monkeypatch.setitem(sys.modules, 'opentelemetry.exporter.otlp.proto.http.trace_exporter', None)
    monkeypatch.setitem(sys.modules, 'opentelemetry.exporter.otlp.proto.http', None)

    with pytest.raises(OtelNotInstalledError, match=r'rocketride\[otel\]'):
        _build_span_exporter(BridgeConfigStub(endpoint='http://collector:4318'))


def test_span_exporter_uses_config_endpoint_and_headers():
    config = BridgeConfigStub(endpoint='http://collector:4318', headers={'x-api-key': 'k1'})
    exporter = _build_span_exporter(config)
    assert exporter._endpoint == 'http://collector:4318/v1/traces'
    assert _exporter_headers(exporter)['x-api-key'] == 'k1'


def test_grpc_exporters_receive_lowercase_header_keys(monkeypatch):
    """HTTP/2 gRPC metadata rejects uppercase keys; exporter headers must be lowercased."""
    from types import SimpleNamespace

    received = []

    class _FakeGrpcExporter:
        def __init__(self, endpoint=None, headers=None):
            received.append((endpoint, headers))

    monkeypatch.setitem(
        sys.modules,
        'opentelemetry.exporter.otlp.proto.grpc.trace_exporter',
        SimpleNamespace(OTLPSpanExporter=_FakeGrpcExporter),
    )
    monkeypatch.setitem(
        sys.modules,
        'opentelemetry.exporter.otlp.proto.grpc.metric_exporter',
        SimpleNamespace(OTLPMetricExporter=_FakeGrpcExporter),
    )

    config = BridgeConfigStub(
        endpoint='http://127.0.0.1:4317',
        protocol='grpc',
        headers={'authorization': 'Basic first', 'Authorization': 'Basic second', 'Langsmith-Project': 'my-proj'},
    )
    _build_span_exporter(config)
    _build_metric_exporter(config)

    expected = {'authorization': 'Basic second', 'langsmith-project': 'my-proj'}
    assert received == [
        ('http://127.0.0.1:4317', expected),
        ('http://127.0.0.1:4317', expected),
    ]


def test_metric_exporter_uses_config_endpoint():
    config = BridgeConfigStub(endpoint='http://collector:4318')
    exporter = _build_metric_exporter(config)
    assert exporter._endpoint == 'http://collector:4318/v1/metrics'


def test_env_endpoint_honored_when_config_endpoint_absent(monkeypatch):
    """OTEL_EXPORTER_OTLP_ENDPOINT is a base URL; the exporter appends the signal path."""
    monkeypatch.setenv('OTEL_EXPORTER_OTLP_ENDPOINT', 'http://envhost:4318')
    monkeypatch.delenv('OTEL_EXPORTER_OTLP_TRACES_ENDPOINT', raising=False)
    exporter = _build_span_exporter(BridgeConfigStub(endpoint=None))
    assert exporter._endpoint == 'http://envhost:4318/v1/traces'


def test_signal_specific_env_endpoint_honored_when_config_endpoint_absent(monkeypatch):
    """The standard signal-specific env var is used verbatim by the SDK exporter."""
    monkeypatch.delenv('OTEL_EXPORTER_OTLP_ENDPOINT', raising=False)
    monkeypatch.setenv('OTEL_EXPORTER_OTLP_TRACES_ENDPOINT', 'http://traces.example:4318/v1/traces')
    exporter = _build_span_exporter(BridgeConfigStub(endpoint=None))
    assert exporter._endpoint == 'http://traces.example:4318/v1/traces'


def test_env_headers_honored_when_config_headers_absent(monkeypatch):
    monkeypatch.delenv('OTEL_EXPORTER_OTLP_TRACES_HEADERS', raising=False)
    monkeypatch.setenv('OTEL_EXPORTER_OTLP_HEADERS', 'x-api-key=abc123')
    exporter = _build_span_exporter(BridgeConfigStub(endpoint='http://collector:4318'))
    assert _exporter_headers(exporter).get('x-api-key') == 'abc123'


# ---------------------------------------------------------------------------
# Header precedence matrix: --headers > signal-specific env > generic env.
# Only explicit --headers may become constructor headers; env-var resolution
# is the SDK exporters' job, so the signal-specific variables keep their
# spec-defined precedence over the generic one.
# ---------------------------------------------------------------------------


def _config_from_cli(headers_arg):
    """Resolve an OtelConfig exactly as the CLI does (no env pre-parsing)."""
    from types import SimpleNamespace

    from rocketride.otelbridge.config import OtelConfig

    return OtelConfig.from_args_env(
        SimpleNamespace(endpoint='http://collector:4318', headers=headers_arg),
        env=os.environ,
    )


def test_generic_env_headers_reach_exporter_via_sdk_not_config(monkeypatch):
    """Generic env only: config carries no headers; the SDK resolves the env var."""
    monkeypatch.delenv('OTEL_EXPORTER_OTLP_TRACES_HEADERS', raising=False)
    monkeypatch.setenv('OTEL_EXPORTER_OTLP_HEADERS', 'x-api-key=generic')
    config = _config_from_cli(None)
    assert config.headers == {}
    exporter = _build_span_exporter(config)
    assert _exporter_headers(exporter).get('x-api-key') == 'generic'


def test_signal_specific_env_headers_beat_generic_env(monkeypatch):
    """Signal env present: the SDK's per-signal precedence must win (it would
    be defeated if the generic env var were passed as explicit headers).
    """
    monkeypatch.setenv('OTEL_EXPORTER_OTLP_HEADERS', 'x-api-key=generic')
    monkeypatch.setenv('OTEL_EXPORTER_OTLP_TRACES_HEADERS', 'x-api-key=traces-specific')
    exporter = _build_span_exporter(_config_from_cli(None))
    assert _exporter_headers(exporter).get('x-api-key') == 'traces-specific'


def test_signal_specific_metrics_env_headers_beat_generic_env(monkeypatch):
    monkeypatch.setenv('OTEL_EXPORTER_OTLP_HEADERS', 'x-api-key=generic')
    monkeypatch.setenv('OTEL_EXPORTER_OTLP_METRICS_HEADERS', 'x-api-key=metrics-specific')
    exporter = _build_metric_exporter(_config_from_cli(None))
    assert _exporter_headers(exporter).get('x-api-key') == 'metrics-specific'


def test_cli_headers_flag_beats_all_header_env_vars(monkeypatch):
    """Explicit --headers is the one case that becomes constructor headers."""
    monkeypatch.setenv('OTEL_EXPORTER_OTLP_HEADERS', 'x-api-key=generic')
    monkeypatch.setenv('OTEL_EXPORTER_OTLP_TRACES_HEADERS', 'x-api-key=traces-specific')
    exporter = _build_span_exporter(_config_from_cli('x-api-key=explicit'))
    assert _exporter_headers(exporter).get('x-api-key') == 'explicit'


def test_cli_headers_replace_ambient_env_headers_on_http(monkeypatch):
    """Explicit --headers replaces both generic and signal-specific OTEL_EXPORTER_OTLP_*HEADERS on HTTP."""
    monkeypatch.delenv('OTEL_EXPORTER_OTLP_TRACES_COMPRESSION', raising=False)
    monkeypatch.delenv('OTEL_EXPORTER_OTLP_METRICS_COMPRESSION', raising=False)
    monkeypatch.setenv('OTEL_EXPORTER_OTLP_COMPRESSION', 'gzip')

    # Case 1: generic OTEL_EXPORTER_OTLP_HEADERS only (signal-specific vars unset)
    monkeypatch.delenv('OTEL_EXPORTER_OTLP_TRACES_HEADERS', raising=False)
    monkeypatch.delenv('OTEL_EXPORTER_OTLP_METRICS_HEADERS', raising=False)
    monkeypatch.setenv('OTEL_EXPORTER_OTLP_HEADERS', 'x-gen=1,Authorization=Basic dXNlcjpwYXNz')

    config = _config_from_cli('x-which=cli')
    for hdrs in (
        _exporter_headers(_build_span_exporter(config)),
        _exporter_headers(_build_metric_exporter(config)),
    ):
        assert hdrs.get('x-which') == 'cli'
        assert 'authorization' not in hdrs
        assert 'x-gen' not in hdrs
        assert hdrs.get('content-type') == 'application/x-protobuf'
        assert hdrs.get('content-encoding') == 'gzip'
        assert 'user-agent' in hdrs

    # Case 2: signal-specific header vars set alongside generic
    monkeypatch.setenv('OTEL_EXPORTER_OTLP_TRACES_HEADERS', 'x-which=traces,x-trace-secret=s1')
    monkeypatch.setenv('OTEL_EXPORTER_OTLP_METRICS_HEADERS', 'x-which=metrics,x-metric-secret=s2')

    for hdrs in (
        _exporter_headers(_build_span_exporter(config)),
        _exporter_headers(_build_metric_exporter(config)),
    ):
        assert hdrs.get('x-which') == 'cli'
        assert 'x-trace-secret' not in hdrs
        assert 'x-metric-secret' not in hdrs
        assert 'authorization' not in hdrs
        assert hdrs.get('content-type') == 'application/x-protobuf'
        assert hdrs.get('content-encoding') == 'gzip'


class _UnknownLayoutExporter:
    """No ``_client`` and no ``_headers``: a header layout ``_replace_http_headers`` does not know."""


class _ClientWithoutHeaders:
    """Has a ``_client`` whose header dict is missing: also an unknown layout."""

    def __init__(self):
        self._client = object()


_AMBIENT_HEADER_VARS = (
    'OTEL_EXPORTER_OTLP_HEADERS',
    'OTEL_EXPORTER_OTLP_TRACES_HEADERS',
    'OTEL_EXPORTER_OTLP_METRICS_HEADERS',
)


@pytest.mark.parametrize('exporter_cls', [_UnknownLayoutExporter, _ClientWithoutHeaders])
@pytest.mark.parametrize('env_var', _AMBIENT_HEADER_VARS)
def test_replace_http_headers_refuses_unrecognized_layout_when_ambient_env_set(monkeypatch, env_var, exporter_cls):
    """An unknown header layout with ambient OTLP header env set raises instead of exporting them."""
    from rocketride.otelbridge.setup import _replace_http_headers

    for var in _AMBIENT_HEADER_VARS:
        monkeypatch.delenv(var, raising=False)
    monkeypatch.setenv(env_var, 'Authorization=Basic eA==')

    with pytest.raises(RuntimeError, match='unrecognized header storage layout') as excinfo:
        _replace_http_headers(exporter_cls(), {'x-explicit': '1'})
    assert env_var in str(excinfo.value)


@pytest.mark.parametrize('exporter_cls', [_UnknownLayoutExporter, _ClientWithoutHeaders])
def test_replace_http_headers_unrecognized_layout_without_ambient_env_returns(monkeypatch, caplog, exporter_cls):
    """An unknown header layout with no ambient OTLP header env only warns: nothing could leak."""
    from rocketride.otelbridge.setup import _replace_http_headers

    for var in _AMBIENT_HEADER_VARS:
        monkeypatch.delenv(var, raising=False)

    with caplog.at_level('WARNING'):
        assert _replace_http_headers(exporter_cls(), {'x-explicit': '1'}) is None
    assert 'unrecognized header storage layout' in caplog.text


# =========================================================================
# PROVIDER CONSTRUCTION
# =========================================================================


def test_build_providers_returns_usable_tracer_meter_shutdown():
    config = BridgeConfigStub(endpoint='http://localhost:4318', no_metrics=True)
    tracer, meter, shutdown = build_providers(config)
    assert callable(shutdown)
    assert hasattr(tracer, 'start_span')
    # The meter must accept the instruments MetricsMapper creates.
    meter.create_up_down_counter('test.updown', unit='{object}')
    meter.create_gauge('test.gauge', unit='%')
    # no_metrics=True and no ended spans: shutdown flushes nothing and returns.
    shutdown()


def test_build_providers_sets_service_name_resource():
    config = BridgeConfigStub(endpoint='http://localhost:4318', service_name='my-bridge', no_metrics=True)
    tracer, _meter, shutdown = build_providers(config)
    resource = tracer.resource  # SDK tracer exposes its provider resource
    assert resource.attributes['service.name'] == 'my-bridge'
    shutdown()


def test_shutdown_shuts_down_meter_provider_even_when_tracer_shutdown_raises(monkeypatch):
    """A tracer flush failure must not lose the metrics flush (try/finally)."""
    import opentelemetry.sdk.metrics as metrics_sdk
    import opentelemetry.sdk.trace as trace_sdk

    calls = []

    class RaisingTracerProvider(trace_sdk.TracerProvider):
        def __init__(self, *args, **kwargs):
            # Keep the raising shutdown out of the SDK's atexit hook.
            kwargs.setdefault('shutdown_on_exit', False)
            super().__init__(*args, **kwargs)

        def shutdown(self):
            calls.append('tracer')
            raise RuntimeError('tracer shutdown boom')

    class RecordingMeterProvider(metrics_sdk.MeterProvider):
        def shutdown(self, timeout_millis=30_000):
            calls.append('meter')
            super().shutdown(timeout_millis=timeout_millis)

    # build_providers imports these names lazily at call time, so patching the
    # SDK modules' attributes injects the stubs without faking the SDK itself.
    monkeypatch.setattr(trace_sdk, 'TracerProvider', RaisingTracerProvider)
    monkeypatch.setattr(metrics_sdk, 'MeterProvider', RecordingMeterProvider)

    _tracer, _meter, shutdown = build_providers(BridgeConfigStub(endpoint='http://localhost:4318', no_metrics=True))
    with pytest.raises(RuntimeError, match='tracer shutdown boom'):
        shutdown()
    assert calls == ['tracer', 'meter']


def test_build_providers_skips_the_tracer_half_when_not_requested(monkeypatch):
    """with_tracer=False constructs no TracerProvider (hence no BatchSpanProcessor thread)."""
    import opentelemetry.sdk.trace as trace_sdk

    def _forbidden(*args, **kwargs):
        raise AssertionError('TracerProvider must not be constructed when with_tracer=False')

    monkeypatch.setattr(trace_sdk, 'TracerProvider', _forbidden)

    config = BridgeConfigStub(endpoint='http://localhost:4318', no_metrics=True)
    tracer, meter, shutdown = build_providers(config, with_tracer=False)
    assert tracer is None
    assert meter is not None
    # shutdown must cope with the half that was never built.
    shutdown()


def test_build_providers_skips_the_meter_half_when_not_requested(monkeypatch):
    """with_meter=False constructs neither a MeterProvider nor a metric exporter."""
    import opentelemetry.sdk.metrics as metrics_sdk

    import rocketride.otelbridge.setup as setup_module

    def _forbidden_provider(*args, **kwargs):
        raise AssertionError('MeterProvider must not be constructed when with_meter=False')

    def _forbidden_exporter(config):
        raise AssertionError('the metric exporter must not be built when with_meter=False')

    monkeypatch.setattr(metrics_sdk, 'MeterProvider', _forbidden_provider)
    monkeypatch.setattr(setup_module, '_build_metric_exporter', _forbidden_exporter)

    # no_metrics=False, so the metric half would otherwise be fully built.
    # A malformed metrics-only header must not abort trace-only setup either.
    monkeypatch.setenv('OTEL_EXPORTER_OTLP_METRICS_HEADERS', 'x-api-key=bad;secret')
    config = BridgeConfigStub(endpoint='http://localhost:4318', no_metrics=False)
    tracer, meter, shutdown = build_providers(config, with_meter=False)
    assert meter is None
    assert hasattr(tracer, 'start_span')
    shutdown()


def test_build_providers_with_metrics_wires_a_periodic_reader(monkeypatch):
    """With no_metrics=False a periodic reader exports recorded measurements at shutdown."""
    import io

    from opentelemetry.sdk.metrics.export import ConsoleMetricExporter

    import rocketride.otelbridge.setup as setup_module

    buffer = io.StringIO()
    monkeypatch.setattr(setup_module, '_build_metric_exporter', lambda config: ConsoleMetricExporter(out=buffer))
    config = BridgeConfigStub(endpoint='http://localhost:4318', no_metrics=False)
    _tracer, meter, shutdown = build_providers(config)
    counter = meter.create_up_down_counter('test.counter', unit='{object}')
    counter.add(1, {'k': 'v'})
    shutdown()
    assert 'test.counter' in buffer.getvalue()


# =========================================================================
# MISSING-DEPENDENCY PATHS
# =========================================================================


def test_missing_otel_message_names_the_extra():
    assert "pip install 'rocketride[otel]'" in missing_otel_message()


def test_grpc_protocol_without_grpc_exporter_raises_install_hint(no_grpc_exporter):
    """Both gRPC exporter builders name the missing package instead of a raw ImportError."""
    config = BridgeConfigStub(endpoint='http://localhost:4317', protocol='grpc')
    with pytest.raises(OtelNotInstalledError, match='grpc'):
        _build_span_exporter(config)
    with pytest.raises(OtelNotInstalledError, match='grpc'):
        _build_metric_exporter(config)


_IMPORT_SAFETY_SCRIPT = """
import sys
from importlib.abc import MetaPathFinder


class _Blocker(MetaPathFinder):
    def find_spec(self, fullname, path=None, target=None):
        if fullname == 'opentelemetry' or fullname.startswith('opentelemetry.'):
            raise ImportError('opentelemetry blocked for import-safety test')
        return None


sys.meta_path.insert(0, _Blocker())
for name in list(sys.modules):
    if name.startswith('opentelemetry'):
        del sys.modules[name]

import rocketride.otelbridge  # must import without the 'otel' extra
from rocketride.otelbridge.mapper import FlowSpanMapper
from rocketride.otelbridge.setup import OtelNotInstalledError, build_providers


class Cfg:
    endpoint = None
    protocol = 'http'
    service_name = 's'
    include_content = False
    no_metrics = True
    headers = {}


try:
    build_providers(Cfg())
except OtelNotInstalledError as exc:
    assert "rocketride[otel]" in str(exc), str(exc)
else:
    raise SystemExit('build_providers did not raise OtelNotInstalledError')

try:
    FlowSpanMapper(None)
except OtelNotInstalledError:
    pass
else:
    raise SystemExit('FlowSpanMapper did not raise OtelNotInstalledError')

print('IMPORT_SAFE_OK')
"""


def test_module_import_is_safe_without_otel_extra():
    """The otelbridge package must import (and fail helpfully) without the extra."""
    env = dict(os.environ)
    env['PYTHONPATH'] = str(SRC_DIR)
    result = subprocess.run(
        [sys.executable, '-c', _IMPORT_SAFETY_SCRIPT],
        capture_output=True,
        text=True,
        timeout=120,
        env=env,
    )
    assert result.returncode == 0, f'stdout={result.stdout!r} stderr={result.stderr!r}'
    assert 'IMPORT_SAFE_OK' in result.stdout


# =========================================================================
# TRANSPORT SECURITY (CodeRabbit round 2)
# =========================================================================


def test_http_exporters_do_not_follow_redirects(monkeypatch):
    """A 3xx must not replay custom credential headers to the redirect target."""
    import requests

    sent = {}

    def recording_send(self, request, **kwargs):
        sent.update(kwargs)
        return 'response'

    # Patch the BASE class: _NoRedirectSession.send delegates to it, so this
    # records exactly what the session asks requests to do.
    monkeypatch.setattr(requests.Session, 'send', recording_send)

    session = _no_redirect_session()
    # Whatever the caller (or requests' own default) asks for is overridden.
    session.send(object(), allow_redirects=True)

    assert sent['allow_redirects'] is False


def test_span_exporter_gets_a_non_redirecting_session():
    exporter = _build_span_exporter(BridgeConfigStub(endpoint='https://collector:4318'))
    assert type(_exporter_session(exporter)).__name__ == '_NoRedirectSession'


def test_metric_exporter_gets_a_non_redirecting_session():
    exporter = _build_metric_exporter(BridgeConfigStub(endpoint='https://collector:4318'))
    assert type(_exporter_session(exporter)).__name__ == '_NoRedirectSession'


def test_build_providers_refuses_cleartext_credentials(monkeypatch):
    monkeypatch.delenv('OTEL_EXPORTER_OTLP_HEADERS', raising=False)
    config = BridgeConfigStub(endpoint='http://collector.example:4318', headers={'x-api-key': 'k'})
    with pytest.raises(InsecureTransportError) as excinfo:
        build_providers(config)
    # The refusal names the header, never its value.
    assert 'x-api-key' in str(excinfo.value)
    assert 'k' == config.headers['x-api-key']
    assert "'k'" not in str(excinfo.value)


def test_build_providers_allows_cleartext_credentials_with_opt_in(monkeypatch):
    monkeypatch.delenv('OTEL_EXPORTER_OTLP_HEADERS', raising=False)
    config = BridgeConfigStub(
        endpoint='http://collector.example:4318',
        headers={'x-api-key': 'k'},
        allow_insecure=True,
    )
    _tracer, _meter, shutdown = build_providers(config)
    shutdown()


def test_build_providers_shuts_down_tracer_when_metric_setup_fails(monkeypatch):
    """A metric-setup failure must not leak the BatchSpanProcessor worker."""
    from rocketride.otelbridge import setup as setup_module

    shut_down = []

    def boom(config):
        raise OtelNotInstalledError('no metric exporter')

    monkeypatch.setattr(setup_module, '_build_metric_exporter', boom)

    from opentelemetry.sdk.trace import TracerProvider

    original_shutdown = TracerProvider.shutdown

    def recording_shutdown(self):
        shut_down.append(self)
        return original_shutdown(self)

    monkeypatch.setattr(TracerProvider, 'shutdown', recording_shutdown)

    with pytest.raises(OtelNotInstalledError):
        build_providers(BridgeConfigStub(endpoint='https://collector:4318'))

    assert len(shut_down) == 1, 'tracer provider was left running after metric setup failed'


def test_http_exporters_preserve_compression_encoding_over_conflicting_explicit_header(monkeypatch):
    """Explicit Content-Encoding headers must not mislabel compressed OTLP/HTTP payloads."""
    monkeypatch.setenv('OTEL_EXPORTER_OTLP_COMPRESSION', 'gzip')
    config = BridgeConfigStub(
        endpoint='https://collector:4318',
        headers={'Content-Encoding': 'identity', 'x-api-key': 'k1'},
    )
    for builder in (_build_span_exporter, _build_metric_exporter):
        exporter = builder(config)
        hdrs = _exporter_headers(exporter)
        encoding_keys = [k for k in hdrs if k.lower() == 'content-encoding']
        assert encoding_keys == ['content-encoding']
        assert hdrs['content-encoding'] == 'gzip'
        assert hdrs['x-api-key'] == 'k1'
