"""Offline tests for user-bound Auth0 Connected Accounts operations."""

import importlib.util
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

path = Path(__file__).resolve().parents[2] / 'src/nodes/tool_auth0/token_vault/connected_accounts.py'
spec = importlib.util.spec_from_file_location('connected_accounts_test', path)
module = importlib.util.module_from_spec(spec)
spec.loader.exec_module(module)
coordinator_spec = importlib.util.spec_from_file_location(
    'connected_coordinator_test', path.with_name('coordinator.py')
)
coordinator_module = importlib.util.module_from_spec(coordinator_spec)
coordinator_spec.loader.exec_module(coordinator_module)
ISSUER = 'https://tenant.us.auth0.com/'
SCOPE = 'https://www.googleapis.com/auth/gmail.readonly'


@pytest.fixture
def setup(monkeypatch):
    validator = Mock()
    validator.verify.return_value = SimpleNamespace(subject='user-a', issuer=ISSUER)
    account_validator = Mock()
    account_validator.verify.return_value = SimpleNamespace(subject='user-a', issuer=ISSUER)
    request = Mock()
    monkeypatch.setattr(module.requests, 'request', request)
    client = module.ConnectedAccounts(ISSUER, validator, account_validator, 'https://app.example/callback')
    return client, validator, account_validator, request


def reply(data, status=200):
    result = Mock(status_code=status)
    result.json.return_value = data
    return result


def test_select_unique_checks_current_user_and_scope(setup):
    client, _, _, request = setup
    request.return_value = reply({'accounts': [{'id': 'cac_a', 'connection': 'google-oauth2', 'scopes': [SCOPE]}]})
    assert client.select_unique('api', 'account', 'google-oauth2', 'cac_a', [SCOPE])['id'] == 'cac_a'
    assert request.call_args.kwargs['headers'] == {'Authorization': 'Bearer account'}
    assert request.call_args.kwargs['allow_redirects'] is False
    with pytest.raises(module.ConnectedAccountsError):
        client.select_unique('api', 'account', 'google-oauth2', 'cac_other', [SCOPE])
    with pytest.raises(module.ConnectedAccountsError):
        client.select_unique('api', 'account', 'google-oauth2', 'cac_a', ['missing'])


def test_list_connections_verifies_identity_and_sanitizes_response(setup):
    client, _, validator, request = setup
    request.return_value = reply(
        {'connections': [{'name': 'google-oauth2', 'strategy': 'google-oauth2', 'scopes': [SCOPE], 'extra': 'omit'}]}
    )
    assert client.list_connections('api', 'account') == [
        {'name': 'google-oauth2', 'strategy': 'google-oauth2', 'scopes': [SCOPE]}
    ]
    assert request.call_args.args == ('GET', ISSUER + 'me/v1/connected-accounts/connections')
    request.return_value = reply({'connections': [{}]})
    with pytest.raises(module.ConnectedAccountsError):
        client.list_connections('api', 'account')
    request.reset_mock()
    validator.verify.return_value.subject = 'other'
    with pytest.raises(module.ConnectedAccountsError):
        client.list_connections('api', 'account')
    request.assert_not_called()


def test_cross_user_and_ambiguous_accounts_fail_closed(setup):
    client, _, account_validator, request = setup
    account_validator.verify.return_value.subject = 'user-b'
    with pytest.raises(module.ConnectedAccountsError):
        client.list_accounts('api', 'account', 'google-oauth2')
    request.assert_not_called()
    account_validator.verify.return_value.subject = 'user-a'
    request.return_value = reply(
        {
            'accounts': [
                {'id': 'one', 'connection': 'google-oauth2', 'scopes': [SCOPE]},
                {'id': 'two', 'connection': 'google-oauth2', 'scopes': [SCOPE]},
            ]
        }
    )
    with pytest.raises(module.ConnectedAccountsError):
        client.select_unique('api', 'account', 'google-oauth2', 'one', [SCOPE])


