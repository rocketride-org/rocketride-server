"""Auth0 CIBA transport for trusted backends.

Protocol responses alone do not bind or authorize an application action. A
durable application must bind request IDs to immutable proposals and validate
returned tokens and current permissions before executing anything.
"""

import json
from urllib.parse import urlsplit

import requests


class AuthorizationError(RuntimeError):
    """A sanitized asynchronous authorization failure."""


class CibaClient:
    """Initiate and poll an Auth0 backchannel authorization request."""

    def __init__(self, issuer, client_id, client_secret, audience, *, timeout=5):
        parsed = urlsplit(issuer) if isinstance(issuer, str) else None
        if (
            not parsed
            or parsed.scheme != 'https'
            or not parsed.hostname
            or parsed.netloc != parsed.hostname
            or not parsed.hostname.endswith('.auth0.com')
            or parsed.path != '/'
            or parsed.query
            or parsed.fragment
        ):
            raise ValueError('A valid Auth0 issuer is required.')
        if not all(isinstance(x, str) and x.strip() and '${' not in x for x in (client_id, client_secret, audience)):
            raise ValueError('Resolved client credentials and API audience are required.')
        if isinstance(timeout, bool) or not isinstance(timeout, (int, float)) or not 0 < timeout <= 30:
            raise ValueError('Invalid timeout.')
        self._issuer, self._id, self._secret, self._audience, self._timeout = (
            issuer,
            client_id,
            client_secret,
            audience,
            timeout,
        )

    def initiate(self, subject, binding_message, *, scope='openid', authorization_details=None, requested_expiry=None):
        """Start an authorization for a trusted, independently verified subject."""
        if not all(isinstance(x, str) and x.strip() and len(x) <= 512 for x in (subject, binding_message, scope)):
            raise ValueError('Valid subject, binding message and scope are required.')
        if 'openid' not in scope.split():
            raise ValueError('CIBA requires openid scope.')
        if authorization_details is not None and not isinstance(authorization_details, list):
            raise ValueError('Authorization details must be an array.')
        if requested_expiry is not None and (type(requested_expiry) is not int or not 1 <= requested_expiry <= 300):
            raise ValueError('Requested expiry must be between 1 and 300 seconds.')
        payload = {
            'client_id': self._id,
            'client_secret': self._secret,
            'scope': scope,
            'audience': self._audience,
            'login_hint': json.dumps({'format': 'iss_sub', 'iss': self._issuer, 'sub': subject}),
            'binding_message': binding_message,
        }
        if authorization_details is not None:
            payload['authorization_details'] = json.dumps(authorization_details)
        if requested_expiry is not None:
            payload['requested_expiry'] = requested_expiry
        result = self._request('bc-authorize', payload)
        request_id, expires, interval = result.get('auth_req_id'), result.get('expires_in'), result.get('interval')
        if (
            not isinstance(request_id, str)
            or not request_id
            or isinstance(expires, bool)
            or not isinstance(expires, int)
            or expires <= 0
            or isinstance(interval, bool)
            or not isinstance(interval, int)
            or interval <= 0
        ):
            raise AuthorizationError('Auth0 returned an invalid authorization request.')
        return {'auth_req_id': request_id, 'expires_in': expires, 'interval': interval}

    def poll(self, request_id):
        """Return pending/denied/expired or an unverified token to trusted code.

        A granted response is NOT permission to execute. Validate its access
        token and durable action binding before use. Never expose it to an LLM.
        """
        if not isinstance(request_id, str) or not request_id.strip() or len(request_id) > 8192:
            raise ValueError('A valid authorization request ID is required.')
        result = self._request(
            'oauth/token',
            {
                'grant_type': 'urn:openid:params:grant-type:ciba',
                'auth_req_id': request_id,
                'client_id': self._id,
                'client_secret': self._secret,
            },
            allow_oauth_errors=True,
        )
        error = result.get('error')
        if error in ('authorization_pending', 'slow_down', 'access_denied', 'expired_token'):
            return {'status': error}
        token = result.get('access_token')
        if not isinstance(token, str) or not token:
            raise AuthorizationError('Auth0 returned an invalid authorization response.')
        return {'status': 'token_received', 'access_token': token}

    def _request(self, path, payload, *, allow_oauth_errors=False):
        try:
            response = requests.post(self._issuer + path, data=payload, timeout=self._timeout, allow_redirects=False)
            result = response.json()
            if not isinstance(result, dict):
                raise AuthorizationError('Auth0 returned an invalid response.')
            if response.status_code == 200:
                return result
            if (
                allow_oauth_errors
                and response.status_code == 400
                and result.get('error') in ('authorization_pending', 'slow_down', 'access_denied', 'expired_token')
            ):
                return {'error': result['error']}
            raise AuthorizationError('Auth0 authorization request failed.')
        except AuthorizationError:
            raise
        except Exception:
            raise AuthorizationError('Auth0 authorization service unavailable.') from None
