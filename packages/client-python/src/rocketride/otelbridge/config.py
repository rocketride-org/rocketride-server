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
Configuration for the RocketRide OpenTelemetry bridge.

This module provides the OtelConfig dataclass consumed by the bridge run loop
(``rocketride.otelbridge.bridge``) and the OTLP provider setup
(``rocketride.otelbridge.setup``). Configuration is resolved with the
precedence: explicit CLI arguments > standard ``OTEL_*`` environment
variables > built-in defaults.

Endpoint and header ENVIRONMENT variables are deliberately NOT resolved here.
Only the explicit CLI flags (``--endpoint``, ``--headers``) become constructor
arguments of the OTLP exporters; everything else is left to the OpenTelemetry
SDK so its spec-defined precedence survives intact:

    - OTEL_EXPORTER_OTLP_ENDPOINT / _TRACES_ENDPOINT / _METRICS_ENDPOINT:
      pre-reading the generic variable here and handing it to both exporters
      would turn it into an explicit endpoint that silently overrides the
      signal-specific ones, inverting the OTLP spec order. Left unset, the
      SDK treats the generic variable as a base URL (appending ``/v1/traces``
      / ``/v1/metrics``), uses the signal-specific variables verbatim and in
      preference to it, and falls back to ``http://localhost:4318``
      (http/protobuf) or ``localhost:4317`` (gRPC).
    - OTEL_EXPORTER_OTLP_HEADERS / _TRACES_HEADERS / _METRICS_HEADERS:
      comma-separated ``key=value`` pairs sent with every OTLP export request
      (e.g. ``Authorization=Basic <b64>`` for Langfuse or
      ``x-api-key=<key>,Langsmith-Project=<proj>`` for LangSmith), resolved by
      the SDK for the same reason. An explicit ``--headers`` overrides them.

The one environment variable read here is OTEL_SERVICE_NAME, which has no
signal-specific counterpart and no SDK-side CLI equivalent.

The variables above ARE read back — read-only, never forwarded — by
:func:`validate_transport_security`, which refuses to start the bridge when
credential-bearing OTLP headers, or credentials in the endpoint URL itself
(userinfo, a credential-named query parameter), would be shipped in
cleartext to a non-loopback ``http://`` (or insecure gRPC) collector. ``--insecure`` /
``ROCKETRIDE_OTEL_ALLOW_INSECURE=1`` is the explicit opt-out.

This module intentionally imports nothing from ``opentelemetry`` so it is
importable without the ``rocketride[otel]`` extra installed.

Components:
    OtelConfig: Bridge configuration dataclass with from_args_env resolution
    parse_headers: Parser for comma-separated ``key=value`` header strings
    redact_endpoint: Strip credentials/query values from an endpoint for display
    endpoint_credential_locations: Where an endpoint URL carries a credential
    validate_transport_security: Cleartext-credential guard for OTLP exports
    InsecureTransportError: Raised by the guard
