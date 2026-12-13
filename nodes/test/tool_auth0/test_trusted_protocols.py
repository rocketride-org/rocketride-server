"""Offline tests for trusted Token Vault and CIBA transport helpers."""

import importlib.util
import json
import sys
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock
from urllib.parse import parse_qs

import pytest


ROOT = Path(__file__).resolve().parents[2] / 'src' / 'nodes' / 'tool_auth0'


def load(path):
    spec = importlib.util.spec_from_file_location('auth0_protocol_test_' + path.split('/')[0], ROOT / path)
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


vault = load('token_vault/client.py')
ciba = load('async_authorization/client.py')
binding = load('async_authorization/binding.py')
ISSUER = 'https://tenant.us.auth0.com/'


def response(status, body):
    result = Mock(status_code=status)
    result.json.return_value = body
    return result


def test_vault_uses_presented_credential_not_caller_user_id(monkeypatch):
    validator = Mock(issuer=ISSUER)
    validator.verify.side_effect = lambda token: SimpleNamespace(subject={'token-a': 'a', 'token-b': 'b'}[token])
    post = Mock(side_effect=lambda *a, **kw: response(200, {'access_token': 'provider-' + kw['json']['subject_token']}))
    monkeypatch.setattr(vault.requests, 'post', post)
    client = vault.TokenVault(ISSUER, 'client', 'client-secret', validator)
    connector = Mock(side_effect=lambda principal, token: [principal.subject, token[-1]])
    assert client.execute('token-a', 'google-oauth2', connector) == ['a', 'a']
    assert client.execute('token-b', 'google-oauth2', connector) == ['b', 'b']
    assert 'user_id' not in post.call_args.kwargs['json']
    assert post.call_args.kwargs['allow_redirects'] is False
    assert post.call_args.kwargs['json']['subject_token_type'] == 'urn:ietf:params:oauth:token-type:access_token'


def test_vault_invalid_identity_revocation_and_errors_are_sanitized(monkeypatch):
    validator = Mock(issuer=ISSUER)
    validator.verify.side_effect = ValueError('private-token')
    post = Mock()
    monkeypatch.setattr(vault.requests, 'post', post)
    client = vault.TokenVault(ISSUER, 'client', 'client-secret', validator)
    connector = Mock()
    with pytest.raises(vault.VaultError) as error:
        client.execute('invalid', 'google-oauth2', connector)
    assert 'private-token' not in str(error.value)
    post.assert_not_called()
    validator.verify.side_effect = None
    post.return_value = response(403, {'error_description': 'client-secret'})
    with pytest.raises(vault.VaultError) as error:
        client.execute('valid', 'google-oauth2', connector)
    assert 'client-secret' not in str(error.value)
    connector.assert_not_called()


def test_vault_rejects_direct_token_output(monkeypatch):
    validator = Mock(issuer=ISSUER)
    validator.verify.return_value = SimpleNamespace(subject='a')
    monkeypatch.setattr(vault.requests, 'post', Mock(return_value=response(200, {'access_token': 'provider-secret'})))
    client = vault.TokenVault(ISSUER, 'client', 'client-secret', validator)
    with pytest.raises(vault.VaultError):
        client.execute('user-token', 'google-oauth2', lambda *_: {'nested': ['provider-secret']})


def test_ciba_initiate_constructs_official_request(monkeypatch):
    post = Mock(return_value=response(200, {'auth_req_id': 'request', 'expires_in': 300, 'interval': 5}))
    monkeypatch.setattr(ciba.requests, 'post', post)
    client = ciba.CibaClient(ISSUER, 'client', 'secret', 'https://api.example/')
    assert client.initiate('auth0|user', 'Approve synthetic action') == {
        'auth_req_id': 'request',
        'expires_in': 300,
        'interval': 5,
    }
    assert post.call_args.args[0] == ISSUER + 'bc-authorize'
    assert json.loads(post.call_args.kwargs['data']['login_hint']) == {
        'format': 'iss_sub',
        'iss': ISSUER,
        'sub': 'auth0|user',
    }
    assert post.call_args.kwargs['allow_redirects'] is False


@pytest.mark.parametrize('expiry', [1, 300])
def test_ciba_requested_expiry(monkeypatch, expiry):
    post = Mock(return_value=response(200, {'auth_req_id': 'request', 'expires_in': expiry, 'interval': 5}))
    monkeypatch.setattr(ciba.requests, 'post', post)
    client = ciba.CibaClient(ISSUER, 'client', 'secret', 'https://api.example/')
    client.initiate('user', 'action', requested_expiry=expiry)
    assert post.call_args.kwargs['data']['requested_expiry'] == expiry


