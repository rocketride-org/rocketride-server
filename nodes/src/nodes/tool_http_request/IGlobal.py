# =============================================================================
# MIT License
# Copyright (c) 2026 Aparavi Software AG
# =============================================================================

"""
HTTP Request tool node - the guardrails of one call.

The control holds the two settings that decide where a configured credential
may travel: the URL whitelist and the authentication type. They are the
node's configuration, read once in ``beginGlobal``, so a call cannot widen the
hosts it may reach or turn a credential on. ``IGlobal.guardrails`` adds one
call's settings to them: its allowed methods, the configured credential's
fields, the default headers and the rate limits, which the instance counts in
``self.state`` so every replica serving the control shares them. The schema
types and bounds every leaf and requires each auth branch's credential fields;
this module keeps the semantic checks the schema cannot express (header
grammar, placeholder residue, the pinned-https whitelist a configured
credential demands).
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from typing import NamedTuple, Optional

from rocketlib import IGlobalBase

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

# A ${...} left in a config value means the engine found no variable for it.
_UNRESOLVED_PLACEHOLDER = re.compile(r'\$\{[^}]*\}')
# RFC 9110 field-name token.
_HEADER_NAME = re.compile(r"^[!#$%&'*+.^_`|~0-9A-Za-z-]+$")
# Credential-bearing headers the agent must not set per call while config auth
# is on, and must not place in defaultHeaders.
_CREDENTIAL_HEADERS = frozenset({'authorization', 'proxy-authorization', 'cookie', 'host'})
# Body-derived headers: a default would win over multipart/json boundaries.
_BODY_HEADERS = frozenset({'content-type', 'content-length', 'transfer-encoding'})
_RESERVED_DEFAULT_HEADERS = _CREDENTIAL_HEADERS | _BODY_HEADERS
# The authentication types the schema offers; ``none`` sends no configured credential.
_AUTH_TYPES = ('none', 'bearer', 'basic', 'api_key')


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


def _check_wire_value(label: str, value: str) -> None:
    """Reject config values that must never be sent as-is."""
    unresolved = _UNRESOLVED_PLACEHOLDER.search(value)
    if unresolved:
        raise ValueError(
            f'{label} still contains the unresolved placeholder {unresolved.group(0)}; '
            'set that variable in the org, team, or user environment'
        )
    if '<REDACTED>' in value:
        raise ValueError(
            f'{label} references a variable outside the ROCKETRIDE_* namespace; only ${{ROCKETRIDE_*}} resolves'
        )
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


class IGlobal(IGlobalBase):
    """The control of http_request holds its URL whitelist and authentication type; a call's settings add the rest."""

    #: The compiled URL whitelist every call of the control is held to (the node's setting); empty allows any public URL
    url_patterns: tuple = ()
    #: The credential type every call of the control sends (the node's setting); ``none`` sends no configured credential
    auth_type: str = 'none'

    def beginGlobal(self) -> None:
        """Read the URL whitelist and the authentication type from the control's configuration.

        Raises:
            ValueError: A whitelist row or the authentication type is malformed, or a
                credential is configured without a whitelist that pins exact https hosts.
        """
        config = self.config

        # The whitelist and the authentication type are the node's settings, not params: a call
        # cannot widen the hosts it may reach or turn a credential on. Fail safe: an absent or
        # None whitelist is the empty one, which allows every public URL only while no
        # credential or default header is configured; an absent or None type is the schema's
        # default, none, which sends no configured credential
        self.url_patterns = tuple(self._build_whitelist(config))
        self.auth_type = _auth_type(config.get('authType'))

        # A configured credential refuses the start without a pinned whitelist, before any call
        self._require_pinned_whitelist(list(self.url_patterns), 'authType is set' if self.auth_type != 'none' else None)

    def guardrails(self, cfg: Mapping) -> Guardrails:
        """
        One call's guardrails: the control's whitelist and authentication type, and the call's settings.

        Args:
            cfg: The call's settings: the control's authType branch flattened beside the
                guardrails, the booleans and integers validated by the schema. Its
                ``urlWhitelist`` and ``authType`` are never read: those are the control's.

        Returns:
            The allowed methods, the control's compiled whitelist, the configured credential,
            the default headers and the rate limits (None when rate limiting is off).

        Raises:
            ValueError: A setting the schema cannot check is malformed, or a credential or
                default header would travel without a pinned https whitelist.
        """
        enabled_methods = self._build_methods(cfg)
        url_patterns = list(self.url_patterns)
        config_auth = self._build_config_auth(cfg, self.auth_type)
        default_headers = self._build_default_headers(cfg)
        self._require_pinned_whitelist(url_patterns, self._whitelist_reason(config_auth, default_headers))
        return Guardrails(enabled_methods, url_patterns, config_auth, default_headers, self._build_rate_limits(cfg))

    @staticmethod
    def _build_config_auth(cfg: Mapping, auth_type: str) -> dict | None:
        """Read the configured credential into the same shape as a per-call ``auth`` object.

        Returns ``None`` when ``auth_type`` is ``none``. Every other type must be
        complete and must not carry an unresolved ``${...}`` placeholder: a
        credential that is configured but silently dropped is the failure this
        node exists to avoid. The schema pins ``authType`` to its options and
        requires the branch's fields; the checks here cover the wire grammar.

        Args:
            cfg: The call's settings, flattened to the control's authType branch.
            auth_type: The control's normalized authentication type (``_auth_type``).
        """
        if auth_type == 'none':
            return None

        if auth_type == 'bearer':
            token = _config_text(cfg, 'authToken')
            if not token:
                raise ValueError('authType is "bearer" but authToken is empty')
            _check_wire_value('authToken', token)
            return {'type': 'bearer', 'bearer': {'token': token}}

        if auth_type == 'basic':
            username = _config_text(cfg, 'authUsername')
            password = _config_text(cfg, 'authPassword')
            if not username:
                raise ValueError('authType is "basic" but authUsername is empty')
            _check_wire_value('authUsername', username)
            _check_wire_value('authPassword', password)
            return {'type': 'basic', 'basic': {'username': username, 'password': password}}

        name = _config_text(cfg, 'authHeaderName')
        value = _config_text(cfg, 'authHeaderValue')
        if not name:
            raise ValueError('authType is "api_key" but authHeaderName is empty')
        if not _HEADER_NAME.match(name):
            raise ValueError(f'authHeaderName {name!r} is not a valid HTTP header name')
        if name.lower() == 'host':
            raise ValueError('authHeaderName cannot be Host; it is derived from the validated URL')
        if not value:
            raise ValueError('authType is "api_key" but authHeaderValue is empty')
        _check_wire_value('authHeaderValue', value)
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
            _check_wire_value(f'defaultHeaders entry {index + 1} ({name})', value)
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
        """Read the allowed-methods checkboxes from one call's settings."""
        enabled: set[str] = set()
        for method, flag in _METHOD_FLAGS.items():
            if cfg.get(flag, method in ('GET', 'POST', 'PUT', 'PATCH', 'DELETE')):
                enabled.add(method)
        return enabled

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
        """Read the rate limits from one call's settings.

        The schema delivers three non-negative integers. All three at ``0``
        means the user opted out of rate limiting (``None``); a single ``0``
        keeps that knob's default, as its description says.
        """
        per_second = cfg.get('rateLimitPerSecond', DEFAULT_MAX_PER_SECOND)
        per_minute = cfg.get('rateLimitPerMinute', DEFAULT_MAX_PER_MINUTE)
        concurrent = cfg.get('maxConcurrentRequests', DEFAULT_MAX_CONCURRENT)

        if per_second == 0 and per_minute == 0 and concurrent == 0:
            return None

        return RateLimits(
            per_second=per_second or DEFAULT_MAX_PER_SECOND,
            per_minute=per_minute or DEFAULT_MAX_PER_MINUTE,
            concurrent=concurrent or DEFAULT_MAX_CONCURRENT,
        )
