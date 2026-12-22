# =============================================================================
# RocketRide Engine
# =============================================================================
# MIT License
# Copyright (c) 2026 Aparavi Software AG
# =============================================================================

"""AgentKit REST calls and per-control policy."""

import json
import re
import time
from fnmatch import fnmatchcase
from threading import Lock

import httpx

_ACRONYM_RE = re.compile(r'(?<=[A-Z])(?=[A-Z][a-z])')
_CAMEL_RE = re.compile(r'([a-z0-9])([A-Z])')
_TOKEN_SPLIT_RE = re.compile(r'[^a-z0-9]+')
_READ_VERBS = frozenset({'get', 'list', 'search', 'fetch', 'read'})
_WRITE_VERBS = frozenset(
    {
        'add',
        'append',
        'approve',
        'archive',
        'assign',
        'bookmark',
        'cancel',
        'clear',
        'close',
        'complete',
        'create',
        'delete',
        'destroy',
        'disable',
        'drop',
        'edit',
        'enable',
        'exec',
        'execute',
        'flag',
        'forward',
        'grant',
        'insert',
        'label',
        'mark',
        'merge',
        'modify',
        'move',
        'overwrite',
        'patch',
        'pin',
        'post',
        'publish',
        'purge',
        'put',
        'reject',
        'remove',
        'rename',
        'replace',
        'reset',
        'restore',
        'revoke',
        'send',
        'set',
        'snooze',
        'star',
        'submit',
        'tag',
        'toggle',
        'trash',
        'unassign',
        'unpublish',
        'update',
        'upsert',
        'write',
    }
)


def _is_read_only_name(name):
    tokens = _TOKEN_SPLIT_RE.split(_CAMEL_RE.sub(r'\1_\2', _ACRONYM_RE.sub('_', name)).lower())
    return bool(tokens) and tokens[0] in _READ_VERBS and not any(token in _WRITE_VERBS for token in tokens[1:])


def required(value, field):
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f'{field} is required')
    return value.strip()


def csv(value):
    return tuple(dict.fromkeys(item.strip() for item in value.split(',') if item.strip()))


def encode(value):
    return json.dumps(value, ensure_ascii=False, allow_nan=False, separators=(',', ':')).encode()