@pytest.mark.parametrize('expiry', [0, 301, True, '30'])
def test_ciba_rejects_invalid_requested_expiry(monkeypatch, expiry):
    post = Mock()
    monkeypatch.setattr(ciba.requests, 'post', post)
    client = ciba.CibaClient(ISSUER, 'client', 'secret', 'https://api.example/')
    with pytest.raises(ValueError):
        client.initiate('user', 'action', requested_expiry=expiry)
    post.assert_not_called()


@pytest.mark.parametrize('status', ['authorization_pending', 'slow_down', 'access_denied', 'expired_token'])
def test_ciba_poll_states(monkeypatch, status):
    post = Mock(return_value=response(400, {'error': status}))
    monkeypatch.setattr(ciba.requests, 'post', post)
    client = ciba.CibaClient(ISSUER, 'client', 'secret', 'https://api.example/')
    assert client.poll('request') == {'status': status}
    assert post.call_args.kwargs['data']['grant_type'] == 'urn:openid:params:grant-type:ciba'


def test_ciba_requests_are_form_encoded_on_the_wire(monkeypatch):
    prepared = []

    def post(url, **kwargs):
        prepared.append(ciba.requests.Request('POST', url, data=kwargs.get('data'), json=kwargs.get('json')).prepare())
        if url.endswith('bc-authorize'):
            return response(200, {'auth_req_id': 'synthetic-request', 'expires_in': 60, 'interval': 5})
        return response(400, {'error': 'authorization_pending'})

    monkeypatch.setattr(ciba.requests, 'post', post)
    client = ciba.CibaClient(ISSUER, 'synthetic-client', 'synthetic-secret', 'https://api.example/')
    details = [{'type': 'synthetic', 'label': 'A & B'}]
    client.initiate('auth0|user', 'Approve A & B', authorization_details=details, requested_expiry=60)
    client.poll('synthetic-request')
    assert all(req.headers['Content-Type'] == 'application/x-www-form-urlencoded' for req in prepared)
    start = parse_qs(prepared[0].body, strict_parsing=True)
    poll = parse_qs(prepared[1].body, strict_parsing=True)
    assert json.loads(start['login_hint'][0]) == {'format': 'iss_sub', 'iss': ISSUER, 'sub': 'auth0|user'}
    assert json.loads(start['authorization_details'][0]) == details
    assert start['binding_message'] == ['Approve A & B']
    assert start['requested_expiry'] == ['60']
    assert poll['grant_type'] == ['urn:openid:params:grant-type:ciba']
    assert poll['auth_req_id'] == ['synthetic-request']
    assert all(
        form['client_id'] == ['synthetic-client'] and form['client_secret'] == ['synthetic-secret']
        for form in (start, poll)
    )


def test_ciba_received_token_is_not_a_verified_approval(monkeypatch):
    monkeypatch.setattr(ciba.requests, 'post', Mock(return_value=response(200, {'access_token': 'synthetic'})))
    client = ciba.CibaClient(ISSUER, 'client', 'secret', 'https://api.example/')
    assert client.poll('request') == {'status': 'token_received', 'access_token': 'synthetic'}


@pytest.mark.parametrize('body', [{}, {'auth_req_id': 'request', 'expires_in': True, 'interval': 5}])
def test_ciba_rejects_malformed_response(monkeypatch, body):
    monkeypatch.setattr(ciba.requests, 'post', Mock(return_value=response(200, body)))
    client = ciba.CibaClient(ISSUER, 'client', 'secret', 'https://api.example/')
    with pytest.raises(ciba.AuthorizationError):
        client.initiate('user', 'action')


def test_approval_binding_rejects_changed_action_expiry_and_wrong_approver():
    proposal = {'action': 'send', 'recipient': 'synthetic@example.com', 'body': 'hello'}
    saved = binding.ApprovalBinding('request', 'initiator', 'approver', binding.proposal_hash(proposal), 200)
    verifier = Mock()
    verifier.verify.return_value = SimpleNamespace(subject='approver')
    options = dict(
        request_id='request', initiator='initiator', proposal=proposal, access_token='token', validator=verifier
    )
    assert binding.verify_binding(saved, now=100, **options).subject == 'approver'
    with pytest.raises(binding.BindingError):
        binding.verify_binding(saved, now=100, **{**options, 'proposal': {**proposal, 'body': 'modified'}})
    with pytest.raises(binding.BindingError):
        binding.verify_binding(saved, now=200, **options)
    with pytest.raises(binding.BindingError):
        binding.verify_binding(saved, now=100, **{**options, 'request_id': 'other'})
    verifier.verify.return_value = SimpleNamespace(subject='someone-else')
    with pytest.raises(binding.BindingError):
        binding.verify_binding(saved, now=100, **options)
