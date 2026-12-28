# =============================================================================
# MIT License
# Copyright (c) 2026 Aparavi Software AG
# =============================================================================

"""
HTTP Request tool node - the guardrails of one call.

The control holds every setting that decides what a call may do: the URL
whitelist, the authentication type (none, or the node's HTTP API connection,
whose credential and origin the control holds), the allowed methods and the
rate limits. They are the node's configuration, read once in ``beginGlobal``,
so a call cannot widen the hosts it may reach, turn a credential on, enable a
method or raise its limits. ``IGlobal.guardrails`` adds the one setting a call
keeps, its default headers, and the instance counts the control's limits in
``self.state`` so every replica serving the control shares them. The schema
types and bounds every leaf; this module keeps the semantic checks the schema
cannot express (header grammar, placeholder residue, the pinned-https
whitelist default headers demand without a connection).
"""

from __future__ import annotations

import copy
import os
import re
import tempfile
from collections.abc import Mapping
from typing import NamedTuple, Optional

from rocketlib import IGlobalBase

from ai.common.utils import ConnectionOrigin, ConnectionOriginError

from .http_client import MAX_BODY_BYTES
from .rate_limiter import DEFAULT_MAX_CONCURRENT, DEFAULT_MAX_PER_MINUTE, DEFAULT_MAX_PER_SECOND, RateLimits


_METHOD_FLAGS = {
    'GET': 'allowGET',
    'POST': 'allowPOST',
    'PUT': 'allowPUT',
    'PATCH': 'allowPATCH',
    'DELETE': 'allowDELETE',
    'HEAD': 'allowHEAD',
    'OPTIONS': 'allowOPTIONS',
}

# Where a connection's value is written, for a message that refuses it
_CONNECTION = 'the HTTP API connection (Settings > Agent Connections)'
# RFC 9110 field-name token.
_HEADER_NAME = re.compile(r"^[!#$%&'*+.^_`|~0-9A-Za-z-]+$")
# Credential-bearing headers the agent must not set per call while the connection's
# credential is on, and must not place in defaultHeaders.
_CREDENTIAL_HEADERS = frozenset({'authorization', 'proxy-authorization', 'cookie', 'host'})
# The other usual names a key or token travels under: a plain default header of one of them would hold a secret in
# the pipeline's settings, so it is refused. The list catches the common carriers, not every one
_KEY_HEADERS = frozenset({'x-api-key', 'api-key', 'x-auth-token'})
# Body-derived headers: a default would win over multipart/json boundaries.
_BODY_HEADERS = frozenset({'content-type', 'content-length', 'transfer-encoding'})
_RESERVED_DEFAULT_HEADERS = _CREDENTIAL_HEADERS | _KEY_HEADERS | _BODY_HEADERS
# The schema's maximum for maxResponseKB (100 MiB)
_MAX_RESPONSE_KB = 100 * 1024
# The authentication types the schema offers; ``none`` sends no configured credential.
_AUTH_TYPES = ('none', 'connection')

#: The credential type the connection mode asks the server for (services.json "credentials")
CONNECTION_TYPE = 'http'

#: The ways an HTTP API connection sends its credential: its credential modes (its credentialMode field)
_CONNECTION_AUTHS = ('bearer', 'basic', 'apiKey')

#: Headers a connection's API key may not travel in: Host (derived from the checked URL), the hop-by-hop headers
#: (RFC 9110 7.6.1, and the Proxy-Connection some clients still send), and the body's framing. A connection names its
#: header; none of these may be it
_CONNECTION_REFUSED_HEADERS = frozenset(
    {
        'host',
        'connection',
        'keep-alive',
        'proxy-connection',
        'proxy-authenticate',
        'proxy-authorization',
        'te',
        'trailer',
        'transfer-encoding',
        'upgrade',
        'content-length',
        'content-type',
    }
)