"""

import ipaddress
import os
import re
from dataclasses import dataclass, field
from typing import Any, Dict, List, Mapping, Optional, Tuple
from urllib.parse import parse_qsl, unquote, urlsplit

# Built-in defaults (OTLP over HTTP/protobuf; endpoint defaults are the
# OTLP exporters' own, so signal-specific OTEL_EXPORTER_OTLP_*_ENDPOINT
# environment variables stay effective when no endpoint is given here)
DEFAULT_PROTOCOL = 'http'
DEFAULT_SERVICE_NAME = 'rocketride-engine'

# The OTLP SDK's own fallbacks, mirrored here for the transport-security
# check and the CLI's startup line only; they are never passed to an exporter.
DEFAULT_HTTP_ENDPOINT = 'http://localhost:4318'
DEFAULT_GRPC_ENDPOINT = 'localhost:4317'

# Standard OpenTelemetry environment variable names. Endpoint and header
# variables are resolved by the SDK exporters (see from_args_env) and only
# READ here for the transport-security check and the CLI's startup line.
ENV_OTLP_ENDPOINT = 'OTEL_EXPORTER_OTLP_ENDPOINT'
ENV_OTLP_TRACES_ENDPOINT = 'OTEL_EXPORTER_OTLP_TRACES_ENDPOINT'
ENV_OTLP_METRICS_ENDPOINT = 'OTEL_EXPORTER_OTLP_METRICS_ENDPOINT'
ENV_OTLP_HEADERS = 'OTEL_EXPORTER_OTLP_HEADERS'
ENV_OTLP_TRACES_HEADERS = 'OTEL_EXPORTER_OTLP_TRACES_HEADERS'
ENV_OTLP_METRICS_HEADERS = 'OTEL_EXPORTER_OTLP_METRICS_HEADERS'
ENV_OTLP_INSECURE = 'OTEL_EXPORTER_OTLP_INSECURE'
ENV_OTLP_TRACES_INSECURE = 'OTEL_EXPORTER_OTLP_TRACES_INSECURE'
ENV_OTLP_METRICS_INSECURE = 'OTEL_EXPORTER_OTLP_METRICS_INSECURE'
ENV_SERVICE_NAME = 'OTEL_SERVICE_NAME'

# Opt-out for the cleartext-credential guard (equivalent to --insecure).
ENV_ALLOW_INSECURE = 'ROCKETRIDE_OTEL_ALLOW_INSECURE'

# Signals the bridge exports, with their endpoint/insecure env variables.
_SIGNALS: Tuple[Tuple[str, str, str], ...] = (
    ('traces', ENV_OTLP_TRACES_ENDPOINT, ENV_OTLP_TRACES_INSECURE),
    ('metrics', ENV_OTLP_METRICS_ENDPOINT, ENV_OTLP_METRICS_INSECURE),
)

# Substrings that mark a header name as credential-bearing. Matched
# case-insensitively against the header NAME only; values are never inspected,
# logged or echoed. Non-secret routing headers (e.g. 'Langsmith-Project') and
# tenant ids (Grafana Mimir/Tempo's 'X-Scope-OrgID') deliberately do not match.
# 'honeycomb-team' is Honeycomb's API key header, whose name says nothing of one.
CREDENTIAL_HEADER_HINTS = (
    'auth',
    'api-key',
    'apikey',
    'api_key',
    'token',
    'secret',
    'password',
    'passwd',
    'cookie',
    'credential',
    'signature',
    'honeycomb-team',
)

# Words that mark a name as credential-bearing only as a WHOLE word part (the
# name split on '-', '_', '.' and camelCase): 'key' for 'signoz-ingestion-key',
# 'X-License-Key', 'X-Insert-Key' and Google's '?key=', 'sig' for an Azure SAS
# URL's '?sig='. As substrings they would also match 'x-signal' or 'monkey'.
CREDENTIAL_NAME_PARTS = (
    'key',
    'sig',
)

# A name's word boundaries: any run of characters that is not a letter or a digit.
_NAME_SEPARATORS = re.compile(r'[^a-z0-9]+')

# A camelCase boundary (a lowercase letter or digit before a capital), made a separator before lowercasing.
_CAMEL_BOUNDARY = re.compile(r'(?<=[a-z0-9])(?=[A-Z])')

# Values accepted as "true" for the boolean env vars read here.
_TRUTHY = ('1', 'true', 'yes', 'on')


def parse_headers(headers_str: Optional[str]) -> Dict[str, str]:
    """
    Parse a comma-separated ``key=value`` header string into a dict.

    Follows the OTEL_EXPORTER_OTLP_HEADERS wire format: pairs are separated
    by commas and each pair is split on the FIRST ``=`` only, so values that
    themselves contain ``=`` (e.g. base64 padding in
    ``Authorization=Basic cGs6c2s=``) survive intact. Whitespace around keys
    and values is stripped; empty pairs and pairs without ``=`` are skipped.
    Values are passed through verbatim (no URL decoding).

    Args:
        headers_str: Raw header string, e.g. ``'a=1,x-api-key=abc'``.
            None or empty returns an empty dict.

    Returns:
        Dict[str, str]: Parsed header name/value pairs.
    """
    headers: Dict[str, str] = {}
    if not headers_str:
        return headers

    for pair in headers_str.split(','):
        pair = pair.strip()
        if not pair or '=' not in pair:
            continue
        key, value = pair.split('=', 1)
        key = key.strip()
        if key:
            headers[key] = value.strip()

    return headers


@dataclass
class OtelConfig:
    """
    Configuration for the OpenTelemetry bridge.

    Attributes:
        endpoint: OTLP endpoint base URL, or None to defer to the OTLP
            exporters' own environment/default semantics (including the
            signal-specific ``OTEL_EXPORTER_OTLP_TRACES_ENDPOINT`` /
            ``OTEL_EXPORTER_OTLP_METRICS_ENDPOINT`` variables). When set,
            signal paths (``/v1/traces``, ``/v1/metrics``) are appended by
            the exporter setup.
        protocol: OTLP transport, ``'http'`` (http/protobuf, default) or
            ``'grpc'`` (requires the optional grpc exporter package).
        service_name: Value for the ``service.name`` resource attribute.
        include_content: When True, pipeline payload content (trace data,
            lane payloads, results) is included in span attributes/events,
            subject to the mapper's size cap. Default False: no payload
            content reaches any span.
        no_metrics: When True, only traces are exported; apaevt_status_update
            snapshots are not mapped to OTel metrics.
        headers: Explicit extra headers sent with every OTLP export request
            (from ``--headers``). When empty, the exporters receive no
            explicit headers and the OTel SDK resolves the standard
            ``OTEL_EXPORTER_OTLP_*HEADERS`` environment variables itself.
        allow_insecure: When True, OTLP credentials (credential-bearing
            headers or endpoint-URL credentials) may be exported over
            cleartext transport to a non-loopback collector
            (from ``--insecure`` or ``ROCKETRIDE_OTEL_ALLOW_INSECURE``).
            Default False: :func:`validate_transport_security` refuses.
    """

    endpoint: Optional[str] = None
    protocol: str = DEFAULT_PROTOCOL
    service_name: str = DEFAULT_SERVICE_NAME
    include_content: bool = False
    no_metrics: bool = False
    headers: Dict[str, str] = field(default_factory=dict)
    allow_insecure: bool = False

    @classmethod
    def from_args_env(cls, args: Any, env: Optional[Mapping[str, str]] = None) -> 'OtelConfig':
        """
        Build an OtelConfig from parsed CLI arguments and the environment.

        Resolution precedence for each field: CLI argument (when present and
        non-empty) > standard ``OTEL_*`` environment variable > default.
        Missing attributes on ``args`` are treated as absent, so partial
        namespaces (e.g. in tests) work. Endpoint and headers are resolved
        from ``--endpoint`` / ``--headers`` only; their environment variables
        are left to the OTel SDK exporters so the signal-specific
        ``OTEL_EXPORTER_OTLP_TRACES_*`` / ``_METRICS_*`` variables keep their
        spec-defined precedence over the generic ones.

        Args:
            args: Parsed argparse namespace (or any object with optional
                ``endpoint``, ``protocol``, ``service_name``, ``headers``,
                ``include_content`` and ``no_metrics`` attributes).
            env: Environment mapping override; defaults to ``os.environ``.

        Returns:
            OtelConfig: Fully resolved bridge configuration.
        """
        environ: Mapping[str, str] = os.environ if env is None else env

        # Only an explicit --endpoint becomes a constructor endpoint. Reading
        # OTEL_EXPORTER_OTLP_ENDPOINT here and handing it to BOTH exporters
        # would make it an explicit endpoint that silently overrides the
        # signal-specific OTEL_EXPORTER_OTLP_TRACES/METRICS_ENDPOINT, i.e. the
        # exact inversion of the OTLP spec order that was already fixed for the
        # header variables. Left None, the SDK resolves all three itself (and
        # still appends /v1/traces to the generic base URL).
        endpoint = getattr(args, 'endpoint', None) or None
        protocol = getattr(args, 'protocol', None) or DEFAULT_PROTOCOL
        service_name = getattr(args, 'service_name', None) or environ.get(ENV_SERVICE_NAME) or DEFAULT_SERVICE_NAME

        # Only explicit --headers become constructor headers. When the flag is
        # absent, headers stays empty and the exporters are built with NO
        # explicit header set, so the OTel SDK resolves the environment itself
        # with its documented precedence: signal-specific
        # OTEL_EXPORTER_OTLP_TRACES_HEADERS / OTEL_EXPORTER_OTLP_METRICS_HEADERS
        # first, then the generic OTEL_EXPORTER_OTLP_HEADERS. Pre-parsing the
        # generic variable here would turn it into an explicit header set that
        # silently overrides the signal-specific variables.
        headers = parse_headers(getattr(args, 'headers', None))

        return cls(
            endpoint=endpoint,
            protocol=protocol,
            service_name=service_name,
            include_content=bool(getattr(args, 'include_content', False)),
            no_metrics=bool(getattr(args, 'no_metrics', False)),
            headers=headers,
            allow_insecure=bool(getattr(args, 'insecure', False)) or _is_truthy(environ.get(ENV_ALLOW_INSECURE)),
        )


def _is_truthy(value: Optional[str]) -> bool:
    """Return True for the standard truthy spellings of a boolean env var."""
    return bool(value) and value.strip().lower() in _TRUTHY


def _split(endpoint: str) -> Any:
    """
    Split an OTLP endpoint with ``urlsplit``, tolerating the scheme-less gRPC form.

    ``localhost:4317`` (a legal OTLP gRPC endpoint) is not a URL, so it is
    given a ``//`` authority prefix before splitting; that keeps ``hostname``
    and ``port`` meaningful while leaving ``scheme`` empty, which is exactly
    what the insecure-transport check needs to distinguish it from
    ``http://localhost:4317``.
    """
    raw = (endpoint or '').strip()
    if '://' not in raw:
        raw = '//' + raw
    return urlsplit(raw)


def _is_credential_name(name: str) -> bool:
    """
    Return True when a header or query-parameter NAME marks a credential.

    The single classifier behind both the header and the endpoint-URL checks,
    so a name counts as a credential the same way wherever it appears.

    Args:
        name: Header or query-parameter name; its value is never inspected.

    Returns:
        bool: True when the name contains one of ``CREDENTIAL_HEADER_HINTS``,
        or one of its word parts is one of ``CREDENTIAL_NAME_PARTS``.
    """
    # A hint anywhere in the name ('Proxy-Authorization', 'lightstep-access-token')
    lowered = name.lower()
    if any(hint in lowered for hint in CREDENTIAL_HEADER_HINTS):
        return True
    # A short word only as a whole part, so 'x-request-sig' counts and 'x-signal' does not
    parts = _NAME_SEPARATORS.split(_CAMEL_BOUNDARY.sub('-', name).lower())
    return any(part in CREDENTIAL_NAME_PARTS for part in parts)


def endpoint_credential_locations(endpoint: Optional[str]) -> List[str]:
    """
    Return where an endpoint URL itself carries a credential, never the credential.

    The URL's userinfo is a credential whenever present: a password, or a bare
    username, which in a collector URL can only be a token (there is no other
    reason to put one there). A query parameter is a credential when its name
    passes the same classifier as header names. The fragment is not counted
    because clients never send it. Every location reported here lies inside
    what :func:`redact_endpoint` removes for display, so the guard never
    names a credential the redactor would print.

    Args:
        endpoint: Raw endpoint, possibly None or scheme-less (gRPC form).

    Returns:
        List[str]: Location labels such as ``'userinfo'`` or
        ``'query parameter api_key'``, in URL order, possibly empty.
    """
    # No endpoint configured carries nothing to report
    if not endpoint:
        return []

    # Split once, scheme-less gRPC forms included, so userinfo and query are read from the same parse
    # that redact_endpoint strips, and collect the labels in URL order
    parts = _split(endpoint)
    locations: List[str] = []

    # Userinfo is sent as basic auth (or a bare token), so any of it counts.
    if parts.username or parts.password:
        locations.append('userinfo')

    # Query parameters are named by key only; values stay unread.
    for name, _value in parse_qsl(parts.query, keep_blank_values=True):
        if _is_credential_name(name):
            locations.append(f'query parameter {name}')
    return locations


def redact_endpoint(endpoint: Optional[str]) -> str:
    """
    Return an OTLP endpoint safe to print, with every credential carrier gone.

    Userinfo (``https://user:pass@host``), the query string (signed URLs put
    their signature there) and the fragment are removed; scheme, host, port
    and path are kept because the ingest path is the part operators actually
    verify (``/api/public/otel`` for Langfuse, ``/otel`` for LangSmith). This
    removes a superset of what :func:`endpoint_credential_locations` reports.

    Args:
        endpoint: Raw endpoint, possibly None.

    Returns:
        str: ``''`` for a falsy endpoint, otherwise the redacted endpoint.
    """
    if not endpoint:
        return ''
    parts = _split(endpoint)
    host = parts.hostname or ''
    if ':' in host:  # IPv6 literal
        host = f'[{host}]'
    authority = host
    try:
        port = parts.port
    except ValueError:  # malformed port: drop it rather than echo it back
        port = None
    if port is not None:
        authority = f'{authority}:{port}'
    prefix = f'{parts.scheme}://' if parts.scheme else ''
    redacted = f'{prefix}{authority}{parts.path}'
    if parts.query or parts.fragment:
        redacted += '?<redacted>'
    return redacted or '<redacted>'


def _is_loopback(endpoint: str) -> bool:
    """True when the endpoint's host is loopback (or absent, i.e. the SDK default)."""
    host = (_split(endpoint).hostname or '').lower()
    if not host:
        return True
    if host == 'localhost' or host.endswith('.localhost'):
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


