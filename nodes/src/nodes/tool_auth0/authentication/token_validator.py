"""Validate Auth0 API access tokens at a trusted HTTP boundary.

This module does not authenticate RocketRide tool callers or transport identity
into a pipeline. Applications must invoke it on the actual bearer credential.
"""

import re
import time
from dataclasses import dataclass
from threading import Lock
from urllib.parse import urlsplit

import jwt
import requests


class IdentityError(ValueError):
    """A sanitized authentication failure."""


@dataclass(frozen=True)
class VerifiedIdentity:
    """Identity asserted by a validated access token, not an authorization grant."""

    issuer: str
    subject: str


class AccessTokenValidator:
    """Validate RS256 tokens for one configured Auth0 issuer and API audience."""

    def __init__(self, issuer: str, audience: str, *, timeout: float = 5, signing_key_ttl: int = 0, http=requests):
        parsed = urlsplit(issuer) if isinstance(issuer, str) else None
        host = parsed.hostname if parsed else None
        if (
            not parsed
            or parsed.scheme != 'https'
            or not host
            or parsed.netloc != host
            or not re.fullmatch(r'[a-z0-9](?:[a-z0-9.-]*[a-z0-9])?\.auth0\.com', host)
            or '..' in host
            or parsed.path != '/'
            or parsed.query
            or parsed.fragment
        ):
            raise ValueError('Issuer must be an HTTPS Auth0 tenant URL ending in /.')
        if not isinstance(audience, str) or not audience.strip():
            raise ValueError('A distinct API audience is required.')
        if isinstance(timeout, bool) or not isinstance(timeout, (int, float)) or not 0 < timeout <= 30:
            raise ValueError('Timeout must be greater than zero and at most 30 seconds.')
        self.issuer = issuer
        self._http = http
        self.audience = audience
        self.timeout = timeout
        if type(signing_key_ttl) is not int or not 0 <= signing_key_ttl <= 60:
            raise ValueError('Signing key lifetime must be an integer from 0 to 60 seconds.')
        self._ttl = signing_key_ttl
        self._key_lock = Lock()
        self._keys = None
        self._expires = 0

    def _fetch_keys(self):
        response = self._http.get(self.issuer + '.well-known/jwks.json', timeout=self.timeout, allow_redirects=False)
        if response.status_code != 200:
            raise IdentityError('Identity verification unavailable.')
        body = response.json()
        keys = body.get('keys') if isinstance(body, dict) else None
        if not isinstance(keys, list) or len(keys) > 100:
            raise IdentityError('Identity verification unavailable.')
        return keys

    @staticmethod
    def _signing_key(keys, kid):
        matches = [key for key in keys if isinstance(key, dict) and key.get('kid') == kid]
        if not matches:
            return None
        if len(matches) != 1 or matches[0].get('kty') != 'RSA' or matches[0].get('use', 'sig') != 'sig':
            raise IdentityError('Invalid access token.')
        return jwt.PyJWK.from_dict(matches[0], algorithm='RS256').key

    def _resolve_key(self, kid):
        if not self._ttl:
            return self._signing_key(self._fetch_keys(), kid)
        # Only issuer keys are shared. Never reuse claims or an authorization decision.
        with self._key_lock:
            now = time.monotonic()
            if self._keys is not None and now < self._expires:
                key = self._signing_key(self._keys, kid)
                if key is not None:
                    return key
            self._keys = None
            keys = self._fetch_keys()
            key = self._signing_key(keys, kid)
            if key is not None:
                self._keys = keys
                self._expires = now + self._ttl
            return key

    def verify(self, token: str) -> VerifiedIdentity:
        """Verify the presented API bearer token, raising on every uncertain result.

        Fetch keys on every verification by default. An opt-in short key
        lifetime still refreshes on an unknown kid and never falls back to
        expired keys. The audience must identify a dedicated API,
        not the OAuth client ID used as the audience of an ID token.
        """
        if not isinstance(token, str) or not token or len(token) > 32768:
            raise IdentityError('Invalid access token.')
        try:
            header = jwt.get_unverified_header(token)
            kid = header.get('kid')
            if header.get('alg') != 'RS256' or not isinstance(kid, str) or not kid or len(kid) > 256:
                raise IdentityError('Invalid access token.')
            key = self._resolve_key(kid)
            if key is None:
                raise IdentityError('Invalid access token.')
            claims = jwt.decode(
                token,
                key,
                algorithms=['RS256'],
                audience=self.audience,
                issuer=self.issuer,
                options={'require': ['exp', 'iss', 'aud', 'sub']},
            )
            subject = claims['sub']
            if not isinstance(subject, str) or not subject.strip() or len(subject) > 512:
                raise IdentityError('Invalid access token.')
            return VerifiedIdentity(issuer=self.issuer, subject=subject)
        except IdentityError:
            raise
        except (requests.RequestException, ValueError, TypeError, KeyError, jwt.PyJWTError):
            raise IdentityError('Access token verification failed.') from None
