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
HTTP Request tool node instance.

Exposes a single ``http_request`` tool that can call public HTTP API endpoints.
Security guardrails (allowed methods, URL whitelist, and public-network-only
destinations) are enforced before every request. A credential configured on
the node replaces per-call auth; default headers are merged under the call's.
With the ``connection`` credential source (``authMode``) the call instead
names a path on the connection's server and goes through the egress proxy,
which writes the connection's credential; per-call credentials are refused.
"""

from __future__ import annotations

import json

from ai.common.utils import url_matches_pattern
from rocketlib import IInstanceBase, tool_function

from .http_client import _build_final_url, connection_path, execute_connection_request, execute_request
from .IGlobal import IGlobal, _CREDENTIAL_HEADERS
from .rate_limiter import StateRateLimiter, limiter_id


class IInstance(IInstanceBase):
    IGlobal: IGlobal

    @tool_function(
        input_schema={
            'type': 'object',
            'required': ['url', 'method'],
            'properties': {
                'url': {
                    'type': 'string',
                    'description': 'Full URL, e.g. https://api.example.com/users/1',
                },
                'method': {
                    'type': 'string',
                    'enum': ['DELETE', 'GET', 'HEAD', 'OPTIONS', 'PATCH', 'POST', 'PUT'],
                    'description': 'HTTP method',
                },
                'body_json': {
                    'description': 'JSON body for POST/PUT/PATCH. Pass a JSON object directly (e.g. {"name": "foo"}) — it will be serialized automatically.',
                },
                'query_params': {
                    'type': 'object',
                    'description': 'Key-value query parameters appended to the URL',
                    'additionalProperties': {'type': 'string'},
                },
                'headers': {
                    'type': 'object',
                    'description': 'Custom HTTP headers',
                    'additionalProperties': {'type': 'string'},
                },
                'bearer_token': {
                    'type': 'string',
                    'description': 'Bearer token for Authorization header. Just pass the token string.',
                },
                'basic_auth': {
                    'type': 'object',
                    'description': 'Basic auth credentials',
                    'properties': {'username': {'type': 'string'}, 'password': {'type': 'string'}},
                },
                'timeout': {
                    'type': 'number',
                    'description': 'Request timeout in seconds. Defaults to 30. Increase for slow APIs (max 300).',
                },
                'path_params': {
                    'type': 'object',
                    'description': 'Path-only parameter replacements (e.g. {"id": "123"} replaces :id in the URL path)',
                    'additionalProperties': {'type': 'string'},
                },
                'auth': {
                    'type': 'object',
                    'description': 'Advanced auth config. Prefer bearer_token or basic_auth shortcuts instead.',
                    'properties': {
                        'type': {'type': 'string', 'enum': ['api_key', 'basic', 'bearer', 'none']},
                        'basic': {
                            'type': 'object',
                            'properties': {'username': {'type': 'string'}, 'password': {'type': 'string'}},
                        },
                        'bearer': {'type': 'object', 'properties': {'token': {'type': 'string'}}},
                        'api_key': {
                            'type': 'object',
                            'properties': {
                                'key': {'type': 'string'},
                                'value': {'type': 'string'},
                                'add_to': {'type': 'string', 'enum': ['header', 'query_param']},
                            },
                        },
                    },
                },
                'body': {
                    'type': 'object',
                    'description': 'Advanced body config. Prefer body_json shortcut for JSON payloads.',
                    'properties': {
                        'type': {'type': 'string', 'enum': ['form_data', 'none', 'raw', 'x_www_form_urlencoded']},
                        'raw': {
                            'type': 'object',
                            'properties': {
                                'content': {'type': 'string'},
                                'content_type': {
                                    'type': 'string',
                                    'enum': [
                                        'application/json',
                                        'application/xml',
                                        'text/html',
                                        'text/javascript',
                                        'text/plain',
                                    ],
                                },
                            },
                        },
                        'form_data': {'type': 'object', 'additionalProperties': {'type': 'string'}},
                        'urlencoded': {'type': 'object', 'additionalProperties': {'type': 'string'}},
                    },
                },
            },
        },
        description=(
            'Make an HTTP request. Required: "url" and "method". '
            'For JSON bodies, pass "body_json" as a JSON object (e.g. {"name": "foo"}) — it is serialized automatically. '
            'For bearer auth, pass "bearer_token" as a string. '
            'For basic auth, pass "basic_auth": {"username": "...", "password": "..."}. '
            'If the node is configured with authentication it is applied automatically; do not pass auth then. '
            'Non-public network destinations are blocked, and redirects are returned without being followed. '
            'Optional: "headers", "query_params", "path_params", "timeout" (seconds, default 30, max 300).'
        ),
    )
    def http_request(self, args):
        """Make an HTTP request with security guardrails."""
        if not isinstance(args, dict):
            raise ValueError('Tool input must be a JSON object (dict)')

        # This call's guardrails, from its settings
        guardrails = self._guardrails()
        # The connection credential source is a mode of its own; the settings path below is unchanged
        if getattr(guardrails, 'on_connection', False):
            return self._http_request_on_connection(args, guardrails)
        config_auth = guardrails.config_auth
        url_patterns = list(guardrails.url_patterns or [])
        enabled_methods = set(guardrails.enabled_methods or ())
        default_headers = dict(guardrails.default_headers or {})

        # A configured credential is the only credential: reject per-call auth
        # before shortcuts fold it into the canonical ``auth`` object.
        if config_auth is not None:
            _reject_per_call_auth(args, config_auth)

        # Expand convenience shortcuts into canonical form
        _normalize_shortcuts(args)

        # Resolve every URL-affecting option before whitelist matching. The
        # execution helper uses the same final-URL construction path.
        self._validate_guardrails(args, enabled_methods, url_patterns)

        # Enforce the call's rate limits, counted in the control's state, before executing the request
        rate_limiter = self._limiter()
        slot = rate_limiter.acquire() if rate_limiter is not None else None

        try:
            return execute_request(
                url=args.get('url'),
                method=args.get('method', 'GET'),
                query_params=args.get('query_params'),
                path_params=args.get('path_params'),
                headers=_merge_headers(default_headers, args.get('headers')),
                auth=config_auth if config_auth is not None else args.get('auth'),
                body=args.get('body'),
                timeout=args.get('timeout'),
            )
        finally:
            if rate_limiter is not None:
                rate_limiter.release(slot)

    def _http_request_on_connection(self, args, guardrails):
        """
        One request on the node's connection (authMode ``connection``): a path on its server, through the egress proxy.

        The node adds no credential: the proxy writes the connection's. Per-call
        credentials are refused (the connection mode decides auth), and a full
        URL is refused as another origin, since the connection reaches only its
        own server, whose URL the node never sees. A proxy refusal is raised by
        the session in the proxy's words (``ProxyRefused``).

        Args:
            args: The tool's input.
            guardrails: This call's guardrails, on the connection.

        Returns:
            The structured response, as off the connection.
        """
        _reject_per_call_auth_on_connection(args)
        _normalize_shortcuts(args)
        path = self._validate_guardrails(
            args, set(guardrails.enabled_methods or ()), list(guardrails.url_patterns or []), on_connection=True
        )

        control = getattr(self, 'IGlobal', None)
        if control is None or getattr(control, 'session', None) is None:
            raise ValueError(
                "This node's credential source is its connection, which it was not started with: "
                'choose a connection for it (Settings > Agent Connections)'
            )

        rate_limiter = self._limiter()
        slot = rate_limiter.acquire() if rate_limiter is not None else None
        try:
            return execute_connection_request(
                session=control.session,
                base_url=control.base_url,
                path=path,
                method=args.get('method', 'GET'),
                query_params=args.get('query_params'),
                headers=_merge_headers(dict(guardrails.default_headers or {}), args.get('headers')),
                body=args.get('body'),
                timeout=args.get('timeout'),
            )
        finally:
            if rate_limiter is not None:
                rate_limiter.release(slot)

    def _guardrails(self):
        """This call's guardrails, built from its settings once per binding."""
        guardrails = self.__dict__.get('_http_guardrails')
        if guardrails is None:
            guardrails = IGlobal.guardrails(self.settings)
            self.__dict__['_http_guardrails'] = guardrails
        return guardrails

    def _limiter(self):
        """
        This call's rate limiter over the caller's state, or None when rate limiting is off.

        The counters live in ``self.state``, so every replica serving the caller
        counts against the same limits, under the limiter named by the URL
        whitelist this call may reach (``limiter_id``): every http node of the
        caller with that whitelist shares them. On the connection the limits
        protect the connection's server: the limiter is named by the connection.
        """
        # Built once per binding: the call's guardrails name its limits and the URLs they protect
        if '_http_limiter' not in self.__dict__:
            guardrails = self._guardrails()
            if getattr(guardrails, 'on_connection', False):
                connection = getattr(getattr(self, 'IGlobal', None), 'connection_id', '') or ''
                limiter = limiter_id([f'connection {connection}'])
            else:
                limiter = limiter_id(pattern.pattern for pattern in guardrails.url_patterns or [])
            self.__dict__['_http_limiter'] = (
                StateRateLimiter(self.state, guardrails.limits, limiter) if guardrails.limits else None
            )
        return self.__dict__['_http_limiter']

    def _validate_guardrails(self, args, enabled_methods=None, url_patterns=None, on_connection=False):
        """Enforce allowed methods + URL whitelist from config; on the connection, the path rule instead of the whitelist.

        Returns:
            The canonical final URL; on the connection, the path on its server.
        """
        if enabled_methods is None:
            enabled_methods = self._guardrails().enabled_methods or set()
        if url_patterns is None:
            url_patterns = self._guardrails().url_patterns or []

        valid_methods = {'GET', 'POST', 'PUT', 'PATCH', 'DELETE', 'HEAD', 'OPTIONS'}
        valid_auth_types = {'none', 'basic', 'bearer', 'api_key'}
        valid_body_types = {'none', 'raw', 'form_data', 'x_www_form_urlencoded'}
        valid_raw_content_types = {'application/json', 'text/plain', 'application/xml', 'text/html', 'text/javascript'}

        method = args.get('method')
        if not method or not isinstance(method, str):
            raise ValueError('method is required and must be a non-empty string')
        if method.upper() not in valid_methods:
            raise ValueError(f'method must be one of {sorted(valid_methods)}; got {method!r}')
        if method.upper() not in enabled_methods:
            raise ValueError(
                f'HTTP method "{method.upper()}" is not allowed. Enabled methods: {", ".join(sorted(enabled_methods))}'
            )

        url = args.get('url')
        if not url or not isinstance(url, str):
            raise ValueError('url is required and must be a non-empty string')
        if on_connection:
            # A path on the connection's server only: a full URL (another origin) is refused here
            resolved_url = connection_path(url, args.get('path_params'))
        else:
            resolved_url = _build_final_url(
                url,
                path_params=args.get('path_params'),
                query_params=args.get('query_params'),
                auth=args.get('auth'),
            )
            if url_patterns and not any(url_matches_pattern(pattern, resolved_url) for pattern in url_patterns):
                raise ValueError('URL does not match any allowed URL pattern.')

        headers = args.get('headers')
        if headers is not None and not isinstance(headers, dict):
            raise ValueError('headers must be a JSON object')

        auth = args.get('auth')
        if auth is not None:
            if not isinstance(auth, dict):
                raise ValueError('auth must be a JSON object')
            auth_type_val = auth.get('type', 'none')
            if not isinstance(auth_type_val, str):
                raise ValueError('auth.type must be a string')
            auth_type = auth_type_val.strip().lower()
            if auth_type not in valid_auth_types:
                raise ValueError(f'auth.type must be one of {sorted(valid_auth_types)}; got {auth_type!r}')
            if auth_type == 'basic':
                basic = auth.get('basic')
                if not isinstance(basic, dict):
                    raise ValueError('auth.basic must be a JSON object with username and password')

        body = args.get('body')
        if body is not None:
            if not isinstance(body, dict):
                raise ValueError('body must be a JSON object')
            body_type_val = body.get('type', 'none')
            if not isinstance(body_type_val, str):
                raise ValueError('body.type must be a string')
            body_type = body_type_val.strip().lower()
            if body_type not in valid_body_types:
                raise ValueError(f'body.type must be one of {sorted(valid_body_types)}; got {body_type!r}')
            if body_type == 'raw':
                raw = body.get('raw')
                if not isinstance(raw, dict):
                    raise ValueError('body.raw must be a JSON object')
                ct_val = raw.get('content_type', 'application/json')
                if not isinstance(ct_val, str):
                    raise ValueError('body.raw.content_type must be a string')
                ct = ct_val.strip().lower()
                if ct not in valid_raw_content_types:
                    raise ValueError(
                        f'body.raw.content_type must be one of {sorted(valid_raw_content_types)}; got {ct!r}'
                    )

        return resolved_url