def effective_endpoint(config: Any, environ: Mapping[str, str], signal: str) -> str:
    """
    Resolve the endpoint the SDK will actually use for one signal.

    Mirrors the OTLP exporter contract (explicit endpoint > signal-specific
    env var > generic env var > protocol default) for the two things the
    bridge itself must know: what to print at startup and what to security
    check. Nothing resolved here is ever passed to an exporter.

    Args:
        config: Object with ``endpoint`` and ``protocol`` attributes.
        environ: Environment mapping to read.
        signal: ``'traces'`` or ``'metrics'``.

    Returns:
        str: The effective endpoint for that signal.
    """
    explicit = getattr(config, 'endpoint', None)
    if explicit:
        return explicit
    signal_env = ENV_OTLP_TRACES_ENDPOINT if signal == 'traces' else ENV_OTLP_METRICS_ENDPOINT
    return (
        environ.get(signal_env)
        or environ.get(ENV_OTLP_ENDPOINT)
        or (DEFAULT_GRPC_ENDPOINT if getattr(config, 'protocol', DEFAULT_PROTOCOL) == 'grpc' else DEFAULT_HTTP_ENDPOINT)
    )


def _is_cleartext(config: Any, environ: Mapping[str, str], signal: str, endpoint: str) -> bool:
    """True when this signal's exports travel unencrypted."""
    scheme = _split(endpoint).scheme.lower()
    if scheme == 'https':
        return False
    if scheme == 'http':
        return True
    if getattr(config, 'protocol', DEFAULT_PROTOCOL) != 'grpc':
        # http/protobuf endpoints always carry a scheme; a scheme-less one is
        # rejected by the exporter itself, so nothing to decide here.
        return False
    # Scheme-less gRPC: the SDK builds a TLS channel unless OTEL_EXPORTER_
    # OTLP[_<SIGNAL>]_INSECURE says otherwise.
    signal_env = ENV_OTLP_TRACES_INSECURE if signal == 'traces' else ENV_OTLP_METRICS_INSECURE
    return _is_truthy(environ.get(signal_env) or environ.get(ENV_OTLP_INSECURE))


