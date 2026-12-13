"""Offline tests for the trusted Slack Vault adapter."""

import importlib.util
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

path = Path(__file__).resolve().parents[2] / 'src/nodes/tool_auth0/token_vault/slack.py'
spec = importlib.util.spec_from_file_location('slack_vault_test', path)
module = importlib.util.module_from_spec(spec)
spec.loader.exec_module(module)


@pytest.fixture
def setup(monkeypatch):
    principal = SimpleNamespace(subject='employee')
    accounts = Mock()
    clients = []

    class Client:
        def __init__(self, kind, config, bag):
            clients.append((kind, config, bag))

        def check_connection(self):
            return {'team_id': 'T123', 'user_id': 'U123', 'bot_id': None}

        def channel_history(self, channel, limit):
            return [{'text': 'synthetic', 'channel': channel}]

    monkeypatch.setattr(module, '_client_type', lambda: Client)

    class Vault:
        def execute(self, token, connection, operation, *, authorize):
            if authorize(principal) is not True:
                raise RuntimeError('denied')
            return operation(principal, 'xoxp-synthetic')

    return Vault(), accounts, clients


def invoke(setup, *, authorize=lambda user, channel: True, verify=lambda user, account, identity: True):
    vault, accounts, _ = setup
    return module.read_connected(
        vault, accounts, 'api', 'account', 'cac_1', 'C123', authorize=authorize, verify_identity=verify
    )


def test_user_owned_account_and_per_call_client(setup):
    assert invoke(setup) == {'messages': [{'text': 'synthetic', 'channel': 'C123'}]}
    invoke(setup)
    _, accounts, clients = setup
    assert accounts.select_unique.call_args.kwargs['required_scopes'] == module.SLACK_SCOPES
    assert len(clients) == 2 and clients[0][1] is not clients[1][1]


def test_denied_channel_or_identity_never_reads(setup):
    with pytest.raises(module.SlackAccessError):
        invoke(setup, authorize=lambda user, channel: False)
    assert setup[2] == []
    with pytest.raises(module.SlackAccessError):
        invoke(setup, verify=lambda user, account, identity: False)


def test_account_failure_and_invalid_channel_fail_closed(setup):
    setup[1].select_unique.side_effect = RuntimeError('secret')
    with pytest.raises(module.SlackAccessError, match='not authorized'):
        invoke(setup)
    assert setup[2] == []
    with pytest.raises(ValueError):
        module.read_connected(
            setup[0],
            setup[1],
            'api',
            'account',
            'id',
            '../bad',
            authorize=lambda *_: True,
            verify_identity=lambda *_: True,
        )
