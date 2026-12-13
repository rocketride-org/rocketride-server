"""Offline security checks for trusted Auth0 helpers; no real provider calls."""

import importlib.util
import json
import sys
import time
from pathlib import Path
from unittest.mock import Mock

import jwt
import pytest
from cryptography.hazmat.primitives.asymmetric import rsa


ROOT = Path(__file__).resolve().parents[2] / 'src' / 'nodes' / 'tool_auth0'


def load(name, path):
    spec = importlib.util.spec_from_file_location(name, ROOT / path)
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


identity = load('test_auth0_identity', 'authentication/token_validator.py')
fga = load('test_auth0_fga', 'fga/client.py')
retrieval = load('test_auth0_retrieval', 'fga/retrieval.py')
ISSUER = 'https://example.us.auth0.com/'
AUDIENCE = 'https://helpdesk.example/api'


@pytest.fixture
def keys():
    return rsa.generate_private_key(public_exponent=65537, key_size=2048)


def signed(key, kid='first', **overrides):
    claims = {'iss': ISSUER, 'aud': AUDIENCE, 'sub': 'auth0|synthetic', 'exp': int(time.time()) + 300}
    claims.update(overrides)
    return jwt.encode(claims, key, algorithm='RS256', headers={'kid': kid})


def jwk(key, kid='first'):
    result = json.loads(jwt.algorithms.RSAAlgorithm.to_jwk(key.public_key()))
    result.update({'kid': kid, 'use': 'sig'})
    return result


def stub_jwks(monkeypatch, keys):
    response = Mock(status_code=200)
    response.json.return_value = {'keys': keys}
    get = Mock(return_value=response)
    monkeypatch.setattr(identity.requests, 'get', get)
    return get


def test_valid_access_token_and_rotation(monkeypatch, keys):
    second = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    get = stub_jwks(monkeypatch, [jwk(keys)])
    validator = identity.AccessTokenValidator(ISSUER, AUDIENCE)
    assert validator.verify(signed(keys)).subject == 'auth0|synthetic'
    get.return_value.json.return_value = {'keys': [jwk(second, 'second')]}
    assert validator.verify(signed(second, 'second')).subject == 'auth0|synthetic'
    assert get.call_args.kwargs['allow_redirects'] is False
    with pytest.raises(identity.IdentityError):
        validator.verify(signed(keys))


def test_short_key_cache_still_verifies_each_token_and_refreshes_on_rotation(monkeypatch, keys):
    clock = Mock(return_value=100)
    monkeypatch.setattr(identity, 'time', Mock(monotonic=clock))
    get = stub_jwks(monkeypatch, [jwk(keys)])
    validator = identity.AccessTokenValidator(ISSUER, AUDIENCE, signing_key_ttl=15)
    assert validator.verify(signed(keys)).subject == 'auth0|synthetic'
    assert validator.verify(signed(keys, sub='second')).subject == 'second'
    other = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    for invalid in (signed(keys, exp=1), signed(keys, aud='other'), signed(other)):
        with pytest.raises(identity.IdentityError):
            validator.verify(invalid)
    assert get.call_count == 1
    get.return_value.json.return_value = {'keys': [jwk(other, 'new')]}
    token = signed(other, 'new')
    assert validator.verify(token).subject == 'auth0|synthetic'
    assert get.call_count == 2
    clock.return_value = 115
    get.side_effect = identity.requests.Timeout()
    with pytest.raises(identity.IdentityError):
        validator.verify(token)
    assert get.call_count == 3


@pytest.mark.parametrize('ttl', [-1, 61, True, 0.5])
def test_rejects_invalid_key_lifetimes(ttl):
    with pytest.raises(ValueError):
        identity.AccessTokenValidator(ISSUER, AUDIENCE, signing_key_ttl=ttl)


@pytest.mark.parametrize(
    'claims',
    [
        {'iss': 'https://wrong.auth0.com/'},
        {'aud': 'client-id'},
        {'exp': 1},
        {'sub': ''},
    ],
)
def test_rejects_invalid_claims(monkeypatch, keys, claims):
    stub_jwks(monkeypatch, [jwk(keys)])
    with pytest.raises(identity.IdentityError):
        identity.AccessTokenValidator(ISSUER, AUDIENCE).verify(signed(keys, **claims))