def _reject_per_call_auth(args, config_auth):
    """Refuse any caller-supplied credential while the node carries its own.

    Covers the shortcuts, the advanced ``auth`` object (``type: none`` is
    harmless and allowed), the ``Authorization`` header, and the header the
    configured API key occupies, so the caller can neither replace nor
    shadow the configured credential.
    """
    supplied = [key for key in ('bearer_token', 'basic_auth') if args.get(key) is not None]
    auth = args.get('auth')
    if auth is not None and not (isinstance(auth, dict) and str(auth.get('type', 'none')).strip().lower() == 'none'):
        supplied.append('auth')

    reserved = set(_CREDENTIAL_HEADERS)
    if config_auth.get('type') == 'api_key':
        reserved.add(str(config_auth['api_key']['key']).lower())
    headers = args.get('headers')
    if isinstance(headers, dict):
        supplied.extend(f'headers.{name}' for name in headers if isinstance(name, str) and name.lower() in reserved)

    if supplied:
        raise ValueError(
            f'This node sends its configured authentication; per-call credentials ({", ".join(supplied)}) are not allowed'
        )


def _reject_per_call_auth_on_connection(args):
    """Refuse any caller-supplied credential while the node's credential source is its connection.

    The same inputs :func:`_reject_per_call_auth` refuses (the shortcuts, an
    ``auth`` object other than ``type: none``, and the credential-bearing
    headers), named in a sentence saying the connection decides auth. A
    per-call ``authType`` is refused by the guardrails themselves.
    """
    supplied = [key for key in ('bearer_token', 'basic_auth') if args.get(key) is not None]
    auth = args.get('auth')
    if auth is not None and not (isinstance(auth, dict) and str(auth.get('type', 'none')).strip().lower() == 'none'):
        supplied.append('auth')
    headers = args.get('headers')
    if isinstance(headers, dict):
        supplied.extend(
            f'headers.{name}' for name in headers if isinstance(name, str) and name.lower() in _CREDENTIAL_HEADERS
        )
    if supplied:
        raise ValueError(
            "This node's credential source is its connection, which decides auth; "
            f'per-call credentials ({", ".join(supplied)}) are not allowed'
        )