def _parse_env_headers(headers_str: Optional[str]) -> Dict[str, str]:
    """
    Parse an ``OTEL_EXPORTER_OTLP_*HEADERS`` env value with percent-decoded names.

    The OpenTelemetry SDK decodes a percent-encoded header name
    (``urllib.parse.unquote(name).strip().lower()``) only when the whole pair
    matches its strict format; a pair that matches only the liberal format (a
    value with a space, say) keeps its name literal. Decoding on the same path
    keeps the cleartext-credential guard aligned with what goes on the wire.
    """
    headers: Dict[str, str] = {}
    if not headers_str:
        return headers
    for pair in _ENV_HEADER_DELIMITER.split(headers_str):
        stripped = pair.strip()
        if '=' not in stripped:
            continue
        raw_key, value = stripped.split('=', 1)
        key = unquote(raw_key).strip() if _ENV_HEADER_STRICT.fullmatch(stripped) else raw_key.strip()
        if key:
            headers[key] = value.strip()
    return headers


def credential_header_names(config: Any, environ: Mapping[str, str]) -> List[str]:
    """
    Return the sorted names of credential-bearing OTLP headers in effect.

    Covers explicit ``--headers`` and all three header environment variables
    (which the bridge otherwise leaves to the SDK). Only NAMES are returned:
    values never leave this module.

    Args:
        config: Object with a ``headers`` mapping attribute.
        environ: Environment mapping to read.

    Returns:
        List[str]: Sorted credential-looking header names, possibly empty.
    """
    names = set(getattr(config, 'headers', None) or {})
    for var in (ENV_OTLP_HEADERS, ENV_OTLP_TRACES_HEADERS, ENV_OTLP_METRICS_HEADERS):
        names.update(_parse_env_headers(environ.get(var)))
    return sorted(name for name in names if _is_credential_name(name))


