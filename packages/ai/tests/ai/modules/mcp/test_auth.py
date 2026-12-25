# Copyright 2026 Aparavi Software AG. MIT License.
"""Audience enforcement for Zitadel tokens presented to /mcp.

A bearer token is a ticket, and Zitadel stamps every ticket with what it is
good for (the ``aud`` claim). Without checking that stamp, a token minted for
the VS Code extension would open /mcp just as readily as one minted for Claude.
These tests pin that check, and pin the two things it must NOT break: static
API keys, and local development.
"""

import time

import pytest

from ai.modules.mcp import auth

RS256 = 'RS256'
ISSUER = 'https://auth.rocketride.ai'
MCP_PROJECT = '999000111222333444'
OTHER_PROJECT = '368800872261525829'


# --- helpers --------------------------------------------------------------


@pytest.fixture(scope='module')
def keypair():
    """An RSA keypair standing in for Zitadel's signing key."""
    from cryptography.hazmat.primitives.asymmetric import rsa

    private = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    return private, private.public_key()


@pytest.fixture(autouse=True)
def _clean_env(monkeypatch):
    monkeypatch.delenv(auth.ENV_EXPECTED_AUDIENCE, raising=False)
    monkeypatch.delenv(auth.ENV_JWKS_URL, raising=False)


@pytest.fixture(autouse=True)
def _local_jwks(monkeypatch, keypair):
    """Resolve signing keys from the test keypair instead of over the network."""
    _, public = keypair

    class _FakeKey:
        key = public

    monkeypatch.setattr(auth, '_signing_key_for', lambda token: _FakeKey.key)


def make_token(keypair, *, aud=MCP_PROJECT, iss=ISSUER, expires_in=3600, sub='user-123', omit=()):
    """Mint a signed JWT shaped like a Zitadel access token, without the claims in ``omit``."""
    import jwt

    private, _ = keypair
    now = int(time.time())
    claims = {
        'iss': iss,
        'sub': sub,
        'aud': aud,
        'iat': now,
        'exp': now + expires_in,
        'email': 'someone@example.com',
    }
    return jwt.encode({k: v for k, v in claims.items() if k not in omit}, private, algorithm=RS256)


def scope_with(credential=None, *, query=b'', state=None):
    """Build a minimal ASGI scope carrying an optional bearer credential."""
    headers = []
    if credential is not None:
        headers.append((b'authorization', f'Bearer {credential}'.encode()))
    return {
        'type': 'http',
        'method': 'POST',
        'path': '/mcp',
        'headers': headers,
        'query_string': query,
        'state': {} if state is None else state,
    }


# --- the API-key path must keep working -----------------------------------


def test_user_api_keys_are_never_audience_checked(monkeypatch):
    """Cursor and the CLI authenticate with persistent rr_ keys; that path is untouched."""
    monkeypatch.setenv(auth.ENV_EXPECTED_AUDIENCE, MCP_PROJECT)

    assert auth.authorize(scope_with('rr_abc123'), bind_host='0.0.0.0') is None


@pytest.mark.parametrize('credential', ['cd_pkce_code'])
@pytest.mark.parametrize('bind_host', ['localhost', '0.0.0.0'])
def test_exchange_codes_are_rejected(monkeypatch, credential, bind_host):
    """cd_ is an exchange code — it never identifies an MCP caller. The
    upstream authenticator scopes permissions but not routes, and several
    tools never consult engine permissions, so the reject must happen at
    this boundary — on every bind, audience or not.
    """
    error = auth.authorize(scope_with(credential), bind_host=bind_host)
    assert error is not None
    assert 'rr_' in error  # the message tells the caller what to use instead


def test_opaque_unrecognised_credential_is_refused_when_enforcing(monkeypatch):
    """Zitadel can issue OPAQUE access tokens instead of JWTs.

    Such a token has no recognisable prefix and cannot be decoded, so its
    audience cannot be established. Treating it as an API key would let it
    bypass the audience check entirely — the exact fail-open this guard exists
    to prevent. It must be refused while an audience is configured.
    """
    monkeypatch.setenv(auth.ENV_EXPECTED_AUDIENCE, MCP_PROJECT)

    error = auth.authorize(scope_with('K1aQ9zOpaqueZitadelAccessToken'), bind_host='0.0.0.0')
    assert error is not None