def _merge_headers(defaults, per_call):
    """Per-call headers replace same-named defaults, case-insensitively."""
    merged = dict(defaults or {})
    if not per_call:
        return merged
    for name, value in per_call.items():
        lowered = name.lower() if isinstance(name, str) else name
        for existing in [key for key in merged if isinstance(key, str) and key.lower() == lowered]:
            del merged[existing]
        merged[name] = value
    return merged


def _normalize_shortcuts(args):
    """Expand convenience shortcuts (body_json, bearer_token, basic_auth) into canonical form."""
    body_json = args.pop('body_json', None)
    if body_json is not None and not args.get('body'):
        content_str = (
            json.dumps(body_json)
            if isinstance(body_json, (dict, list))
            else body_json
            if isinstance(body_json, str)
            else json.dumps(body_json)
        )
        args['body'] = {'type': 'raw', 'raw': {'content': content_str, 'content_type': 'application/json'}}

    bearer_token = args.pop('bearer_token', None)
    if bearer_token is not None and not args.get('auth'):
        args['auth'] = {'type': 'bearer', 'bearer': {'token': str(bearer_token)}}

    basic_auth = args.pop('basic_auth', None)
    if isinstance(basic_auth, dict) and not args.get('auth'):
        args['auth'] = {'type': 'basic', 'basic': basic_auth}
