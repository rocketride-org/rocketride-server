"""Synthetic tests for trusted orchestration; no live services or credentials."""

import importlib.util
import sys
import threading
import types
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest.mock import Mock

import pytest


ROOT = Path(__file__).resolve().parents[2] / 'src' / 'nodes' / 'tool_auth0'


def load(name, path):
    spec = importlib.util.spec_from_file_location(name, ROOT / path)
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


retrieval = load('auth0_retrieval_workflow_test', 'fga/workflow.py')
gmail = load('auth0_gmail_adapter_test', 'token_vault/gmail.py')
vault_module = load('auth0_gmail_vault_test', 'token_vault/client.py')


def test_verified_identity_filters_candidates_before_model():
    validator = Mock()
    validator.verify.return_value = types.SimpleNamespace(subject='intern')
    fga = Mock()
    fga.check.side_effect = lambda **kw: kw['resource'] == 'document:public'
    fetch = Mock(side_effect=lambda ref: {'document:public': 'public', 'document:salary': 'secret'}[ref])
    model = Mock(return_value='answer')
    workflow = retrieval.AuthorizedRetrieval(
        validator, fga, lambda _: ['document:salary', 'document:public'], fetch, model, lambda _: True
    )
    assert workflow.answer('intern-token', 'salary?') == 'answer'
    assert model.call_args.args == ('salary?', ['public'])
    fetch.assert_called_once_with('document:public')
    assert all(call.kwargs['subject'] == 'user:intern' for call in fga.check.call_args_list)


def test_authorization_failure_or_staleness_never_calls_model():
    validator = Mock()
    validator.verify.return_value = types.SimpleNamespace(subject='intern')
    fga = Mock()
    fga.check.side_effect = RuntimeError('service outage')
    model, fetch = Mock(), Mock()
    workflow = retrieval.AuthorizedRetrieval(validator, fga, lambda _: ['document:x'], fetch, model, lambda _: True)
    with pytest.raises(retrieval.RetrievalError):
        workflow.answer('token', 'question')
    model.assert_not_called()
    fetch.assert_not_called()
    workflow = retrieval.AuthorizedRetrieval(validator, fga, lambda _: ['document:x'], fetch, model, lambda _: False)
    with pytest.raises(retrieval.RetrievalError):
        workflow.answer('token', 'question')
    model.assert_not_called()


def test_revocation_during_fetch_is_not_sent_to_model():
    validator = Mock()
    validator.verify.return_value = types.SimpleNamespace(subject='intern')
    fga, model = Mock(), Mock()
    fga.check.side_effect = [True, False]
    workflow = retrieval.AuthorizedRetrieval(
        validator, fga, lambda _: ['document:x'], lambda _: 'restricted', model, lambda _: True
    )
    workflow.answer('token', 'question')
    assert model.call_args.args == ('question', [])


def test_sync_rejects_unauthorized_actor_and_propagates_failures():
    validator, writer = Mock(), Mock()
    validator.verify.return_value = types.SimpleNamespace(subject='intern')
    sync = retrieval.AuthorizedTupleSync(validator, lambda _: False, writer)
    with pytest.raises(retrieval.RetrievalError):
        sync.sync('token', deletes=[{'user': 'user:intern', 'relation': 'viewer', 'object': 'document:x'}])
    writer.write_tuples.assert_not_called()
    writer.write_tuples.side_effect = RuntimeError('failed')
    with pytest.raises(retrieval.RetrievalError):
        retrieval.AuthorizedTupleSync(validator, lambda _: True, writer).sync('token', writes=[{}])


def test_concurrent_gmail_calls_do_not_share_credentials(monkeypatch):
    barrier = threading.Barrier(2)
    observed = []
    google_client = types.ModuleType('nodes.tool_google_workspace.gmail.client')

    def build_service(auth_type, config, scopes):
        import json

        token = json.loads(config['userToken'])['access_token']
        service = Mock()
        service.users.return_value.messages.return_value.list.return_value.execute.side_effect = lambda **_: (
            barrier.wait(),
            observed.append(token),
            {'messages': [{'id': token[-1]}]},
        )[-1]
        return service

    google_client.build_service = build_service
    google_client.clean_ref = lambda item: item
    parent = types.ModuleType('nodes.tool_google_workspace.gmail')
    parent.client = google_client
    monkeypatch.setitem(sys.modules, 'nodes.tool_google_workspace.gmail', parent)
    monkeypatch.setitem(sys.modules, 'nodes.tool_google_workspace.gmail.client', google_client)

    validator = Mock(issuer='https://tenant.us.auth0.com/')
    validator.verify.side_effect = lambda token: types.SimpleNamespace(subject=token[-1])
    post = Mock(
        side_effect=lambda *_, **kw: types.SimpleNamespace(
            status_code=200, json=lambda: {'access_token': 'provider-' + kw['json']['subject_token'][-1]}
        )
    )
    monkeypatch.setattr(vault_module.requests, 'post', post)
    vault = vault_module.TokenVault('https://tenant.us.auth0.com/', 'client', 'client-secret', validator)
    adapter = gmail.DelegatedGmail(vault, lambda principal, _: principal.subject in ('a', 'b'))
    with ThreadPoolExecutor(max_workers=2) as executor:
        results = list(executor.map(lambda token: adapter.search(token, 'query'), ['user-a', 'user-b']))
    assert results == [{'messages': [{'id': 'a'}]}, {'messages': [{'id': 'b'}]}]
    assert set(observed) == {'provider-a', 'provider-b'}
    assert 'provider-' not in repr(results)


def test_gmail_denies_connection_before_building_google_client(monkeypatch):
    class Vault:
        def execute(self, token, connection, operation, *, authorize=None):
            if not authorize(types.SimpleNamespace(subject='a')):
                raise ValueError('denied')
            return operation(types.SimpleNamespace(subject='a'), 'secret')

    with pytest.raises(gmail.GmailAccessError):
        gmail.DelegatedGmail(Vault(), lambda *_: False).search('token', 'query')


def test_connected_gmail_denies_before_exchange_when_account_ownership_fails():
    accounts = Mock()
    accounts.select_unique.side_effect = ValueError('not owned')
    vault = Mock()
    vault.execute.side_effect = lambda token, connection, operation, authorize: authorize(
        types.SimpleNamespace(subject='user')
    )
    with pytest.raises(gmail.GmailAccessError):
        gmail.search_connected(vault, accounts, 'api-token', 'account-token', 'cac_other', 'query')
    assert accounts.select_unique.call_args.args[:4] == ('api-token', 'account-token', 'google-oauth2', 'cac_other')