def _select_signal_headers_var(config: Any, environ: Mapping[str, str], signal: str) -> str:
    """Return the env var an OTLP exporter reads for ``signal`` headers, matching SDK precedence."""
    signal_env = ENV_OTLP_TRACES_HEADERS if signal == 'traces' else ENV_OTLP_METRICS_HEADERS
    if getattr(config, 'protocol', DEFAULT_PROTOCOL) == 'grpc':
        return signal_env if environ.get(signal_env) else ENV_OTLP_HEADERS
    return signal_env if signal_env in environ else ENV_OTLP_HEADERS


def _signal_credential_header_names(config: Any, environ: Mapping[str, str], signal: str) -> List[str]:
    """
    Return the sorted names of the credential-bearing headers one signal's exporter sends.

    Resolved in the OTLP exporter's own order, where the first source that
    gives headers is the only one used: explicit ``--headers``, then the
    signal's own environment variable, then the generic one. A header set
    only for the other signal is never sent by this one, so it is not
    counted here. Only NAMES are returned: values never leave this module.

    Args:
        config: Object with a ``headers`` mapping attribute.
        environ: Environment mapping to read.
        signal: ``'traces'`` or ``'metrics'``.

    Returns:
        List[str]: Sorted credential-looking header names, possibly empty.
    """
    explicit = getattr(config, 'headers', None)
    if explicit:
        headers = explicit
    else:
        chosen = _select_signal_headers_var(config, environ, signal)
        headers = _parse_env_headers(environ.get(chosen))
    return sorted(name for name in headers if _is_credential_name(name))