def _connection_auth(fields: Mapping) -> dict:
    """
    An HTTP API connection's credential, in the per-call ``auth`` shape the sender takes.

    Args:
        fields: The connection's fields as the server handed them: its credential mode (``credentialMode``) and that
            mode's own fields alone (``apiToken`` for bearer, ``apiUsername`` and ``apiPassword`` for basic,
            ``apiHeaderName`` and ``apiToken`` for apiKey).

    Returns:
        The credential: bearer, basic or an API key header.

    Raises:
        ValueError: The connection states no credential mode the node knows, a field its mode needs is empty, or
            the API key header is Host, a hop-by-hop header or a body header. Never quotes a secret.
    """
    # The mode is stored on the connection, never inferred from which fields are filled
    auth = _config_text(fields, 'credentialMode')
    if auth not in _CONNECTION_AUTHS:
        raise ValueError(f"The HTTP API connection's credential type must be one of {', '.join(_CONNECTION_AUTHS)}")
    if auth == 'bearer':
        token = _config_text(fields, 'apiToken')
        if not token:
            raise ValueError('The HTTP API connection sends a bearer token, but its token is empty')
        _check_wire_value("The connection's token", token, _CONNECTION)
        return {'type': 'bearer', 'bearer': {'token': token}}
    if auth == 'basic':
        username = _config_text(fields, 'apiUsername')
        # As typed: the connection keeps a password's spaces ("trim": false), and so does what is sent
        raw = fields.get('apiPassword')
        password = raw if isinstance(raw, str) else ''
        if not username:
            raise ValueError('The HTTP API connection sends a user name and password, but its user name is empty')
        _check_wire_value("The connection's user name", username, _CONNECTION)
        _check_wire_value("The connection's password", password, _CONNECTION)
        return {'type': 'basic', 'basic': {'username': username, 'password': password}}
    name = _config_text(fields, 'apiHeaderName')
    value = _config_text(fields, 'apiToken')
    if not name:
        raise ValueError('The HTTP API connection sends an API key header, but names no header')
    if not _HEADER_NAME.match(name):
        raise ValueError("The HTTP API connection's API key header is not a valid HTTP header name")
    if name.lower() in _CONNECTION_REFUSED_HEADERS:
        raise ValueError(
            f"The HTTP API connection's API key header cannot be {name}: Host comes from the checked URL, and a "
            'connection-level or body header is not a credential'
        )
    if not value:
        raise ValueError('The HTTP API connection sends an API key header, but its key is empty')
    _check_wire_value("The connection's API key", value, _CONNECTION)
    return {'type': 'api_key', 'api_key': {'key': name, 'value': value, 'add_to': 'header'}}


def _connection_headers(fields: Mapping, auth: dict) -> dict[str, str]:
    """
    An HTTP API connection's secret headers, one ``Name: value`` per line of its ``apiHeaders`` (a field every
    credential mode shares).

    Args:
        fields: The connection's fields as the server handed them.
        auth: The connection's credential (``_connection_auth``), whose header none of these may be.

    Returns:
        The headers by name; blank lines are skipped, and a value loses the spaces around it.

    Raises:
        ValueError: A line is not ``Name: value``, a name is given twice, or a name is Authorization, the API key
            header, Host, a hop-by-hop header or a body header. Never quotes a value.
    """
    reserved = {'authorization'}
    if auth.get('type') == 'api_key':
        reserved.add(str(auth['api_key']['key']).lower())
    headers: dict[str, str] = {}
    raw = fields.get('apiHeaders')
    for number, line in enumerate((raw if isinstance(raw, str) else '').splitlines(), 1):
        if not line.strip():
            continue
        name, sep, value = line.partition(':')
        name = name.strip()
        if not sep or not _HEADER_NAME.match(name):
            raise ValueError(f"The HTTP API connection's secret headers: line {number} is not written as Name: value")
        if name.lower() in reserved:
            raise ValueError(
                f"The HTTP API connection's secret headers cannot name {name}: the connection's credential travels in it"
            )
        if name.lower() in _CONNECTION_REFUSED_HEADERS:
            raise ValueError(
                f"The HTTP API connection's secret headers cannot name {name}: Host comes from the checked URL, and a "
                'connection-level or body header is not a credential'
            )
        if any(known.lower() == name.lower() for known in headers):
            raise ValueError(f"The HTTP API connection's secret headers name {name} more than once")
        value = value.strip(' \t')
        _check_wire_value(f"The connection's secret header {name}", value, _CONNECTION)
        headers[name] = value
    return headers


