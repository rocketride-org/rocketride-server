# Copyright 2026 Aparavi Software AG. MIT License.
"""Audience enforcement for OAuth tokens presented to ``/mcp``.

A bearer token is a ticket: whoever holds it can use it. Zitadel stamps every
token it issues with what that token is good for — the ``aud`` claim, which
carries the id of the Zitadel *project* the client belongs to. Without checking
that stamp, a token minted for the VS Code extension would open ``/mcp`` exactly
as readily as one minted for Claude.

This module is that check, and it lives at the ``/mcp`` boundary rather than in
the engine's global authenticator chain on purpose: "was this token issued for
MCP" is a rule about MCP, and must not be imposed on ``/task`` or ``/api/chat``.

Two things it deliberately does not break:

* **Persistent user API keys.** ``rr_`` keys and bare API keys are opaque
  strings, not JWTs. They keep taking the existing authenticator path with no
  audience check, so Cursor and the CLI are unaffected. PKCE exchange codes
  (``cd_``) are NOT callers: they are minted per-exchange and consumed by the
  code exchange, so they are refused at this boundary rather than handed to
  the authenticator chain.
* **Local development.** When no expected audience is configured the check is
  skipped on a loopback bind, but *refused* on a public one — the same
  posture ``MCP_DEV_NO_AUTH`` already takes elsewhere in this module. A
  production deploy that forgets the setting fails loudly instead of silently
  accepting every token.
"""

from __future__ import annotations

import base64
import binascii
import ipaddress
import json
import logging
from typing import Any, Dict, List, Optional
from urllib.parse import parse_qsl, urlsplit

from ai.web import oauth_resource

logger = logging.getLogger(__name__)

ENV_EXPECTED_AUDIENCE = 'MCP_EXPECTED_AUDIENCE'
ENV_JWKS_URL = 'MCP_JWKS_URL'
ENV_DEV_NO_AUTH = 'MCP_DEV_NO_AUTH'

# Static credentials the account layer resolves without OAuth: persistent user
# API keys (``rr_``) and PKCE code exchanges (``cd_``). These are opaque by
# design and carry no audience.
#
# Together the two tuples are exhaustive on purpose. Anything that is neither
# a known API-key prefix nor a verifiable JWT is treated as an unverifiable
# OAuth token and refused while an audience is configured — see
# :func:`authorize`. Zitadel can be configured to issue *opaque* access tokens
# instead of JWTs, and those would otherwise sail past the audience check as
# if they were API keys.
#
# Only ``rr_`` (a persistent per-user key) identifies a caller. ``cd_`` is
# consumed by the code exchange and is never a legitimate MCP caller, so it is
# rejected outright rather than handed to the authenticator chain (which
# scopes permissions, not routes).
ACCEPTED_API_KEY_PREFIXES = ('rr_',)
REJECTED_API_KEY_PREFIXES = ('cd_',)
# Backwards-compatible union used by the opaque-vs-JWT discrimination.
API_KEY_PREFIXES = ACCEPTED_API_KEY_PREFIXES + REJECTED_API_KEY_PREFIXES

# Same allowlist the dev-auth bypass uses. Literal matches only: a hostname
# that merely *resolves* to loopback does not qualify.
LOOPBACK_HOSTS = ('localhost', '127.0.0.1', '::1')

# Headers added by reverse proxies and tunnels. Presence of any of them —
# regardless of value — indicates the request did not arrive directly from a
# local client on loopback.
_PROXY_HEADERS = frozenset(
    {
        b'forwarded',
        b'x-real-ip',
        b'cf-connecting-ip',
        b'true-client-ip',
        b'via',
    }
)

# Zitadel publishes its signing keys here, relative to the issuer.
DEFAULT_JWKS_PATH = '/oauth/v2/keys'

_ALGORITHMS = ['RS256']

# Tolerance for clock skew between us and the authorization server.
_LEEWAY_SECONDS = 60

_jwk_client: Any = None