class InsecureTransportError(RuntimeError):
    """Raised when OTLP credentials would be exported over cleartext transport."""


class InvalidOtelHeadersError(ValueError):
    """Raised when an OTEL_EXPORTER_OTLP_*HEADERS env var would be rejected by the OTel SDK."""


# Matches opentelemetry.util.re.parse_env_headers(..., liberal=True) without
# importing opentelemetry, so invalid entries can be rejected before the SDK
# logs raw header values to stderr and silently drops them.
_ENV_HEADER_DELIMITER = re.compile(r'[ \t]*,[ \t]*')
_ENV_HEADER_KEY = re.compile(r'[\x21\x23-\x27\x2a\x2b\x2d\x2e\x30-\x39\x41-\x5a\x5e-\x7a\x7c\x7e]+')
_ENV_HEADER_STRICT = re.compile(
    r'[ \t]*[\x21\x23-\x27\x2a\x2b\x2d\x2e\x30-\x39\x41-\x5a\x5e-\x7a\x7c\x7e]+[ \t]*='
    r'[ \t]*[\x21\x23-\x2b\x2d-\x3a\x3c-\x5b\x5d-\x7e]*[ \t]*'
)
_ENV_HEADER_LIBERAL = re.compile(
    r'[ \t]*[\x21\x23-\x27\x2a\x2b\x2d\x2e\x30-\x39\x41-\x5a\x5e-\x7a\x7c\x7e]+[ \t]*='
    r'[ \t]*[\x20\x21\x23-\x2b\x2d-\x3a\x3c-\x5b\x5d-\x7e]*[ \t]*'
)


def _header_name_detail(pair: str) -> str:
    """Return ``" (header '<name>')"`` for a printable valid header key, or ``''``; never includes values."""
    if '=' not in pair:
        return ''
    raw_name = pair.split('=', 1)[0].strip()
    if not _ENV_HEADER_KEY.fullmatch(raw_name):
        return ''
    decoded_name = unquote(raw_name).strip()
    if not decoded_name or not decoded_name.isprintable():
        return ''
    return f" (header '{decoded_name}')"


