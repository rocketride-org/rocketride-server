"""Auth0 Token Vault access-token exchange for trusted backends.

The application owns its authenticated request boundary and connector. This
module must not be registered as a tool or used with untrusted callbacks.
"""

from urllib.parse import urlsplit

import requests


class VaultError(RuntimeError):
    """A sanitized Token Vault failure."""


def _safe_result(value, secrets, depth=0):
    """Reject non-JSON outputs or direct credential disclosure by a connector."""
    if depth > 20:
        raise VaultError('Delegated connector returned an invalid result.')
    if value is None or isinstance(value, (bool, int, float)):
        return value
    if isinstance(value, str):
        if any(secret and secret in value for secret in secrets):
            raise VaultError('Delegated connector returned sensitive data.')
        return value
    if isinstance(value, list):
        return [_safe_result(item, secrets, depth + 1) for item in value]
    if isinstance(value, dict) and all(isinstance(key, str) for key in value):
        return {
            _safe_result(key, secrets, depth + 1): _safe_result(item, secrets, depth + 1) for key, item in value.items()
        }
    raise VaultError('Delegated connector returned an invalid result.')


class TokenVault:
    """Exchange the actual authenticated user's token for provider access."""

    def __init__(self, issuer, client_id, client_secret, validator, *, timeout=5, http=requests):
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
        if not all(isinstance(x, str) and x.strip() and '${' not in x for x in (client_id, client_secret)):
            raise ValueError('Resolved client credentials are required.')
        if not callable(getattr(validator, 'verify', None)) or getattr(validator, 'issuer', None) != issuer:
            raise ValueError('A validator for the configured issuer is required.')
        if isinstance(timeout, bool) or not isinstance(timeout, (int, float)) or not 0 < timeout <= 30:
            raise ValueError('Invalid timeout.')
        self._issuer, self._client_id, self._secret = issuer, client_id, client_secret
        self._validator, self._timeout = validator, timeout
        self._http = http

    def execute(self, user_access_token, connection, operation, *, authorize=None, login_hint=None, required_scopes=()):
        """Verify the caller, exchange its token, and invoke trusted connector code.

        No user identifier is accepted. The operation must be trusted server-side
        code and must not return or log the provider token. The caller must still
        enforce connection ownership, permitted operations, and output filtering.
        A login hint must come from a trusted account binding. Verify the
        provider identity before reading data with the exchanged credential.
        """
        if not isinstance(connection, str) or not connection.strip() or len(connection) > 256:
            raise ValueError('A valid connection name is required.')
        if not callable(operation):
            raise ValueError('A trusted connector operation is required.')
        if login_hint is not None and (
            not isinstance(login_hint, str)
            or not 1 <= len(login_hint) <= 256
            or any(not char.isprintable() or char.isspace() for char in login_hint)
            or not callable(authorize)
        ):
            raise ValueError('A trusted account selector and authorization are required.')
        try:
            principal = self._validator.verify(user_access_token)
            if authorize is not None and (not callable(authorize) or authorize(principal) is not True):
                raise VaultError('Connection is not authorized.')
            payload = {
                'grant_type': 'urn:auth0:params:oauth:grant-type:token-exchange:federated-connection-access-token',
                'subject_token_type': 'urn:ietf:params:oauth:token-type:access_token',
                'requested_token_type': 'http://auth0.com/oauth/token-type/federated-connection-access-token',
                'subject_token': user_access_token,
                'connection': connection,
                'client_id': self._client_id,
                'client_secret': self._secret,
            }
            if login_hint is not None:
                payload['login_hint'] = login_hint
            response = self._http.post(
                self._issuer + 'oauth/token',
                json=payload,
                timeout=self._timeout,
                allow_redirects=False,
            )
            if response.status_code != 200:
                raise VaultError('Token Vault exchange failed; connection may require reconnection.')
            body = response.json()
            provider_token = body.get('access_token') if isinstance(body, dict) else None
            if not isinstance(provider_token, str) or not provider_token.strip():
                raise VaultError('Token Vault returned an invalid response.')
            if required_scopes:
                granted = body.get('scope')
                if not isinstance(granted, str) or not set(required_scopes).issubset(granted.split()):
                    raise VaultError('The delegated credential is missing a required scope.')
        except VaultError:
            raise
        except Exception:
            raise VaultError('Token Vault authentication or exchange failed.') from None
        try:
            return _safe_result(operation(principal, provider_token), (provider_token, user_access_token, self._secret))
        except Exception:
            raise VaultError('Delegated connector operation failed.') from None
