"""Minimal fail-closed Auth0 FGA check client for a trusted application.

This helper is not a RocketRide node or an identity boundary. The calling
service must authenticate the user and protect its own FGA service credential.
"""

import re
import threading
import time

import requests


class FgaError(RuntimeError):
    """An FGA infrastructure or response failure, distinct from denial."""


def regional_url(api_url):
    """Derive the API origin and OAuth audience from the same checked URL."""
    if not isinstance(api_url, str) or not re.fullmatch(r'https://api\.[a-z0-9-]+\.fga\.dev/?', api_url):
        raise ValueError('A regional Auth0 FGA API URL is required.')
    return api_url.rstrip('/')


class ClientCredentials:
    """Obtain read-only FGA service tokens without exposing them to tools."""

    def __init__(self, client_id, client_secret, audience, *, timeout=5):
        if not all(isinstance(x, str) and x.strip() and '${' not in x for x in (client_id, client_secret)):
            raise ValueError('Resolved FGA client credentials are required.')
        if isinstance(timeout, bool) or not isinstance(timeout, (int, float)) or not 0 < timeout <= 30:
            raise ValueError('Timeout must be greater than zero and at most 30 seconds.')
        self._client_id = client_id
        self._secret = client_secret
        self._audience = regional_url(audience) + '/'
        self._timeout = timeout
        self._cached = None
        self._lock = threading.Lock()

    def __call__(self):
        with self._lock:
            if self._secret is None:
                raise FgaError('FGA client is closed.')
            if self._cached and time.monotonic() < self._cached[1]:
                return self._cached[0]
            try:
                response = requests.post(
                    'https://auth.fga.dev/oauth/token',
                    json={
                        'grant_type': 'client_credentials',
                        'client_id': self._client_id,
                        'client_secret': self._secret,
                        'audience': self._audience,
                    },
                    timeout=self._timeout,
                    allow_redirects=False,
                )
                if response.status_code != 200:
                    raise FgaError('FGA client authentication failed.')
                body = response.json()
                token, expires = body.get('access_token'), body.get('expires_in')
                if (
                    not isinstance(token, str)
                    or not token.strip()
                    or isinstance(expires, bool)
                    or not isinstance(expires, (int, float))
                    or not 0 < expires < 10**9
                ):
                    raise FgaError('FGA returned an invalid authentication response.')
                self._cached = (token, time.monotonic() + max(0, expires - min(60, expires * 0.1)))
                return token
            except FgaError:
                raise
            except Exception:
                raise FgaError('FGA client authentication unavailable.') from None

    def close(self):
        with self._lock:
            self._client_id = None
            self._secret = None
            self._cached = None


