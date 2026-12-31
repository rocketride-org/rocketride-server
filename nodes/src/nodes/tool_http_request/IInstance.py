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
Security guardrails (allowed methods, URL whitelist, rate limits and
public-network-only destinations) are enforced before every request. The
methods, the whitelist, the credential and the limits are the control's
configuration (``IGlobal``), so a call's settings cannot widen them. The
node's HTTP API connection's credential replaces per-call auth; default
headers, with the connection's secret headers over them, are merged under the
call's, and a call may not set a secret header's name.
"""

from __future__ import annotations

import json

from ai.common.utils import url_matches_pattern
from rocketlib import IInstanceBase, tool_function

from .http_client import _build_final_url, execute_request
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
            'The response body is capped (1 MiB unless the node sets another size); a longer one is cut, '
            'with truncated: true and json: null. '
            'Optional: "headers", "query_params", "path_params", "timeout" (seconds, default 30, max 300).'
        ),
    )
    def http_request(self, args):
        """Make an HTTP request with security guardrails."""
        if not isinstance(args, dict):
            raise ValueError('Tool input must be a JSON object (dict)')

        # This call's guardrails: the control's methods, whitelist, credential and limits, and the call's default headers
        guardrails = self._guardrails()
        config_auth = guardrails.config_auth
        url_patterns = list(guardrails.url_patterns or [])
        enabled_methods = set(guardrails.enabled_methods or ())
        default_headers = dict(guardrails.default_headers or {})

        # The connection's credential is the only credential: reject per-call auth
        # before shortcuts fold it into the canonical ``auth`` object.
        if config_auth is not None:
            _reject_per_call_auth(args, config_auth, guardrails.secret_header_names)

        # Expand convenience shortcuts into canonical form
        _normalize_shortcuts(args)

        # Resolve every URL-affecting option before whitelist matching. The
        # execution helper uses the same final-URL construction path.
        self._validate_guardrails(args, enabled_methods, url_patterns)

        # Enforce the control's rate limits, counted in the caller's state, before executing the request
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
                origin=guardrails.origin,
                ca_bundle=guardrails.ca_bundle,
                ca_pem=guardrails.ca_pem,
                max_body_bytes=guardrails.max_body_bytes,
                process=self.process,
            )
        finally:
            if rate_limiter is not None:
                rate_limiter.release(slot)

    def _guardrails(self):
        """This call's guardrails, built once per binding: the control's settings, the call's default headers."""
        guardrails = self.__dict__.get('_http_guardrails')
        if guardrails is None:
            # The methods, the whitelist, the credential and the limits are the control's (IGlobal), never the
            # call's; a call's settings that still name one are refused when its overlay is built
            guardrails = self.IGlobal.guardrails(self.settings)
            self.__dict__['_http_guardrails'] = guardrails
        return guardrails

    def _limiter(self):
        """
        This call's rate limiter over the caller's state, or None when rate limiting is off.

        The counters live in ``self.state``, so every replica serving the caller
        counts against the same limits, under the limiter named by the control's
        URL whitelist (``limiter_id``): every http node of the caller with that
        whitelist shares them.
        """
        # Built once per binding: the control's limits and the URLs they protect, from the call's guardrails
        if '_http_limiter' not in self.__dict__:
            guardrails = self._guardrails()
            limiter = limiter_id(pattern.pattern for pattern in guardrails.url_patterns or [])
            self.__dict__['_http_limiter'] = (
                StateRateLimiter(self.state, guardrails.limits, limiter) if guardrails.limits else None
            )
        return self.__dict__['_http_limiter']

    def _validate_guardrails(self, args, enabled_methods=None, url_patterns=None):
        """Enforce the control's allowed methods and URL whitelist."""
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


def _reject_per_call_auth(args, config_auth, secret_header_names):
    """Refuse any caller-supplied credential while the node sends its connection's.

    Covers the shortcuts, the advanced ``auth`` object (``type: none`` is
    harmless and allowed), the ``Authorization`` header, the header the
    connection's API key occupies, and the connection's secret headers
    (``secret_header_names``, lower-cased), so the caller can neither replace
    nor shadow the connection's credential.
    """
    supplied = [key for key in ('bearer_token', 'basic_auth') if args.get(key) is not None]
    auth = args.get('auth')
    if auth is not None and not (isinstance(auth, dict) and str(auth.get('type', 'none')).strip().lower() == 'none'):
        supplied.append('auth')

    reserved = set(_CREDENTIAL_HEADERS) | set(secret_header_names)
    if config_auth.get('type') == 'api_key':
        reserved.add(str(config_auth['api_key']['key']).lower())
    headers = args.get('headers')
    if isinstance(headers, dict):
        supplied.extend(f'headers.{name}' for name in headers if isinstance(name, str) and name.lower() in reserved)

    if supplied:
        raise ValueError(
            f'This node sends its configured authentication; per-call credentials ({", ".join(supplied)}) are not allowed'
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
