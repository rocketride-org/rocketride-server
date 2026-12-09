# =============================================================================
# MIT License
# Copyright (c) 2026 Aparavi Software AG
# =============================================================================

"""
HTTP Request tool node - the guardrails of one call.

The control holds every setting that decides what a call may do with the
node's credential: the URL whitelist, the authentication type and its
credential (the API key's header name among it), the allowed methods and the
rate limits. They are the node's configuration, read once in ``beginGlobal``,
so a call cannot widen the hosts it may reach, turn a credential on, move the
key to another header, enable a method or raise its limits.
``IGlobal.guardrails`` adds the one setting a call keeps, its default headers,
and the instance counts the control's limits in ``self.state`` so every
replica serving the control shares them. The schema types and bounds every
leaf and requires each auth branch's credential fields; this module keeps the
semantic checks the schema cannot express (header grammar, placeholder
residue, the pinned-https whitelist a configured credential demands).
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

# A ${...} in a config value is a placeholder, which no pipeline takes: never sent as a value.
_UNRESOLVED_PLACEHOLDER = re.compile(r'\$\{[^}]*\}')
# Where a connection's value is written, for a message that refuses it
_CONNECTION = 'the HTTP API connection (Settings > Agent Connections)'
# RFC 9110 field-name token.
_HEADER_NAME = re.compile(r"^[!#$%&'*+.^_`|~0-9A-Za-z-]+$")
# Credential-bearing headers the agent must not set per call while config auth
# is on, and must not place in defaultHeaders.
_CREDENTIAL_HEADERS = frozenset({'authorization', 'proxy-authorization', 'cookie', 'host'})
# Body-derived headers: a default would win over multipart/json boundaries.
_BODY_HEADERS = frozenset({'content-type', 'content-length', 'transfer-encoding'})
_RESERVED_DEFAULT_HEADERS = _CREDENTIAL_HEADERS | _BODY_HEADERS
# The authentication types the schema offers; ``none`` sends no configured credential.
_AUTH_TYPES = ('none', 'bearer', 'basic', 'api_key', 'connection')

#: The credential type the connection mode asks the server for (services.json "credentials")
CONNECTION_TYPE = 'http'

#: The ways an HTTP API connection sends its credential (its apiAuth field)
_CONNECTION_AUTHS = ('bearer', 'basic', 'api_key')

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
        fields: The connection's fields as the server handed them (``apiAuth``, ``apiToken``, ``apiUsername``,
            ``apiPassword``, ``apiHeaderName``).

    Returns:
        The credential: bearer, basic or an API key header.

    Raises:
        ValueError: A field the connection's credential type needs is empty, or the API key header is Host, a
            hop-by-hop header or a body header. Never quotes a secret.
    """
    auth = _config_text(fields, 'apiAuth') or 'bearer'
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


def _config_text(cfg: Mapping, key: str) -> str:
    value = cfg.get(key)
    return value.strip() if isinstance(value, str) else ''