def test_opaque_credential_passes_when_not_enforcing(monkeypatch):
    """OSS/local runs with no configured audience keep accepting bare keys."""
    assert auth.authorize(scope_with('plain-api-key'), bind_host='localhost') is None


# --- a credential-less request is only ever a genuine dev bypass ----------


@pytest.mark.parametrize('bind_host', ['0.0.0.0', 'engine.internal', '', 'localhost', '127.0.0.1', '::1'])
def test_no_credential_is_refused_without_a_dev_bypass(monkeypatch, bind_host):
    """This used to defer to the auth middleware, which is only safe while the
    middleware is guaranteed to have run. A public route pattern matching an
    MCP descendant makes AuthMiddleware skip the request while the Mount still
    forwards it here, and the tools would then run on the shared,
    server-identity engine client. Refused on every bind, loopback included —
    a loopback bind without MCP_DEV_NO_AUTH is still an authenticated engine.
    """
    monkeypatch.setenv(auth.ENV_EXPECTED_AUDIENCE, MCP_PROJECT)

    error = auth.authorize(scope_with(None), bind_host=bind_host)

    assert error is not None, bind_host
    assert 'Authorization header' in error


@pytest.mark.parametrize('bind_host', ['localhost', '127.0.0.1', '::1'])
def test_no_credential_is_allowed_under_a_genuine_dev_bypass(bind_host):
    """The bypass initModule actually sanctioned (loopback + MCP_DEV_NO_AUTH)."""
    assert auth.authorize(scope_with(None), bind_host=bind_host, dev_bypass=True) is None


def test_dev_bypass_is_active_only_on_loopback_with_the_flag(monkeypatch):
    """One source of truth for the rule, shared by initModule and authorize."""
    monkeypatch.delenv(auth.ENV_DEV_NO_AUTH, raising=False)

    assert auth.dev_bypass_active({'mcp_dev_no_auth': True}, 'localhost') is True
    assert auth.dev_bypass_active({'mcp_dev_no_auth': True}, '0.0.0.0') is False
    assert auth.dev_bypass_active({}, 'localhost') is False

    monkeypatch.setenv(auth.ENV_DEV_NO_AUTH, '1')
    assert auth.dev_bypass_active({}, '127.0.0.1') is True
    assert auth.dev_bypass_active({}, '0.0.0.0') is False


# --- the audience gate ----------------------------------------------------


def test_token_stamped_for_mcp_is_accepted(monkeypatch, keypair):
    monkeypatch.setenv(auth.ENV_EXPECTED_AUDIENCE, MCP_PROJECT)
    scope = scope_with(make_token(keypair))

    assert auth.authorize(scope, bind_host='0.0.0.0') is None
    assert scope['state']['mcp_claims']['sub'] == 'user-123'


def test_token_stamped_for_another_project_is_rejected(monkeypatch, keypair):
    """This is the whole point: a first-party token must not open /mcp."""
    monkeypatch.setenv(auth.ENV_EXPECTED_AUDIENCE, MCP_PROJECT)
    scope = scope_with(make_token(keypair, aud=OTHER_PROJECT))

    error = auth.authorize(scope, bind_host='0.0.0.0')
    assert error is not None
    assert 'mcp_claims' not in scope['state']


def test_audience_list_containing_mcp_is_accepted(monkeypatch, keypair):
    """Zitadel returns aud as an array; membership is what matters."""
    monkeypatch.setenv(auth.ENV_EXPECTED_AUDIENCE, MCP_PROJECT)
    scope = scope_with(make_token(keypair, aud=[OTHER_PROJECT, MCP_PROJECT]))

    assert auth.authorize(scope, bind_host='0.0.0.0') is None