def test_rejects_forged_signature_and_jwks_outage(monkeypatch, keys):
    other = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    get = stub_jwks(monkeypatch, [jwk(other)])
    validator = identity.AccessTokenValidator(ISSUER, AUDIENCE)
    with pytest.raises(identity.IdentityError):
        validator.verify(signed(keys))
    get.side_effect = identity.requests.Timeout('secret in provider exception')
    with pytest.raises(identity.IdentityError) as error:
        validator.verify(signed(keys))
    assert 'secret' not in str(error.value)


@pytest.mark.parametrize('issuer', ['http://x.auth0.com/', 'https://x.auth0.com.evil/', 'https://x.auth0.com/path'])
def test_rejects_untrusted_issuer(issuer):
    with pytest.raises(ValueError):
        identity.AccessTokenValidator(issuer, AUDIENCE)


@pytest.fixture
def fga_client(monkeypatch):
    response = Mock(status_code=200)
    response.json.return_value = {'allowed': False}
    post = Mock(return_value=response)
    monkeypatch.setattr(fga.requests, 'post', post)
    return fga.FgaClient('https://api.us1.fga.dev', 'Store123', 'Model123', lambda: 'secret'), post


def test_fga_explicit_allow_and_deny(fga_client):
    client, post = fga_client
    assert not client.check(subject='user:intern', relation='can_view', resource='document:salary')
    post.return_value.json.return_value = {'allowed': True}
    assert client.check(subject='user:manager', relation='can_view', resource='document:salary')
    assert post.call_args.kwargs['json']['authorization_model_id'] == 'Model123'
    assert post.call_args.kwargs['allow_redirects'] is False


@pytest.mark.parametrize(
    'body', [{}, {'allowed': True, 'error': 'unavailable'}, {'allowed': 1}, {'allowed': 'false'}, None]
)
def test_fga_malformed_responses_fail_closed(fga_client, body):
    client, post = fga_client
    post.return_value.json.return_value = body
    with pytest.raises(fga.FgaError):
        client.check(subject='user:a', relation='can_view', resource='document:a')


@pytest.mark.parametrize('status', [401, 403, 404, 429, 500])
def test_fga_errors_never_grant(fga_client, status):
    client, post = fga_client
    post.return_value.status_code = status
    with pytest.raises(fga.FgaError):
        client.check(subject='user:a', relation='can_view', resource='document:a')


def test_fga_timeout_redacts_error(fga_client):
    client, post = fga_client
    post.side_effect = fga.requests.Timeout('secret-token')
    with pytest.raises(fga.FgaError) as error:
        client.check(subject='user:a', relation='can_view', resource='document:a')
    assert 'secret-token' not in str(error.value)


def test_fga_rejects_cross_store_injection():
    with pytest.raises(ValueError):
        fga.FgaClient('https://api.us1.fga.dev', '../other', 'Model123', lambda: 'token')


def test_retrieval_never_dispatches_restricted_content():
    principal = identity.VerifiedIdentity(issuer=ISSUER, subject='auth0|intern')
    client = Mock()
    client.check.side_effect = [False, True]
    model = Mock()
    candidates = [('document:salary', 'SECRET SALARY'), ('document:guide', 'PUBLIC GUIDE')]
    model(retrieval.authorized_candidates(principal, candidates, client))
    assert model.call_args.args == (['PUBLIC GUIDE'],)
    assert all(call.kwargs['subject'] == 'user:auth0|intern' for call in client.check.call_args_list)


def test_retrieval_outage_aborts_before_model_dispatch():
    principal = identity.VerifiedIdentity(issuer=ISSUER, subject='auth0|intern')
    client = Mock()
    client.check.side_effect = [True, fga.FgaError('unavailable')]
    model = Mock()
    with pytest.raises(fga.FgaError):
        model(retrieval.authorized_candidates(principal, [('document:a', 'A'), ('document:b', 'B')], client))
    model.assert_not_called()