def validate_env_headers(
    config: Any,
    env: Optional[Mapping[str, str]] = None,
    *,
    with_tracer: bool = True,
    with_meter: bool = True,
) -> None:
    """
    Validate active ``OTEL_EXPORTER_OTLP_*HEADERS`` env vars before SDK parsing.

    The OpenTelemetry SDK logs rejected env header pairs verbatim to stderr
    (exposing secrets) and silently drops them. Failing here reports only the
    variable and valid header name — never any header value.
    """
    if getattr(config, 'headers', None):
        return

    environ: Mapping[str, str] = os.environ if env is None else env
    vars_to_check: List[str] = []
    for signal, _endpoint_env, _insecure_env in _SIGNALS:
        if signal == 'traces' and not with_tracer:
            continue
        if signal == 'metrics' and (not with_meter or getattr(config, 'no_metrics', False)):
            continue
        chosen = _select_signal_headers_var(config, environ, signal)
        if environ.get(chosen) and chosen not in vars_to_check:
            vars_to_check.append(chosen)

    for var in vars_to_check:
        raw = environ[var]
        for pair in _ENV_HEADER_DELIMITER.split(raw):
            if not pair:
                continue
            stripped = pair.strip()
            if _ENV_HEADER_LIBERAL.fullmatch(stripped):
                continue
            detail = _header_name_detail(stripped)
            raise InvalidOtelHeadersError(
                f'invalid header in {var}{detail}: header values in environment variables cannot contain '
                'unencoded ";", \'"\', "\\", or non-ASCII characters (and must be name=value pairs). '
                'Percent-encode the value or pass --headers instead.'
            )


def validate_transport_security(config: Any, env: Optional[Mapping[str, str]] = None) -> None:
    """
    Refuse to export OTLP credentials in cleartext.

    OTLP exporters send configured headers verbatim to whatever endpoint they
    are given, with no TLS requirement of their own (CWE-319): a collector
    URL that is plaintext ``http://`` — or a gRPC endpoint with
    ``OTEL_EXPORTER_OTLP_INSECURE`` set — puts an ``Authorization`` or
    ``x-api-key`` value on the wire in the clear. The endpoint URL itself
    can carry a credential too (userinfo, or a credential-named query
    parameter such as ``?api_key=``), which travels the same way, so it
    counts exactly like a credential header. Loopback endpoints are exempt
    (the local-collector development case), and ``--insecure`` /
    ``ROCKETRIDE_OTEL_ALLOW_INSECURE=1`` is the explicit opt-out for
    trusted-network deployments.

    Both signals are checked, since their endpoints can differ; metrics are
    skipped when ``config.no_metrics`` is set.

    Args:
        config: Resolved :class:`OtelConfig` (or compatible object).
        env: Environment mapping override; defaults to ``os.environ``.

    Raises:
        InsecureTransportError: A credential header, or a credential in the
            endpoint URL, would be exported to a non-loopback cleartext
            endpoint without an explicit opt-in. The message names where each
            credential was found, never its value.
    """
    environ: Mapping[str, str] = os.environ if env is None else env
    if getattr(config, 'allow_insecure', False):
        return

    offenders: List[str] = []
    # The credential headers of the signals refused below, for the message
    offending_headers: set = set()
    for signal, _endpoint_env, _insecure_env in _SIGNALS:
        if signal == 'metrics' and getattr(config, 'no_metrics', False):
            continue
        endpoint = effective_endpoint(config, environ, signal)

        # Each signal is judged by the headers its own exporter sends: a
        # header set for the other signal alone never reaches this endpoint.
        header_credentials = _signal_credential_header_names(config, environ, signal)

        # URL credentials belong to this signal's endpoint only, since the
        # two signals' endpoints can differ.
        url_credentials = endpoint_credential_locations(endpoint)
        if not header_credentials and not url_credentials:
            continue

        # Loopback and encrypted transports keep the credential off the
        # open network; only a remote cleartext endpoint is an offender.
        if _is_loopback(endpoint) or not _is_cleartext(config, environ, signal, endpoint):
            continue
        offender = f'{signal} -> {redact_endpoint(endpoint)}'
        if url_credentials:
            offender += f' (credential in endpoint {", ".join(url_credentials)})'
        offenders.append(offender)
        offending_headers.update(header_credentials)

    if not offenders:
        return

    # Name the headers involved (names only) after the per-endpoint detail.
    header_detail = f' (credential headers: {", ".join(sorted(offending_headers))})' if offending_headers else ''
    raise InsecureTransportError(
        'refusing to export OTLP credentials in cleartext: '
        + '; '.join(offenders)
        + header_detail
        + '. Use an https:// collector endpoint, or pass --insecure '
        f'(or set {ENV_ALLOW_INSECURE}=1) if the network is trusted.'
    )