def _config_text(cfg: Mapping, key: str) -> str:
    value = cfg.get(key)
    return value.strip() if isinstance(value, str) else ''


def _auth_type(value: object) -> str:
    """The configured authentication type, normalized; absent, None or blank is the schema's default ``none``.

    Args:
        value: The control's ``authType`` as its configuration holds it.

    Returns:
        ``none`` or ``connection``.

    Raises:
        ValueError: The value is not a string or names no type the node offers.
    """
    if value is None:
        return 'none'
    if not isinstance(value, str):
        raise ValueError(f'authType must be a string, got {type(value).__name__}')
    auth_type = value.strip().lower() or 'none'
    if auth_type not in _AUTH_TYPES:
        raise ValueError(f'authType must be one of {", ".join(_AUTH_TYPES)}')
    return auth_type


def _limit(cfg: Mapping, key: str, default: int) -> int:
    """One rate limit of the control's configuration; absent or None is its default.

    Args:
        cfg: The control's configuration.
        key: The limit's setting name.
        default: The limit's default.

    Returns:
        The configured limit, a whole number of zero or more.

    Raises:
        ValueError: The value is not a whole number of zero or more; the message names the setting, not the value.
    """
    value = cfg.get(key)
    if value is None:
        return default
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        raise ValueError(f'{key} must be a whole number of zero or more')
    return value


def _max_body_bytes(cfg: Mapping) -> int:
    """The largest response body a call returns, from ``maxResponseKB``; absent or None is 1 MiB.

    Raises:
        ValueError: The value is not a whole number from 1 to 102400.
    """
    value = cfg.get('maxResponseKB')
    if value is None:
        return MAX_BODY_BYTES
    if isinstance(value, bool) or not isinstance(value, int) or not 1 <= value <= _MAX_RESPONSE_KB:
        raise ValueError(f'maxResponseKB must be a whole number from 1 to {_MAX_RESPONSE_KB}')
    return value * 1024


def _check_wire_value(label: str, value: str, setting: str) -> None:
    """Reject config values that must never be sent as-is.

    Args:
        label: The value's name, first in every message.
        value: The value to be sent.
        setting: Where the value is written, as the form shows it: the Default headers setting, or the HTTP API
            connection. Named when the value holds ``<REDACTED>`` where a value was taken out.
    """
    if '<REDACTED>' in value:
        raise ValueError(f'{label} holds <REDACTED> in place of a value; write the value itself in {setting}')
    if '\r' in value or '\n' in value:
        raise ValueError(f'{label} must not contain line breaks')


def _pattern_pins_https_host(source: str) -> bool:
    """Whether a whitelist pattern starts with a literal https scheme and one exact host.

    Mirrors the head of the request-time authority grammar in
    ``ai.common.utils.url_policy``: an optional anchor, ``https://``, then a
    literal (escaped) DNS or IPv4 host or a bracketed IPv6 literal, followed
    by a port, path, query, group, or end.
    Anything that can widen the host (an unescaped dot, class, group,
    alternation, or quantifier) does not pin it.
    """
    position = 2 if source.startswith(r'\A') else 1 if source.startswith('^') else 0
    if not source.startswith('https://', position):
        return False
    position += len('https://')
    if source.startswith(r'\[', position):
        return source.find(r'\]', position + 2) > position + 2
    start = position
    while position < len(source):
        if source[position].isascii() and (source[position].isalnum() or source[position] in '-_%'):
            position += 1
        elif source[position] == '\\' and position + 1 < len(source) and source[position + 1] in '.-_':
            position += 2
        else:
            break
    return position > start and (position == len(source) or source[position] in ':/($\\')