def test_unfiltered_listing_returns_one_user_bound_snapshot(setup):
    client, _, account_validator, request = setup
    entries = [
        {'id': 'drive', 'connection': 'google-oauth2', 'scopes': [SCOPE]},
        {'id': 'slack', 'connection': 'sign-in-with-slack', 'scopes': ['identity.basic'], 'access_type': 'offline'},
    ]
    request.return_value = reply(
        {'accounts': [{**entries[0], 'access_type': 'unrecognized', 'extra': 'omit'}, {**entries[1], 'extra': 'omit'}]}
    )
    assert client.list_accounts('api', 'account') == entries
    assert request.call_count == 1 and request.call_args.kwargs['params'] is None
    request.return_value = reply({'accounts': entries, 'next': 'synthetic-cursor'})
    with pytest.raises(module.ConnectedAccountsError):
        client.list_accounts('api', 'account')
    request.return_value = reply({'error': 'synthetic detail'}, 429)
    with pytest.raises(module.ConnectedAccountsError) as error:
        client.list_accounts('api', 'account')
    assert error.value.status == 429 and 'detail' not in str(error.value)
    request.reset_mock()
    account_validator.verify.return_value.subject = 'other'
    with pytest.raises(module.ConnectedAccountsError):
        client.list_accounts('api', 'account')
    request.assert_not_called()


def test_delete_account_is_user_bound_and_handles_empty_response(setup):
    client, _, account_validator, request = setup
    request.return_value = reply(None, 204)
    assert client.delete_account('api', 'account', 'cac_a|b') is None
    assert request.call_args.args == ('DELETE', ISSUER + 'me/v1/connected-accounts/accounts/cac_a%7Cb')
    request.return_value.json.assert_not_called()
    account_validator.verify.return_value.subject = 'other'
    request.reset_mock()
    with pytest.raises(module.ConnectedAccountsError):
        client.delete_account('api', 'account', 'cac_a')
    request.assert_not_called()


@pytest.mark.parametrize('account_id', ['../other', '.', '..', 'a%2fb', 'a\\b', 'a\nb'])
def test_delete_rejects_unsafe_account_ids(setup, account_id):
    client, _, _, request = setup
    with pytest.raises(ValueError):
        client.delete_account('api', 'account', account_id)
    request.assert_not_called()


def test_delete_failure_is_sanitized(setup):
    client, _, _, request = setup
    request.side_effect = TimeoutError('sensitive credential')
    with pytest.raises(module.ConnectedAccountsError) as error:
        client.delete_account('api', 'account', 'cac_a')
    assert 'sensitive credential' not in str(error.value)


@pytest.mark.parametrize('data', [{}, {'accounts': [{}]}, {'accounts': 'bad'}])
def test_malformed_and_revoked_responses_are_sanitized(setup, data):
    client, _, _, request = setup
    request.return_value = reply(data)
    with pytest.raises(module.ConnectedAccountsError):
        client.list_accounts('secret', 'secret', 'google-oauth2')
    request.return_value = reply({'error': 'secret'}, 401)
    with pytest.raises(module.ConnectedAccountsError) as error:
        client.list_accounts('secret', 'secret', 'google-oauth2')
    assert 'secret' not in str(error.value)


@pytest.mark.parametrize('status', [200, 201])
@pytest.mark.parametrize('completion_status', [200, 201])
def test_connect_and_complete_contracts(setup, status, completion_status):
    client, _, _, request = setup
    request.return_value = reply(
        {
            'auth_session': 'session',
            'connect_uri': ISSUER + 'connect',
            'connect_params': {'ticket': 'ticket'},
            'expires_in': 300,
        },
        status,
    )
    pending = client.initiate('api', 'account', 'google-oauth2', ['openid', 'profile', SCOPE])
    assert pending['subject'] == 'user-a' and len(pending['state']) > 20
    assert request.call_args.kwargs['json']['state'] == pending['state']
    request.return_value = reply({'id': 'cac_a', 'connection': 'google-oauth2'}, completion_status)
    assert client.complete('api', 'account', auth_session='session', connect_code='code')['id'] == 'cac_a'
    assert request.call_args.kwargs['json']['redirect_uri'] == 'https://app.example/callback'