def expected_audience() -> Optional[str]:
    """Return the Zitadel project id a token must be stamped with.

    Returns:
        Optional[str]: The configured audience, or None when unset.
    """
    import os

    return os.environ.get(ENV_EXPECTED_AUDIENCE) or None


def jwks_url() -> str:
    """Return the URL of the authorization server's public signing keys.

    Returns:
        str: The JWKS endpoint, derived from the issuer unless overridden.
    """
    import os

    override = os.environ.get(ENV_JWKS_URL)
    if override:
        return override
    return f'{oauth_resource.authorization_servers()[0]}{DEFAULT_JWKS_PATH}'


def is_loopback_bind(bind_host: str) -> bool:
    """Report whether a configured bind host is loopback-only.

    Args:
        bind_host: The configured host, not the resolved address. An empty or
            unset value means bind-all in most ASGI stacks and is never
            treated as loopback.

    Returns:
        bool: True only for the exact literals in :data:`LOOPBACK_HOSTS`.
    """
    return bind_host in LOOPBACK_HOSTS


def _header_hostname(value: str) -> Optional[str]:
    """Return the lower-cased hostname from a host or authority value, or None."""
    if not value or any(ord(ch) <= 0x20 or ch in '/?#@\\' for ch in value):
        return None
    try:
        parts = urlsplit(f'http://{value}')
        _ = parts.port
    except ValueError:
        return None
    return (parts.hostname or '').lower() or None


def _is_loopback_ip(host: str) -> bool:
    """Report whether ``host`` is a loopback IP literal (including IPv4-mapped IPv6)."""
    try:
        addr = ipaddress.ip_address(host.strip('[]'))
    except ValueError:
        return False
    if isinstance(addr, ipaddress.IPv6Address) and addr.ipv4_mapped is not None:
        return addr.ipv4_mapped.is_loopback
    return addr.is_loopback


def is_local_request(scope: Dict[str, Any]) -> bool:
    """Report whether an HTTP ASGI scope arrived directly over loopback.

    Fails closed: requires a loopback peer IP, a single literal loopback
    ``Host`` header, no proxy forwarding headers, and (when present) literal
    loopback ``Origin`` header(s).
    """
    client = scope.get('client')
    if not client or not isinstance(client, (tuple, list)) or not _is_loopback_ip(str(client[0])):
        return False

    hosts: List[str] = []
    for raw_name, raw_value in scope.get('headers') or []:
        name = raw_name.lower()
        if name.startswith(b'x-forwarded-') or name in _PROXY_HEADERS:
            return False
        if name == b'host':
            hosts.append(raw_value.decode('latin-1'))
        elif name == b'origin':
            scheme, sep, rest = raw_value.decode('latin-1').strip(' \t').partition('://')
            if not sep or scheme.lower() not in ('http', 'https') or _header_hostname(rest) not in LOOPBACK_HOSTS:
                return False

    if len(hosts) != 1:
        return False
    return _header_hostname(hosts[0].strip(' \t')) in LOOPBACK_HOSTS


def dev_bypass_requested(config: Dict[str, Any]) -> bool:
    """Report whether the operator asked for the unauthenticated dev bypass.

    Args:
        config: The MCP module configuration dict.

    Returns:
        bool: True when ``mcp_dev_no_auth`` or ``MCP_DEV_NO_AUTH=1`` is set.
            Asking for it is not the same as getting it — see
            :func:`dev_bypass_active`.
    """
    import os

    return bool(config.get('mcp_dev_no_auth')) or os.environ.get(ENV_DEV_NO_AUTH) == '1'


def dev_bypass_active(config: Dict[str, Any], bind_host: str) -> bool:
    """Report whether the unauthenticated dev bypass genuinely applies.

    THE single source of truth for that question. ``initModule`` uses it to
    decide whether to put ``/mcp`` on the auth middleware's public list, and
    :func:`authorize` uses the same answer to decide whether a request with no
    credential at all may proceed. Two copies of this rule that disagree is
    exactly the fail-open this function exists to prevent.

    Args:
        config: The MCP module configuration dict.
        bind_host: The configured bind host (not the resolved address).

    Returns:
        bool: True only when the bypass was requested AND the server binds
            loopback. An unauthenticated ``/mcp`` on a public bind hands the
            whole tool surface to anyone who can reach it.
    """
    return dev_bypass_requested(config) and is_loopback_bind(bind_host)