def _rows(cfg: Mapping, key: str) -> list:
    """The stored rows of an array leaf; unset means none."""
    raw_rows = cfg.get(key)
    if raw_rows is None:
        return []
    if not isinstance(raw_rows, list):
        raise ValueError(f'{key} must be a list of rows, got {type(raw_rows).__name__}')
    return raw_rows


class Guardrails(NamedTuple):
    """Everything one call is held to."""

    enabled_methods: set
    url_patterns: list
    config_auth: Optional[dict]
    default_headers: dict
    limits: Optional[RateLimits]
    #: The connection's origin in the connection mode: every call's final URL is held to it before the credential is
    #: attached. None in every other mode
    origin: Optional[ConnectionOrigin] = None
    #: The file a connection that gives its own CA verifies against (that CA and the operator's only); None otherwise
    ca_bundle: Optional[str] = None
    #: That CA's text, for the sentence a public certificate meets; '' otherwise
    ca_pem: str = ''
    #: The connection's secret header names, lower-cased: a call may not set one. Their values are in default_headers
    secret_header_names: frozenset = frozenset()
    #: The largest response body a call returns (the node's maxResponseKB)
    max_body_bytes: int = MAX_BODY_BYTES


class IGlobal(IGlobalBase):
    """The control of http_request holds every guardrail but the default headers, which a call's settings add."""

    #: The compiled URL whitelist every call of the control is held to (the node's setting); empty allows any public URL
    url_patterns: tuple = ()
    #: The authentication type of the control (the node's setting); ``none`` sends no configured credential
    auth_type: str = 'none'
    #: The connection's credential every call of the control sends, in the per-call ``auth`` shape (set on the
    #: instance in the connection mode); None sends none
    config_auth: Optional[dict] = None
    #: The HTTP methods every call of the control may send (the node's setting); a switch that is not true is off
    enabled_methods: frozenset = frozenset()
    #: The rate limits every call of the control is counted against (the node's setting); None when limiting is off
    limits: Optional[RateLimits] = RateLimits(DEFAULT_MAX_PER_SECOND, DEFAULT_MAX_PER_MINUTE, DEFAULT_MAX_CONCURRENT)
    #: The largest response body every call of the control returns (the node's setting)
    max_body_bytes: int = MAX_BODY_BYTES
    #: The connection's origin, in the connection mode only (set on the instance then); None in every other mode
    origin: Optional[ConnectionOrigin] = None
    #: A connection's own CA, pinned: the file requests verifies against, and its text (set on the instance then)
    ca_bundle: Optional[str] = None
    ca_pem: str = ''
    #: The connection's secret headers, sent beside its credential on its origin (set on the instance then); None
    #: in every other mode
    connection_headers: Optional[Mapping] = None

    def beginGlobal(self) -> None:
        """Read the whitelist, the authentication type, the allowed methods and the rate limits from the control's configuration.

        In the connection mode, fetch the HTTP API connection: its credential and origin are held on the instance.

        Raises:
            ValueError: A whitelist row, the authentication type or a rate limit is malformed, or the connection
                cannot be had or used.
        """
        config = self.config

        # The whitelist and the authentication type are the node's settings, not params: a call
        # cannot widen the hosts it may reach or turn a credential on. Fail safe: an absent or
        # None whitelist is the empty one, which allows every public URL; an absent or None type
        # is the schema's default, none, which sends no configured credential
        self.url_patterns = tuple(self._build_whitelist(config))
        self.auth_type = _auth_type(config.get('authType'))

        # The credential, the header an API key travels in included, is the connection's: a call cannot
        # move the key into another header. So is the origin every call is held to
        if self.auth_type == 'connection':
            self.config_auth, self.origin, self.connection_headers = self._fetch_connection()

        # A step below that fails ends the start: the engine then drops this global without calling endGlobal, so
        # what the connection left on it (its credential, and the CA file a connection with a CA wrote) is let go
        # here, or each failed start would leave another file behind
        try:
            # The allowed methods and the rate limits are the node's settings: a call cannot enable a
            # method or raise, or turn off, the limits it is counted against. A switch the stored
            # config leaves absent or None reads as the schema's default (GET, POST, PUT, PATCH and
            # DELETE default to on; HEAD and OPTIONS to off), as does an absent or None limit
            self.enabled_methods = frozenset(self._build_methods(config))
            self.limits = self._build_rate_limits(config)
            self.max_body_bytes = _max_body_bytes(config)
        except BaseException:
            # The node's own part of endGlobal only: the base's teardown is for a start that finished
            self._let_connection_go()
            raise

    def endGlobal(self) -> None:
        """Let the connection's credential and origin go with the control (set on the instance in that mode only)."""
        self._let_connection_go()
        super().endGlobal()

    def _let_connection_go(self) -> None:
        """Drop the credential, the origin and the CA held on the instance, and remove the CA file a connection wrote."""
        bundle = self.__dict__.get('ca_bundle')
        for name in ('config_auth', 'origin', 'connection_headers', 'ca_pem', 'ca_bundle'):
            self.__dict__.pop(name, None)
        if bundle:
            try:
                os.remove(bundle)
            except OSError:
                pass

    def _pin_connection_ca(self, ca_pem: str) -> None:
        """
        Hold a connection's own CA: its text for the refusal sentence, and the file requests verifies against.

        The file holds that CA and the operator's certificates only (``connection_roots_pem(ca, pinned=True)``),
        not the public roots: a connection that gives its server's CA trusts nothing else. Written once for this
        control and removed in endGlobal. No CA: nothing is held, and calls verify as before. A file whose write or
        close fails is removed here, since nothing else names it.

        Raises:
            OSError: The file could not be written or closed (it is gone by then).
        """
        if not ca_pem.strip():
            return
        # Deferred: an engine-path import (the unit suite stands in for ai.common.utils while the node loads)
        from ai.common.utils.outbound import connection_roots_pem

        # Built before the file exists, so a CA the helper refuses leaves nothing on disk
        roots = connection_roots_pem(ca_pem, pinned=True)
        out = tempfile.NamedTemporaryFile('w', suffix='.pem', delete=False, encoding='ascii')
        try:
            with out:
                out.write(roots)
        except BaseException:
            # ca_bundle is not set yet, so endGlobal cannot remove the file, and a failed start gets no endGlobal
            try:
                os.remove(out.name)
            except FileNotFoundError:
                pass
            raise
        self.ca_pem = ca_pem
        self.ca_bundle = out.name

    def _fetch_connection(self) -> tuple[dict, ConnectionOrigin, dict]:
        """
        The HTTP API connection's credential, origin and secret headers, fetched from the server for this control.

        Returns:
            The credential in the per-call ``auth`` shape, the origin every call is held to, and the secret headers
            sent beside the credential.

        Raises:
            ValueError: The node has no connection (the server's refusal, in its words, with what to do), or the
                connection's URL, credential or secret headers are unusable. Never quotes a secret.
        """
        try:
            fields = self.server.credentials(CONNECTION_TYPE).fields
        except Exception as e:
            raise ValueError(
                f'Authentication is an HTTP API connection, but none could be had ({e}); choose a connection for this '
                'node in its settings, or add one under Settings > Agent Connections'
            ) from None
        try:
            origin = ConnectionOrigin.of(_config_text(fields, 'apiUrl'))
        except ConnectionOriginError as e:
            raise ValueError(f'The HTTP API connection cannot be used: {e}') from None
        auth = _connection_auth(fields)
        headers = _connection_headers(fields, auth)
        self._pin_connection_ca(str(fields.get('caCertificate') or ''))
        return auth, origin, headers

    def guardrails(self, cfg: Mapping) -> Guardrails:
        """
        One call's guardrails: the control's settings, and the call's default headers.

        Args:
            cfg: The call's settings. Only its ``defaultHeaders`` is read: the whitelist,
                the credential, the allowed methods and the rate limits are the control's.

        Returns:
            The control's allowed methods, compiled whitelist and credential, the call's
            default headers with the connection's secret headers over them, and the
            control's rate limits (None when rate limiting is off).

        Raises:
            ValueError: A default header is malformed or names the connection's API key
                header, or a default header would travel without a pinned https whitelist.
        """
        url_patterns = list(self.url_patterns)
        config_auth = copy.deepcopy(self.config_auth)
        default_headers = self._build_default_headers(cfg)
        self._refuse_credential_default_header(default_headers, config_auth)
        # The connection's origin pins where its credential and the default headers go; with no connection the
        # default headers need the pinned whitelist
        if self.origin is None and default_headers:
            self._require_pinned_whitelist(url_patterns, 'defaultHeaders is set')
        # The connection's secret headers go over the defaults: a name in both, in any case, takes the connection's
        secret = dict(self.connection_headers or {})
        names = frozenset(name.lower() for name in secret)
        default_headers = {name: value for name, value in default_headers.items() if name.lower() not in names}
        default_headers.update(secret)
        return Guardrails(
            set(self.enabled_methods),
            url_patterns,
            config_auth,
            default_headers,
            self.limits,
            self.origin,
            self.ca_bundle,
            self.ca_pem,
            names,
            self.max_body_bytes,
        )

    @staticmethod
    def _refuse_credential_default_header(default_headers: dict[str, str], config_auth: dict | None) -> None:
        """Refuse a default header that names the connection's API key header, in any letter case.

        The credential headers every type sends are refused by ``_build_default_headers``;
        this adds the header an ``api_key`` credential travels in, so a call's default
        headers can neither carry a second value for it nor shadow it.

        Args:
            default_headers: The call's default headers, by name.
            config_auth: The connection's credential, or None.

        Raises:
            ValueError: A default header names the connection's API key header.
        """
        if config_auth is None or config_auth.get('type') != 'api_key':
            return
        key = str(config_auth['api_key']['key']).lower()
        if any(name.lower() == key for name in default_headers):
            raise ValueError(
                'defaultHeaders cannot name the API key header; the configured key is the only value it carries'
            )

    @staticmethod
    def _build_default_headers(cfg: Mapping) -> dict[str, str]:
        """Read the default-header rows; blank rows are ignored, malformed ones fail closed."""
        headers: dict[str, str] = {}
        seen: set[str] = set()
        for index, row in enumerate(_rows(cfg, 'defaultHeaders')):
            if not hasattr(row, 'get'):
                raise ValueError(f'defaultHeaders entry {index + 1} must be an object')
            raw_name = row.get('headerName')
            raw_value = row.get('headerValue')
            if raw_name is not None and not isinstance(raw_name, str):
                raise ValueError(f'defaultHeaders entry {index + 1} headerName must be a string')
            if raw_value is not None and not isinstance(raw_value, str):
                raise ValueError(f'defaultHeaders entry {index + 1} headerValue must be a string')
            name = (raw_name or '').strip()
            value = (raw_value or '').strip()
            if not name and not value:
                continue
            if not name:
                raise ValueError(f'defaultHeaders entry {index + 1} has a value but no header name')
            if not _HEADER_NAME.match(name):
                raise ValueError(f'defaultHeaders entry {index + 1}: {name!r} is not a valid HTTP header name')
            if name.lower() in _KEY_HEADERS:
                raise ValueError(
                    f'defaultHeaders entry {index + 1}: {name} cannot be a default header: a default header is not '
                    'secret, and a key or token belongs in the HTTP API connection (its credential or secret headers)'
                )
            if name.lower() in _RESERVED_DEFAULT_HEADERS:
                raise ValueError(
                    f'defaultHeaders entry {index + 1}: {name} cannot be a default header; '
                    'credentials belong in the HTTP API connection'
                )
            if name.lower() in seen:
                raise ValueError(f'defaultHeaders entry {index + 1}: {name} is listed more than once')
            _check_wire_value(f'defaultHeaders entry {index + 1} ({name})', value, 'the Default headers setting')
            seen.add(name.lower())
            headers[name] = value
        return headers

    @staticmethod
    def _require_pinned_whitelist(patterns: list[re.Pattern], reason: str) -> None:
        """Default headers, without a connection, may only travel to exact https hosts."""
        if not patterns:
            raise ValueError(
                f'{reason} but the URL whitelist is empty; add at least one '
                '^https://<exact host> pattern so configured values only reach approved hosts'
            )
        for pattern in patterns:
            if not _pattern_pins_https_host(pattern.pattern):
                raise ValueError(
                    f'URL whitelist pattern {pattern.pattern!r} does not pin an exact https host; '
                    f'while {reason}, every pattern must start with https:// '
                    r'followed by a literal host with escaped dots, e.g. ^https://api\.github\.com/'
                )

    @staticmethod
    def _build_methods(cfg: Mapping) -> set[str]:
        """Read the allowed-methods switches from the control's configuration.

        A method is enabled when its switch reads exactly true. The control's
        configuration is the resolved view, which gives a switch the stored
        config leaves absent or None the schema's default: GET, POST, PUT,
        PATCH and DELETE default to on, HEAD and OPTIONS to off. Reading
        ``is True`` also keeps a non-boolean value off, and an absent or None
        switch off for a direct caller that passes a plain mapping.

        Args:
            cfg: The control's configuration (the resolved view at start).

        Returns:
            The enabled HTTP methods.
        """
        return {method for method, flag in _METHOD_FLAGS.items() if cfg.get(flag) is True}

    @staticmethod
    def _build_whitelist(cfg: Mapping) -> list[re.Pattern]:
        """Compile the URL whitelist rows of the control's configuration; unset or blank rows mean none."""
        patterns: list[re.Pattern] = []
        for index, row in enumerate(_rows(cfg, 'urlWhitelist')):
            if not hasattr(row, 'get'):
                raise ValueError(f'urlWhitelist entry {index + 1} must be an object')
            raw_pattern = row.get('whitelistPattern')
            if not isinstance(raw_pattern, str):
                raise ValueError(f'urlWhitelist entry {index + 1} whitelistPattern must be a string')
            pat_str = raw_pattern.strip()
            if not pat_str:
                continue
            try:
                patterns.append(re.compile(pat_str))
            except re.error as e:
                raise ValueError(f'Invalid URL whitelist regex {pat_str!r}: {e}') from e

        return patterns

    @staticmethod
    def _build_rate_limits(cfg: Mapping) -> RateLimits | None:
        """Read the rate limits from the control's configuration.

        The schema delivers three non-negative integers. All three at ``0``
        means the user opted out of rate limiting (``None``); a single ``0``
        keeps that knob's default, as its description says. An absent or None
        limit keeps its default too, so only explicit zeros turn limiting off.

        Args:
            cfg: The control's configuration.

        Returns:
            The limits, or None when all three are explicitly ``0``.

        Raises:
            ValueError: A limit is not a whole number of zero or more; the message names the setting.
        """
        per_second = _limit(cfg, 'rateLimitPerSecond', DEFAULT_MAX_PER_SECOND)
        per_minute = _limit(cfg, 'rateLimitPerMinute', DEFAULT_MAX_PER_MINUTE)
        concurrent = _limit(cfg, 'maxConcurrentRequests', DEFAULT_MAX_CONCURRENT)

        if per_second == 0 and per_minute == 0 and concurrent == 0:
            return None

        return RateLimits(
            per_second=per_second or DEFAULT_MAX_PER_SECOND,
            per_minute=per_minute or DEFAULT_MAX_PER_MINUTE,
            concurrent=concurrent or DEFAULT_MAX_CONCURRENT,
        )