def test_connect_rejects_unexpected_success_status(setup):
    client, _, _, request = setup
    request.return_value = reply({}, 202)
    with pytest.raises(module.ConnectedAccountsError):
        client.initiate('api', 'account', 'google-oauth2', ['openid'])


def test_rejects_malicious_connect_uri(setup):
    client, _, _, request = setup
    request.return_value = reply(
        {
            'auth_session': 'session',
            'connect_uri': 'https://evil.example/connect',
            'connect_params': {'ticket': 'ticket'},
            'expires_in': 300,
        }
    )
    with pytest.raises(module.ConnectedAccountsError):
        client.initiate('api', 'account', 'google-oauth2', ['openid'])


def test_connection_workflow_checks_identity_and_prevents_replay(setup, tmp_path):
    client, _, account_validator, request = setup
    workflow = module.ConnectionWorkflow(client, tmp_path / 'connections.sqlite')
    request.return_value = reply(
        {
            'auth_session': 'session',
            'connect_uri': ISSUER + 'connect',
            'connect_params': {'ticket': 'ticket'},
            'expires_in': 300,
        }
    )
    assert 'ticket=ticket' in workflow.initiate('api', 'account', 'google-oauth2', ['openid'])
    state = request.call_args.kwargs['json']['state']
    account_validator.verify.return_value.subject = 'other'
    with pytest.raises(module.ConnectedAccountsError):
        workflow.complete('api', 'account', state, 'code')
    account_validator.verify.return_value.subject = 'user-a'
    request.return_value = reply({'id': 'cac_a', 'connection': 'google-oauth2'})
    assert workflow.complete('api', 'account', state, 'code')['id'] == 'cac_a'
    with pytest.raises(module.ConnectedAccountsError):
        workflow.complete('api', 'account', state, 'code')


def test_uncertain_completion_is_never_retried(setup, tmp_path):
    client, _, _, request = setup
    workflow = module.ConnectionWorkflow(client, tmp_path / 'connections.sqlite')
    request.return_value = reply(
        {
            'auth_session': 'session',
            'connect_uri': ISSUER + 'connect',
            'connect_params': {'ticket': 'ticket'},
            'expires_in': 300,
        }
    )
    workflow.initiate('api', 'account', 'google-oauth2', ['openid'])
    state = request.call_args.kwargs['json']['state']
    request.side_effect = TimeoutError('secret')
    with pytest.raises(module.ConnectedAccountsError):
        workflow.complete('api', 'account', state, 'code')
    count = request.call_count
    with pytest.raises(module.ConnectedAccountsError):
        workflow.complete('api', 'account', state, 'code')
    assert request.call_count == count


def test_host_coordinator_uses_verified_principal_and_same_user_tokens(setup, tmp_path):
    client, validator, account_validator, request = setup
    supplier = Mock(return_value='account-token')
    workflow = module.ConnectionWorkflow(client, tmp_path / 'host.sqlite')
    host = coordinator_module.ConnectedAccountCoordinator(validator, supplier, client, workflow)
    request.return_value = reply({'accounts': [{'id': 'cac_a', 'connection': 'google-oauth2', 'scopes': [SCOPE]}]})
    assert host.list_accounts('api-token', 'google-oauth2')[0]['id'] == 'cac_a'
    assert supplier.call_args.args[0].subject == 'user-a'
    assert account_validator.verify.call_args.args == ('account-token',)
    account_validator.verify.return_value.subject = 'other'
    with pytest.raises(module.ConnectedAccountsError):
        host.list_accounts('api-token', 'google-oauth2')


def test_host_coordinator_sanitizes_token_acquisition_failure(setup, tmp_path):
    client, validator, _, request = setup
    supplier = Mock(side_effect=RuntimeError('sensitive-token'))
    host = coordinator_module.ConnectedAccountCoordinator(
        validator, supplier, client, module.ConnectionWorkflow(client, tmp_path / 'host.sqlite')
    )
    with pytest.raises(ValueError) as error:
        host.list_accounts('api-token', 'google-oauth2')
    assert 'sensitive-token' not in str(error.value)
    request.assert_not_called()