def test_token_from_another_issuer_is_rejected(monkeypatch, keypair):
    monkeypatch.setenv(auth.ENV_EXPECTED_AUDIENCE, MCP_PROJECT)
    scope = scope_with(make_token(keypair, iss='https://evil.example.com'))

    assert auth.authorize(scope, bind_host='0.0.0.0') is not None


def test_expired_token_is_rejected(monkeypatch, keypair):
    monkeypatch.setenv(auth.ENV_EXPECTED_AUDIENCE, MCP_PROJECT)
    scope = scope_with(make_token(keypair, expires_in=-3600))

    assert auth.authorize(scope, bind_host='0.0.0.0') is not None


@pytest.mark.parametrize('claim', ['exp', 'iat', 'iss'])
def test_token_missing_a_required_claim_is_rejected(monkeypatch, keypair, claim):
    """A signed token without exp would never expire; iat and iss are required alongside it."""
    monkeypatch.setenv(auth.ENV_EXPECTED_AUDIENCE, MCP_PROJECT)
    scope = scope_with(make_token(keypair, omit=(claim,)))

    assert auth.authorize(scope, bind_host='0.0.0.0') is not None


def test_tampered_token_is_rejected(monkeypatch, keypair):
    monkeypatch.setenv(auth.ENV_EXPECTED_AUDIENCE, MCP_PROJECT)
    token = make_token(keypair)
    head, payload, signature = token.split('.')
    tampered = f'{head}.{payload}.{signature[:-4]}AAAA'
    scope = scope_with(tampered)

    assert auth.authorize(scope, bind_host='0.0.0.0') is not None


# --- unconfigured audience: skip on localhost, refuse in production -------


def test_unconfigured_audience_is_allowed_on_loopback(keypair):
    """Local development must not require a Zitadel project id."""
    for host in ('localhost', '127.0.0.1', '::1'):
        scope = scope_with(make_token(keypair))
        assert auth.authorize(scope, bind_host=host) is None, host


def test_unconfigured_audience_is_refused_on_a_public_bind(keypair):
    """A deploy that forgot the setting must fail loudly, not silently open."""
    scope = scope_with(make_token(keypair))

    error = auth.authorize(scope, bind_host='0.0.0.0')
    assert error is not None
    assert 'MCP_EXPECTED_AUDIENCE' in error


@pytest.mark.parametrize('bind_host', ['0.0.0.0', 'engine.internal', ''])
def test_non_rr_key_on_a_public_bind_is_told_to_use_an_rr_prefix(bind_host):
    """A self-hoster's natural OSS key must not get an OAuth-audience riddle.

    The refusal and the rule are unchanged; only the message says what to fix.
    """
    error = auth.authorize(scope_with('mysecret'), bind_host=bind_host)
    assert error is not None
    assert 'must start with rr_' in error
    assert 'reachable from other machines' in error


def test_jwt_on_a_public_bind_gets_a_message_that_names_the_audience_setting(keypair):
    """The same refusal text reads correctly for an OAuth token, not only for a mistyped key."""
    token = make_token(keypair)
    error = auth.authorize(scope_with(token), bind_host='0.0.0.0')
    assert error is not None
    assert error.startswith('MCP_EXPECTED_AUDIENCE is not configured')
    assert 'OAuth tokens are refused' in error


def test_unconfigured_audience_on_public_bind_still_allows_api_keys():
    """The unconfigured refusal is about JWTs; static keys are unaffected."""
    assert auth.authorize(scope_with('rr_abc123'), bind_host='0.0.0.0') is None


# --- credential shape -----------------------------------------------------


@pytest.mark.parametrize(
    'credential,is_jwt',
    [
        ('rr_abc123', False),
        ('tk_abc.def', False),
        ('a.b', False),
        ('', False),
        ('not.a.jwt', False),
    ],
)
def test_looks_like_jwt_discriminates_credential_shapes(credential, is_jwt):
    assert auth.looks_like_jwt(credential) is is_jwt


def test_looks_like_jwt_accepts_a_real_token(keypair):
    assert auth.looks_like_jwt(make_token(keypair)) is True