class FgaClient:
    """Read decisions and relationships from one configured store and model."""

    def __init__(
        self, api_url: str, store_id: str, model_id: str, token_supplier, *, timeout: float = 5, http=requests
    ):
        origin = regional_url(api_url)
        if not all(isinstance(x, str) and re.fullmatch(r'[A-Za-z0-9]{1,64}', x) for x in (store_id, model_id)):
            raise ValueError('Valid store and authorization model IDs are required.')
        if not callable(token_supplier):
            raise ValueError('A trusted service token supplier is required.')
        if isinstance(timeout, bool) or not isinstance(timeout, (int, float)) or not 0 < timeout <= 30:
            raise ValueError('Timeout must be greater than zero and at most 30 seconds.')
        self._base = f'{origin}/stores/{store_id}'
        self._url = self._base + '/check'
        self._model_id = model_id
        self._token_supplier = token_supplier
        self._http = http
        self._timeout = timeout

    def check(self, *, subject: str, relation: str, resource: str) -> bool:
        """Return an explicit decision; raise FgaError on all uncertain outcomes."""
        if not all(isinstance(x, str) and x.strip() and len(x) <= 512 for x in (subject, relation, resource)):
            raise ValueError('Subject, relation and resource are required.')
        try:
            token = self._token_supplier()
            if not isinstance(token, str) or not token.strip():
                raise FgaError('FGA service authentication failed.')
            response = self._http.post(
                self._url,
                headers={'Authorization': 'Bearer ' + token},
                json={
                    'authorization_model_id': self._model_id,
                    'tuple_key': {'user': subject, 'relation': relation, 'object': resource},
                },
                timeout=self._timeout,
                allow_redirects=False,
            )
            if response.status_code != 200:
                raise FgaError('FGA authorization service failed.')
            body = response.json()
            if not isinstance(body, dict) or 'error' in body or type(body.get('allowed')) is not bool:
                raise FgaError('FGA returned an invalid decision.')
            return body['allowed']
        except FgaError:
            raise
        except Exception:
            # Do not forward provider/transport/token-supplier exceptions: these
            # can contain credentials or raw response bodies.
            raise FgaError('FGA authorization service unavailable.') from None

    def _read(self, operation, *, body=None, params=None):
        """Call an allowlisted read-only endpoint with bounded inputs."""
        routes = {
            'batch': ('POST', '/batch-check'),
            'objects': ('POST', '/list-objects'),
            'users': ('POST', '/list-users'),
            'tuples': ('POST', '/read'),
            'model': ('GET', '/authorization-models/' + self._model_id),
            'models': ('GET', '/authorization-models'),
        }
        if operation not in routes:
            raise ValueError('Unsupported FGA operation.')
        method, path = routes[operation]
        try:
            token = self._token_supplier()
            if not isinstance(token, str) or not token.strip():
                raise FgaError('FGA service authentication failed.')
            response = self._http.request(
                method,
                self._base + path,
                headers={'Authorization': 'Bearer ' + token},
                json=body,
                params=params,
                timeout=self._timeout,
                allow_redirects=False,
            )
            if response.status_code != 200:
                raise FgaError('FGA authorization service failed.')
            result = response.json()
            if not isinstance(result, dict) or 'error' in result:
                raise FgaError('FGA returned an invalid response.')
            return result
        except FgaError:
            raise
        except Exception:
            raise FgaError('FGA authorization service unavailable.') from None

    def batch_check(self, checks):
        """Use the provider's native batch endpoint, failing on any uncertain item."""
        if not isinstance(checks, list) or not 1 <= len(checks) <= 50:
            raise ValueError('Provide between one and fifty checks.')
        items = []
        for index, check in enumerate(checks):
            if not isinstance(check, dict) or set(check) != {'subject', 'relation', 'resource'}:
                raise ValueError('Invalid check input.')
            self._validate_values(check['subject'], check['relation'], check['resource'])
            items.append(
                {
                    'correlation_id': str(index),
                    'tuple_key': {
                        'user': check['subject'],
                        'relation': check['relation'],
                        'object': check['resource'],
                    },
                }
            )
        body = self._read('batch', body={'authorization_model_id': self._model_id, 'checks': items})
        result = body.get('result')
        if not isinstance(result, dict) or set(result) != {str(i) for i in range(len(items))}:
            raise FgaError('FGA returned an invalid batch response.')
        decisions = []
        for index in range(len(items)):
            item = result[str(index)]
            if not isinstance(item, dict) or 'error' in item or type(item.get('allowed')) is not bool:
                raise FgaError('FGA batch decision failed.')
            decisions.append(item['allowed'])
        return decisions

    def list_objects(self, subject, relation, resource_type):
        """List objects for a subject using the configured model."""
        self._validate_values(subject, relation, resource_type)
        result = self._read(
            'objects',
            body={
                'user': subject,
                'relation': relation,
                'type': resource_type,
                'authorization_model_id': self._model_id,
            },
        )
        objects = result.get('objects', [])
        if not isinstance(objects, list) or any(not isinstance(x, str) for x in objects):
            raise FgaError('FGA returned an invalid response.')
        return objects

    def list_users(self, resource_type, resource_id, relation, user_type):
        """List users related to an object using the configured model."""
        self._validate_values(resource_type, resource_id, relation, user_type)
        result = self._read(
            'users',
            body={
                'object': {'type': resource_type, 'id': resource_id},
                'relation': relation,
                'user_filters': [{'type': user_type}],
                'authorization_model_id': self._model_id,
            },
        )
        users = result.get('users', [])
        if not isinstance(users, list) or any(not isinstance(x, dict) for x in users):
            raise FgaError('FGA returned an invalid response.')
        return users

    def read_tuples(self, resource, *, continuation_token=''):
        """Read one page of explicit tuples for an object."""
        self._validate_values(resource)
        self._validate_page_token(continuation_token)
        result = self._read(
            'tuples',
            body={'tuple_key': {'object': resource}, 'page_size': 50, 'continuation_token': continuation_token},
        )
        return self._page(result, 'tuples')

    def get_model(self):
        """Read the pinned authorization model."""
        model = self._read('model').get('authorization_model')
        if not isinstance(model, dict) or model.get('id') != self._model_id:
            raise FgaError('FGA returned an invalid model.')
        return model

    def list_models(self, *, continuation_token=''):
        """Read one page of authorization models."""
        self._validate_page_token(continuation_token)
        return self._page(
            self._read('models', params={'page_size': 50, 'continuation_token': continuation_token}),
            'authorization_models',
        )

    @staticmethod
    def _validate_values(*values):
        if not all(isinstance(x, str) and x.strip() and len(x) <= 512 for x in values):
            raise ValueError('Valid FGA identifiers are required.')

    @staticmethod
    def _validate_page_token(token):
        if not isinstance(token, str) or len(token) > 5120:
            raise ValueError('Invalid continuation token.')

    @staticmethod
    def _page(result, key):
        entries, continuation = result.get(key, []), result.get('continuation_token', '')
        if (
            not isinstance(entries, list)
            or any(not isinstance(entry, dict) for entry in entries)
            or not isinstance(continuation, str)
            or len(continuation) > 5120
        ):
            raise FgaError('FGA returned an invalid response.')
        return {key: entries, 'continuation_token': continuation}