def looks_like_jwt(credential: str) -> bool:
    """Report whether a credential is a JWT rather than an opaque API key.

    Shape is a more reliable discriminator than a prefix allowlist: it covers
    ``rr_`` and bare API keys without having to enumerate them, and it will
    not misclassify a future key format.

    Args:
        credential: The bearer credential, without the ``Bearer`` prefix.

    Returns:
        bool: True when the credential has three segments and a decodable JOSE
            header naming an algorithm.
    """
    parts = credential.split('.')
    if len(parts) != 3:
        return False
    try:
        padded = parts[0] + '=' * (-len(parts[0]) % 4)
        header = json.loads(base64.urlsafe_b64decode(padded))
    except (ValueError, RecursionError, binascii.Error, UnicodeDecodeError):
        # RecursionError, not a ValueError, is what json.loads raises for a header nested past its depth limit
        return False
    return isinstance(header, dict) and 'alg' in header


def bearer_credential(scope: Dict[str, Any]) -> Optional[str]:
    """Extract the bearer credential from an ASGI scope.

    Args:
        scope: The ASGI connection scope.

    Returns:
        Optional[str]: The credential with any ``Bearer`` prefix stripped, or
            None when no Authorization header is present.
    """
    for name, value in scope.get('headers') or []:
        if name.lower() == b'authorization':
            raw = value.decode('latin-1').strip()
            return raw[7:].strip() if raw[:7].lower() == 'bearer ' else raw
    return None


def _signing_key_for(token: str) -> Any:
    """Fetch the public key that signed a token, via a cached JWKS client.

    Args:
        token: The encoded JWT.

    Returns:
        Any: The public key object for the token's ``kid``.
    """
    global _jwk_client
    if _jwk_client is None:
        from jwt import PyJWKClient

        _jwk_client = PyJWKClient(jwks_url(), cache_keys=True, lifespan=3600)
    return _jwk_client.get_signing_key_from_jwt(token).key


def _audience_values(claims: Dict[str, Any]) -> List[str]:
    """Normalise the ``aud`` claim to a list of strings.

    Args:
        claims: Decoded token claims.

    Returns:
        List[str]: Audience values; Zitadel sends an array, the spec permits
            a bare string.
    """
    raw = claims.get('aud') or []
    return [raw] if isinstance(raw, str) else [str(value) for value in raw]