class AgentKit:
    """One token cache and one fixed policy per running control."""

    def __init__(self, cfg, fields, http):
        self.http = http
        self.identifier = required(cfg.get('identifier'), 'identifier')
        self.override = cfg.get('allowIdentifierOverride') is True
        self.connections = csv(required(cfg.get('connections'), 'connections'))
        if not self.connections:
            raise ValueError('connections must contain a connection name')
        self.allow = csv(cfg.get('toolAllow', '*').lower())
        self.deny = csv(cfg.get('toolDeny', '*delete*,*remove*').lower())
        self.links_enabled = cfg.get('enableAuthorizationLinks') is True
        self.read_only = cfg.get('readOnly') is not False
        self.client_id = required(fields.get('clientId'), 'clientId')
        self.secret = required(fields.get('clientSecret'), 'clientSecret')
        self.lock = Lock()
        self.refresh_at = 0
        self.token = ''

    def permitted(self, name):
        lower = name.lower()
        return (
            any(fnmatchcase(lower, p) for p in self.allow)
            and not any(fnmatchcase(lower, p) for p in self.deny)
            and (not self.read_only or ('send' not in lower and _is_read_only_name(name)))
        )

    def access_token(self):
        with self.lock:
            now = time.monotonic()
            if not self.token or now >= self.refresh_at:
                body = self.request(
                    'POST',
                    '/oauth/token',
                    data={
                        'grant_type': 'client_credentials',
                        'client_id': self.client_id,
                        'client_secret': self.secret,
                    },
                )
                lifetime = int(body['expires_in'])
                self.token = required(body['access_token'], 'access_token')
                self.refresh_at = now + lifetime - 60
            return self.token

    def request(self, method, path, **kwargs):
        for attempt in range(3):
            sent_token = None if path == '/oauth/token' else self.access_token()
            headers = {} if sent_token is None else {'Authorization': f'Bearer {sent_token}'}
            response = self.http.request(method, path, headers=headers, **kwargs)
            try:
                body = response.json()
            except ValueError:
                body = None
            if not isinstance(body, dict):
                raise ValueError(f'Invalid Scalekit response (HTTP {response.status_code})')
            if response.is_success:
                return body
            if (
                path == '/api/v1/execute_tool'
                and response.status_code == 429
                and body.get('error_code') == 'TOOL_ERROR'
                and body.get('tool_error_code') == 'RATE_LIMITED'
                and attempt < 2
            ):
                time.sleep(2**attempt)
                continue
            message = str(
                body.get('message') or body.get('error_description') or f'Scalekit HTTP {response.status_code}'
            )
            for secret in (self.secret, sent_token, self.token):
                if secret:
                    message = message.replace(secret, '[redacted]')
            raise ValueError(message)

    def pages(self, path, key, **params):
        seen = set()
        while True:
            body = self.request('GET', '/api/v1/' + path, params=params)
            yield from body.get(key, [])
            token = body.get('next_page_token')
            if not token:
                return
            if token in seen:
                raise ValueError('Repeated Scalekit page token')
            seen.add(token)
            params['page_token'] = token

    def accounts(self, user, names):
        for start in range(0, len(names), 20):
            batch = names[start : start + 20]
            for row in self.pages(
                'connected_accounts', 'connected_accounts', identifier=user, connection_names=batch, page_size=99
            ):
                name = row.get('connection_name') or row.get('connector')
                if name in batch and row.get('identifier', user) == user:
                    yield {
                        'connection_name': name,
                        'connector': row.get('connector'),
                        'status': row['status'],
                        'connected_account_id': row.get('connected_account_id') or row.get('id'),
                    }

    def link(self, user, name):
        body = self.request(
            'POST', '/api/v1/connected_accounts/magic_link', json={'identifier': user, 'connector': name}
        )
        return {'link': body['link'], 'expires_at': body['expiry']}

    def reconnect(self, user, account):
        name = account['connection_name']
        account['error'] = f'{name}: reconnect needed ({account["status"]})'
        if not self.links_enabled or user != self.identifier:
            return account
        try:
            account.update(self.link(user, name))
        except (httpx.HTTPError, KeyError, ValueError):
            # Keep the actionable account status when link generation fails.
            pass
        return account

    def tools(self, user, name, search):
        params = {'identifier': user, 'filter.connection_names': name, 'page_size': 100}
        for item in self.pages('tools/scoped', 'tools', **params):
            definition = item['tool']['definition']
            tool = definition['name']
            description = definition.get('description', '')
            if self.permitted(tool) and search.lower() in f'{tool} {description}'.lower():
                yield {'name': tool, 'description': description, 'input_schema': definition.get('input_schema', {})}

    def run(self, operation, args):
        try:
            return self.dispatch(operation, args)
        except httpx.HTTPError:
            return {'success': False, 'error': 'Scalekit transport failure'}
        except ValueError as exc:
            return {'success': False, 'error': str(exc)}
        except (TypeError, KeyError, AttributeError, RecursionError, OverflowError):
            return {'success': False, 'error': 'Invalid Scalekit input or response'}

    def dispatch(self, operation, args):
        user = self.identifier
        if self.override and 'identifier' in args:
            user = required(args['identifier'], 'identifier')
        if operation == 'connections_list':
            accounts = list(self.accounts(user, self.connections))
            for account in accounts:
                if account['status'] != 'ACTIVE':
                    self.reconnect(user, account)
            return {'success': True, 'accounts': accounts}
        name = required(args.get('connection_name'), 'connection_name')
        if name not in self.connections:
            raise ValueError('Connection is not allowed')
        if operation == 'authorization_link':
            if not self.links_enabled or user != self.identifier:
                raise ValueError('Authorization links require explicit enablement and the configured identifier')
            return {'success': True, **self.link(user, name)}
        if operation == 'execute':
            tool = required(args.get('tool_name'), 'tool_name')
            if not self.permitted(tool):
                raise ValueError('Tool blocked by toolAllow, toolDeny or readOnly')
            params = args.get('tool_input')
            if not isinstance(params, dict) or len(encode(params)) > 65536:
                raise ValueError('tool_input must be an object of at most 64 KiB')
        account = next(self.accounts(user, [name]), None)
        if not account or account['status'] != 'ACTIVE':
            return {
                'success': False,
                **self.reconnect(user, account or {'connection_name': name, 'status': 'DISCONNECTED'}),
            }
        if operation == 'tools_list':
            return {'success': True, 'tools': list(self.tools(user, name, args.get('search', '')))}
        if operation != 'execute':
            raise ValueError('Unknown operation')
        # Warm the token outside the execute_tool outcome_unknown boundary so auth errors stay ordinary failures.
        self.access_token()
        try:
            body = self.request(
                'POST',
                '/api/v1/execute_tool',
                json={'identifier': user, 'connector': name, 'tool_name': tool, 'params': params},
            )
        except httpx.HTTPError:
            return {
                'success': False,
                'error': (
                    'Scalekit transport failure during execute_tool; outcome is unknown — '
                    'reconcile the connected app before retrying'
                ),
                'outcome_unknown': True,
            }
        except ValueError as exc:
            message = str(exc)
            if message.startswith(('Invalid Scalekit response (HTTP 2', 'Invalid Scalekit response (HTTP 5')):
                return {
                    'success': False,
                    'error': f'{message}; outcome is unknown — reconcile the connected app before retrying',
                    'outcome_unknown': True,
                }
            raise
        try:
            data = body['data']
            execution_id = body['execution_id']
            raw = encode(data)
        except (ValueError, TypeError, KeyError, AttributeError, RecursionError, OverflowError):
            return {
                'success': False,
                'error': (
                    'Invalid Scalekit execute_tool response; outcome is unknown — '
                    'reconcile the connected app before retrying'
                ),
                'outcome_unknown': True,
            }
        truncated = len(raw) > 262144
        if truncated:
            data = raw[:262144].decode('utf-8', 'ignore')
        return {'success': True, 'data': data, 'execution_id': execution_id, 'truncated': truncated}