def test_looks_like_jwt_refuses_a_header_nested_too_deeply():
    """A header json.loads cannot read for its depth (RecursionError, not ValueError) is no JWT: it never raises."""
    import base64

    depth = 10_000
    header = base64.urlsafe_b64encode(('[' * depth + ']' * depth).encode()).decode().rstrip('=')
    try:
        answer = auth.looks_like_jwt(f'{header}.e30.sig')
    except RecursionError:
        answer = 'raised'
    assert answer is False


# --- credential stashing -------------------------------------------------


def test_api_key_credential_is_stashed(monkeypatch):
    """Bearer credential is stashed for API-key paths."""
    monkeypatch.setenv(auth.ENV_EXPECTED_AUDIENCE, MCP_PROJECT)
    scope = scope_with('rr_abc123')

    assert auth.authorize(scope, bind_host='0.0.0.0') is None
    assert scope['state']['mcp_credential'] == 'rr_abc123'


def test_jwt_credential_is_stashed(monkeypatch, keypair):
    """Bearer credential is stashed for verified JWT paths."""
    monkeypatch.setenv(auth.ENV_EXPECTED_AUDIENCE, MCP_PROJECT)
    credential = make_token(keypair)
    scope = scope_with(credential)

    assert auth.authorize(scope, bind_host='0.0.0.0') is None
    assert scope['state']['mcp_credential'] == credential


def test_loopback_oauth_credential_is_stashed(keypair):
    """Bearer credential is stashed for loopback OAuth paths."""
    credential = make_token(keypair)
    scope = scope_with(credential)

    assert auth.authorize(scope, bind_host='localhost') is None
    assert scope['state']['mcp_credential'] == credential


def test_no_credential_does_not_stash(monkeypatch):
    """No credential stash occurs when authorization header is absent."""
    monkeypatch.setenv(auth.ENV_EXPECTED_AUDIENCE, MCP_PROJECT)
    scope = scope_with(None)

    assert auth.authorize(scope, bind_host='localhost', dev_bypass=True) is None
    assert 'mcp_credential' not in scope['state']


# --- credentials outside the Authorization header ------------------------


@pytest.mark.parametrize(
    'query',
    [
        b'auth=tk_operator_token',
        b'auth=rr_abc123',
        b'auth=plain-api-key',
        b'auth=',
        b'auth',
        b'sessionId=1&auth=tk_operator_token',
        b'auth=rr_one&auth=rr_two',
        b'%61uth=tk_operator_token',
        b'auth=Bearer%20tk_operator_token',
    ],
)
@pytest.mark.parametrize('bind_host', ['localhost', '0.0.0.0'])
@pytest.mark.parametrize('header', [None, 'rr_abc123'])
def test_query_string_credential_is_refused(query, bind_host, header):
    """The account middleware falls back to ``?auth=`` when no header is sent
    (browser/WebSocket routes need it), so without this reject a query-string
    credential reached /mcp having skipped every check in this module and ran
    tools as the server's shared engine client. The MCP authorization spec
    forbids tokens in the URI outright, so /mcp refuses the parameter whatever
    its value, and whether or not a header is also present.
    """
    scope = scope_with(header, query=query)

    error = auth.authorize(scope, bind_host=bind_host)

    assert error is not None
    assert 'Authorization header' in error
    assert 'mcp_credential' not in scope['state']


@pytest.mark.parametrize('query', [b'', b'sessionId=1', b'author=x', b'oauth=x', b'x=auth'])
def test_unrelated_query_parameters_do_not_trip_the_refusal(monkeypatch, query):
    monkeypatch.setenv(auth.ENV_EXPECTED_AUDIENCE, MCP_PROJECT)

    assert auth.authorize(scope_with('rr_abc123', query=query), bind_host='0.0.0.0') is None