def authorize(scope: Dict[str, Any], *, bind_host: str, dev_bypass: bool = False) -> Optional[str]:
    """Decide whether a request may reach the MCP session manager.

    On success the verified claims are stored at ``scope['state']['mcp_claims']``
    so downstream handlers can identify the caller without re-verifying.

    Args:
        scope: The ASGI connection scope.
        bind_host: The server's configured bind host, used to decide whether an
            unconfigured audience is tolerable.
        dev_bypass: The answer :func:`dev_bypass_active` gave at module init.
            Only a genuine bypass makes a credential-less request legitimate;
            the default (False) fails closed for any caller that forgets to
            pass it.

    Returns:
        Optional[str]: An error message when the request must be rejected, or
            None to let it proceed.
    """
    # The MCP authorization spec requires the Authorization header and forbids
    # access tokens in the URI query string. The auth middleware honors no
    # ``?auth=`` either, but a credential there must still be refused as a
    # request error rather than silently ignored. Parsed exactly as Starlette's
    # ``request.query_params`` does, so the two layers agree on what ``auth`` is.
    query = scope.get('query_string') or b''
    if any(name == 'auth' for name, _ in parse_qsl(query.decode('latin-1'), keep_blank_values=True)):
        logger.warning('rejected /mcp request: credential passed in the query string')
        return 'credentials must be sent in the Authorization header, not the query string'

    credential = bearer_credential(scope)

    # No credential at all. This used to defer to the auth middleware, but that
    # deferral is only safe while the middleware is guaranteed to have run: a
    # public route pattern matching an MCP descendant (say ``/mcp/{path}``)
    # makes AuthMiddleware skip the request entirely, while the Mount still
    # forwards it here — and the tools would then run on the shared,
    # server-identity engine client. ``initModule`` refuses such a pattern at
    # startup; this is the second half of that fix, so a bypass we did not
    # sanction can never turn into an anonymous tool call.
    if not credential:
        state = scope.get('state')
        # If the middleware DID authenticate this request
        # (``request.state.account`` is backed by ``scope['state']``), its
        # credential came from somewhere other than the header — never fall
        # back to the shared engine client for it.
        if isinstance(state, dict) and state.get('account') is not None:
            logger.warning('rejected /mcp request: authenticated upstream but no Authorization header credential')
            return 'credentials must be sent in the Authorization header'
        if not dev_bypass:
            logger.warning('rejected /mcp request: no credential and the loopback dev bypass is not active')
            return 'authentication required: send an rr_ API key or an OAuth token in the Authorization header'
        return None

    scope.setdefault('state', {})['mcp_credential'] = credential

    # Exchange codes are never MCP callers. The upstream authenticator would
    # accept them (it scopes permissions, not routes), and several tools never
    # consult engine permissions — so the reject has to happen at this
    # boundary, before the authenticator ever sees them.
    if credential.startswith(REJECTED_API_KEY_PREFIXES):
        logger.warning('rejected /mcp credential: exchange-only code (%s...)', credential[:3])
        return 'exchange codes (cd_) cannot call /mcp; use an rr_ API key or an OAuth token'

    # Persistent user API keys keep the existing path untouched — they are
    # opaque by design and there is no audience to check.
    if credential.startswith(ACCEPTED_API_KEY_PREFIXES):
        return None

    audience = expected_audience()
    if not audience:
        if is_loopback_bind(bind_host):
            return None
        logger.error(
            '%s is not set and the server binds %s (non-loopback); refusing OAuth tokens on /mcp',
            ENV_EXPECTED_AUDIENCE,
            bind_host or '<unset/bind-all>',
        )
        return (
            f'{ENV_EXPECTED_AUDIENCE} is not configured, so OAuth tokens are refused on an engine reachable from '
            'other machines; an API key used with /mcp there must start with rr_ (on a self-hosted engine, set '
            'RR_APIKEY to a value that starts with rr_)'
        )

    # Not a known API key and not a JWT: an opaque OAuth token, or something
    # unrecognised. Either way its audience cannot be established, so it must
    # not be trusted while we are enforcing one. Zitadel issues opaque access
    # tokens under some project configurations — the MCP project must be set
    # to issue JWTs, and this is the guard that makes that misconfiguration
    # loud instead of silent.
    if not looks_like_jwt(credential):
        logger.warning('rejected /mcp credential: not a JWT and not a known API key prefix')
        return 'credential is not a verifiable token'

    issuer = oauth_resource.authorization_servers()[0]
    try:
        import jwt

        claims = jwt.decode(
            credential,
            _signing_key_for(credential),
            algorithms=_ALGORITHMS,
            issuer=issuer,
            leeway=_LEEWAY_SECONDS,
            # Audience is verified below against the full list rather than by
            # PyJWT, so the failure can be reported distinctly from a bad
            # signature — the two mean very different things operationally.
            # PyJWT checks exp only when the token has one, so a token without
            # an expiry would never expire: require it, and iat and iss too.
            options={'verify_aud': False, 'require': ['exp', 'iat', 'iss']},
        )
    except Exception as exc:  # noqa: BLE001 - any verification failure is a 401
        logger.warning('rejected /mcp token: %s', exc)
        return f'token verification failed: {exc}'

    if audience not in _audience_values(claims):
        logger.warning('rejected /mcp token: audience %r not present', audience)
        return 'token was not issued for this resource'

    scope.setdefault('state', {})['mcp_claims'] = claims
    return None