def _auth_type(value: object) -> str:
    """The configured authentication type, normalized; absent, None or blank is the schema's default ``none``.

    Args:
        value: The control's ``authType`` as its configuration holds it.

    Returns:
        One of ``none``, ``bearer``, ``basic`` or ``api_key``.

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


def _check_wire_value(label: str, value: str, setting: str) -> None:
    """Reject config values that must never be sent as-is.

    Args:
        label: The value's name, first in every message.
        value: The value to be sent.
        setting: Where the value is written, as the form shows it: one of the node's settings by its title,
            or the HTTP API connection. Named when the value holds a placeholder, which no pipeline takes.
    """
    if _UNRESOLVED_PLACEHOLDER.search(value) or '<REDACTED>' in value:
        raise ValueError(f'{label} holds a placeholder no pipeline takes; write the value itself in {setting}')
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


class IGlobal(IGlobalBase):
    """The control of http_request holds every guardrail but the default headers, which a call's settings add."""

    #: The compiled URL whitelist every call of the control is held to (the node's setting); empty allows any public URL
    url_patterns: tuple = ()
    #: The credential type every call of the control sends (the node's setting); ``none`` sends no configured credential
    auth_type: str = 'none'
    #: The credential every call of the control sends, in the per-call ``auth`` shape (the node's setting); None sends none
    config_auth: Optional[dict] = None
    #: The HTTP methods every call of the control may send (the node's setting); a switch that is not true is off
    enabled_methods: frozenset = frozenset()
    #: The rate limits every call of the control is counted against (the node's setting); None when limiting is off
    limits: Optional[RateLimits] = RateLimits(DEFAULT_MAX_PER_SECOND, DEFAULT_MAX_PER_MINUTE, DEFAULT_MAX_CONCURRENT)
    #: The connection's origin, in the connection mode only (set on the instance then); None in every other mode
    origin: Optional[ConnectionOrigin] = None
    #: A connection's own CA, pinned: the file requests verifies against, and its text (set on the instance then)
    ca_bundle: Optional[str] = None
    ca_pem: str = ''

    def beginGlobal(self) -> None:
        """Read the whitelist, the credential, the allowed methods and the rate limits from the control's configuration.

        Raises:
            ValueError: A whitelist row, the authentication type, the credential or a rate
                limit is malformed, or a credential is configured without a whitelist that
                pins exact https hosts.
        """
        config = self.config

        # The whitelist and the authentication type are the node's settings, not params: a call
        # cannot widen the hosts it may reach or turn a credential on. Fail safe: an absent or
        # None whitelist is the empty one, which allows every public URL only while no
        # credential or default header is configured; an absent or None type is the schema's
        # default, none, which sends no configured credential
        self.url_patterns = tuple(self._build_whitelist(config))
        self.auth_type = _auth_type(config.get('authType'))

        # The credential, the header an API key travels in included, is the node's setting too: a
        # call cannot move the key into another header. An incomplete credential fails the start.
        # In the connection mode it is the connection's, and so is the origin every call is held to
        if self.auth_type == 'connection':
            self.config_auth, self.origin = self._fetch_connection()
        else:
            self.config_auth = self._build_config_auth(config, self.auth_type)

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

            # A configured credential refuses the start without a pinned whitelist, before any call. A connection's
            # credential is pinned by the connection's origin instead (checked on every call), so a whitelist there
            # is optional and only narrows it
            if self.origin is None:
                self._require_pinned_whitelist(
                    list(self.url_patterns), 'authType is set' if self.auth_type != 'none' else None
                )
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
        for name in ('config_auth', 'origin', 'ca_pem', 'ca_bundle'):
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

    def _fetch_connection(self) -> tuple[dict, ConnectionOrigin]:
        """
        The HTTP API connection's credential and origin, fetched from the server for this control.

        Returns:
            The credential in the per-call ``auth`` shape, and the origin every call is held to.

        Raises:
            ValueError: The node has no connection (the server's refusal, in its words, with what to do), or the
                connection's URL or credential is unusable. Never quotes a secret.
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
        self._pin_connection_ca(str(fields.get('caCertificate') or ''))
        return auth, origin

    def guardrails(self, cfg: Mapping) -> Guardrails:
        """
        One call's guardrails: the control's settings, and the call's default headers.

        Args:
            cfg: The call's settings. Only its ``defaultHeaders`` is read: the whitelist,
                the credential, the allowed methods and the rate limits are the control's.

        Returns:
            The control's allowed methods, compiled whitelist and credential, the call's
            default headers, and the control's rate limits (None when rate limiting is off).

        Raises:
            ValueError: A default header is malformed or names the configured API key's
                header, or a default header would travel without a pinned https whitelist.
        """
        url_patterns = list(self.url_patterns)
        config_auth = copy.deepcopy(self.config_auth)
        default_headers = self._build_default_headers(cfg)
        self._refuse_credential_default_header(default_headers, config_auth)
        # The connection's origin pins where its credential and the default headers go; every other mode needs the
        # pinned whitelist for them, as before
        if self.origin is None:
            self._require_pinned_whitelist(url_patterns, self._whitelist_reason(config_auth, default_headers))
        return Guardrails(
            set(self.enabled_methods),
            url_patterns,
            config_auth,
            default_headers,
            self.limits,
            self.origin,
            self.ca_bundle,
            self.ca_pem,
        )

    @staticmethod
    def _refuse_credential_default_header(default_headers: dict[str, str], config_auth: dict | None) -> None:
        """Refuse a default header that names the configured API key's header, in any letter case.

        The credential headers every type sends are refused by ``_build_default_headers``;
        this adds the header an ``api_key`` credential travels in, so a call's default
        headers can neither carry a second value for it nor shadow it.

        Args:
            default_headers: The call's default headers, by name.
            config_auth: The control's credential, or None.

        Raises:
            ValueError: A default header names the configured API key's header.
        """
        if config_auth is None or config_auth.get('type') != 'api_key':
            return
        key = str(config_auth['api_key']['key']).lower()
        if any(name.lower() == key for name in default_headers):
            raise ValueError(
                'defaultHeaders cannot name the API key header; the configured key is the only value it carries'
            )

    @staticmethod
    def _build_config_auth(cfg: Mapping, auth_type: str) -> dict | None:
        """Read the configured credential into the same shape as a per-call ``auth`` object.

        Returns ``None`` when ``auth_type`` is ``none``. Every other type must be
        complete and must not carry a ``${...}`` placeholder, which no pipeline takes: a
        credential that is configured but silently dropped is the failure this
        node exists to avoid. The schema pins ``authType`` to its options and
        requires the branch's fields; the checks here cover the wire grammar.

        Args:
            cfg: The control's configuration, flattened to its authType branch.
            auth_type: The control's normalized authentication type (``_auth_type``).
        """
        if auth_type == 'none':
            return None

        if auth_type == 'bearer':
            token = _config_text(cfg, 'authToken')
            if not token:
                raise ValueError('authType is "bearer" but authToken is empty')
            _check_wire_value('authToken', token, 'the Bearer token setting')
            return {'type': 'bearer', 'bearer': {'token': token}}

        if auth_type == 'basic':
            username = _config_text(cfg, 'authUsername')
            password = _config_text(cfg, 'authPassword')
            if not username:
                raise ValueError('authType is "basic" but authUsername is empty')
            _check_wire_value('authUsername', username, 'the Basic auth username setting')
            _check_wire_value('authPassword', password, 'the Basic auth password setting')
            return {'type': 'basic', 'basic': {'username': username, 'password': password}}

        name = _config_text(cfg, 'authHeaderName')
        value = _config_text(cfg, 'authHeaderValue')
        if not name:
            raise ValueError('authType is "api_key" but authHeaderName is empty')
        if not _HEADER_NAME.match(name):
            raise ValueError('authHeaderName is not a valid HTTP header name')
        if name.lower() == 'host':
            raise ValueError('authHeaderName cannot be Host; it is derived from the validated URL')
        if not value:
            raise ValueError('authType is "api_key" but authHeaderValue is empty')
        _check_wire_value('authHeaderValue', value, 'the API key value setting')
        return {'type': 'api_key', 'api_key': {'key': name, 'value': value, 'add_to': 'header'}}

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
            if name.lower() in _RESERVED_DEFAULT_HEADERS:
                raise ValueError(
                    f'defaultHeaders entry {index + 1}: {name} cannot be a default header; '
                    'use the Authentication fields for credentials'
                )
            if name.lower() in seen:
                raise ValueError(f'defaultHeaders entry {index + 1}: {name} is listed more than once')
            _check_wire_value(f'defaultHeaders entry {index + 1} ({name})', value, 'the Default headers setting')
            seen.add(name.lower())
            headers[name] = value
        return headers

    @staticmethod
    def _whitelist_reason(config_auth: dict | None, default_headers: dict[str, str] | None) -> str | None:
        """Why a pinned https whitelist is mandatory, or None when it is optional."""
        if config_auth is not None:
            return 'authType is set'
        if default_headers:
            return 'defaultHeaders is set'
        return None

    @staticmethod
    def _require_pinned_whitelist(patterns: list[re.Pattern], reason: str | None) -> None:
        """Configured credentials and default headers may only travel to exact https hosts."""
        if not reason:
            return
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