def test_authenticated_upstream_without_a_caller_credential_is_refused():
    """Defence in depth: if an upstream layer authenticated this request
    (``request.state.account`` lands in ``scope['state']['account']``) but no
    header credential reached /mcp, the request must not fall through to the
    server's shared engine client.
    """
    scope = scope_with(None, state={'account': object()})

    error = auth.authorize(scope, bind_host='0.0.0.0')

    assert error is not None
    assert 'Authorization header' in error


@pytest.mark.parametrize(
    ('scope', 'expected'),
    [
        ({'client': ('127.0.0.1', 1), 'headers': [(b'host', b'127.0.0.1:5565')]}, True),
        ({'client': ('127.0.0.1', 1), 'headers': [(b'host', b'LOCALHOST:5565')]}, True),
        ({'client': ('::1', 1), 'headers': [(b'host', b'[::1]:5565')]}, True),
        ({'client': ('::ffff:127.0.0.1', 1), 'headers': [(b'host', b'localhost')]}, True),
        (
            {
                'client': ('127.0.0.1', 1),
                'headers': [(b'host', b'localhost:5565'), (b'origin', b'http://localhost:3000')],
            },
            True,
        ),
        ({'client': ('127.0.0.1', 1), 'headers': [(b'host', b'192.168.86.130:25632')]}, False),
        ({'client': ('127.0.0.1', 1), 'headers': [(b'host', b'mcp.example.com')]}, False),
        ({'client': ('127.0.0.1', 1), 'headers': [(b'host', b'localhost.evil.com')]}, False),
        ({'client': ('127.0.0.1', 1), 'headers': [(b'host', b'127.0.0.1@evil.com')]}, False),
        ({'client': ('127.0.0.1', 1), 'headers': [(b'host', b'localhost:bad')]}, False),
        ({'client': ('127.0.0.1', 1), 'headers': [(b'host', b'localhost:80\x0b')]}, False),
        ({'client': ('127.0.0.1', 1), 'headers': []}, False),
        ({'client': ('127.0.0.1', 1), 'headers': [(b'host', b'localhost'), (b'host', b'localhost')]}, False),
        ({'client': ('192.168.86.10', 1), 'headers': [(b'host', b'127.0.0.1:5565')]}, False),
        ({'client': None, 'headers': [(b'host', b'127.0.0.1:5565')]}, False),
        (
            {'client': ('127.0.0.1', 1), 'headers': [(b'host', b'127.0.0.1:5565'), (b'x-forwarded-for', b'127.0.0.1')]},
            False,
        ),
        ({'client': ('127.0.0.1', 1), 'headers': [(b'host', b'localhost'), (b'forwarded', b'for=127.0.0.1')]}, False),
        (
            {'client': ('127.0.0.1', 1), 'headers': [(b'host', b'localhost'), (b'x-forwarded-host', b'localhost')]},
            False,
        ),
        (
            {'client': ('127.0.0.1', 1), 'headers': [(b'host', b'localhost'), (b'x-forwarded-server', b'proxy')]},
            False,
        ),
        ({'client': ('127.0.0.1', 1), 'headers': [(b'host', b'localhost'), (b'x-real-ip', b'1.2.3.4')]}, False),
        ({'client': ('127.0.0.1', 1), 'headers': [(b'host', b'localhost'), (b'cf-connecting-ip', b'1.2.3.4')]}, False),
        ({'client': ('127.0.0.1', 1), 'headers': [(b'host', b'localhost'), (b'via', b'1.1 proxy')]}, False),
        (
            {'client': ('127.0.0.1', 1), 'headers': [(b'host', b'localhost'), (b'origin', b'https://evil.example')]},
            False,
        ),
        ({'client': ('127.0.0.1', 1), 'headers': [(b'host', b'localhost'), (b'origin', b'null')]}, False),
        ({'client': ('127.0.0.1', 1), 'headers': [(b'host', b'localhost'), (b'origin', b'http://local\thost')]}, False),
        ({'client': ('127.0.0.1', 1), 'headers': [(b'host', b'localhost'), (b'origin', b'http:// localhost')]}, False),
    ],
)
def test_is_local_request(scope, expected):
    assert auth.is_local_request(scope) is expected
