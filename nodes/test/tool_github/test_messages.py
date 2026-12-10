# =============================================================================
# MIT License
# Copyright (c) 2026 Aparavi Software AG
# =============================================================================

"""No message text the node supplies contains '*': the engine splits error text on it.

The engine writes an error as ``code*message*location`` (engLib/monitor/App.hpp) and the
shell splits it with ``split('*')``, so an asterisk in a message cuts it short in the UI
(the rule in ai/common/config.py, checked by test_credential_resolved.py). Every message
the credential, configuration and new-tool paths actually produce is checked, for inputs
full of asterisks (wildcard map keys, ``tools: ["*"]``, ``authType: "*"``).

GitHub's own error text is passed on as GitHub sent it and is not the node's to change.
Neither is the caller's input that two legacy messages repeat (``file_get`` and
``file_list`` name the path they were given), which is develop's code.
"""

import json

import pytest

from ._fake_github import FakeGitHub, app, app_config, dispatch, install, real_node
from ._stubs import flat_config, scoped_stubs


def _start_error(cfg):
    """The start error and the validator's warnings for ``cfg``, on the flat config (see _stubs.FlatConfig)."""
    with scoped_stubs(cfg):
        from rocketlib import warning
        from tool_github import node_config
        from tool_github.IValidator import IValidator

        view = flat_config(cfg)
        with pytest.raises(ValueError) as error:
            node_config.read_options(view)
            node_config.read_auth(view)
        validator = IValidator()
        # The restricted view for the auth, the full one for the options (params)
        validator._config_restricted = view
        validator._config_view = view
        validator.validateConfig()
        return [str(error.value), *(str(call.args[0]) for call in warning.call_args_list)]


START_CONFIGS = [
    {'authType': '*', 'token': 'x'},
    {'credentialMap': ['*']},
    {'credentialMap': '["*"]'},
    {'credentialMap': {'*/x': 'tok'}},
    {'credentialMap': {'Acme/*': 'tok-1', 'acme/*': 'tok-2'}},
    {'credentialMap': {'*': 'tok'}, 'token': 'node'},
    {'credentialMap': {'*': 'tok'}, 'authType': 'app', 'appId': '1'},
    {'credentialMap': {'acme/*': ''}},
    {'credentialMap': {'acme/*': 'a b'}},
    {'credentialMap': {'acme/*': 5}},
    {'credentialMap': {'*': {'appId': '1'}}},
    {'credentialMap': {'*': {'appId': True, 'privateKey': 'x'}}},
    {'credentialMap': {'*': {'appId': '1', 'privateKey': 'not a pem'}}},
    {'credentialMap': {'*': {'appId': '1', 'privateKey': 'x', '*': 1}}},
    {'credentialMap': {'*': {'appId': '1', 'privateKey': 'x', 'installationId': '1*2'}}},
    {'credentialMap': {'acme/*': '${ROCKETRIDE_A'}},
    {'credentialMap': {'acme/*': '${ROCKETRIDE_MISSING}'}},
    {'credentialMap': json.dumps({'acme/*': '${ROCKETRIDE_MISSING}'})},
    {'credentialMap': {'acme/*': '<REDACTED>'}},
    {'credentialMap': '${ROCKETRIDE_MAP}'},
    {'credentialMap': '{"acme/*": '},
    # The node's token is read beside a map only
    {'token': 'a*b c', 'credentialMap': {'acme/api': 'tok'}},
]


@pytest.mark.parametrize('cfg', START_CONFIGS, ids=range(len(START_CONFIGS)))
def test_no_start_error_or_warning_contains_an_asterisk(cfg):
    for message in _start_error(cfg):
        assert '*' not in message, message


@pytest.fixture
def github(monkeypatch):
    fake = FakeGitHub()
    install(monkeypatch, fake)
    return fake


def _outcome(inst, tool, args):
    """The text a tool call returns or raises: the result's message, or the error."""
    try:
        result = dispatch(inst, tool, args)
    except Exception as exc:  # noqa: BLE001 - the error text is what is checked
        return str(exc)
    return result.get('message', '') if isinstance(result, dict) else ''


CALLS = [
    ('label_list', {'repo': 'other/x'}),
    ('issue_get', {'repo': 'other/x', 'issue_number': 1}),
    ('org_list_repos', {'org': 'zeta'}),
    ('org_list_repos', {'org': '*'}),
    ('issue_get', {'repo': 'acme/*', 'issue_number': 1}),
    ('issue_get', {'repo': '*/x', 'issue_number': 1}),
    ('graphql', {'query': 'query { viewer { login } }'}),
    ('graphql', {'query': 'query { viewer { login } }', 'repo': '*'}),
    ('user_get', {}),
    ('installation_repos', {}),
    ('user_get_repos', {'affiliation': '*'}),
    ('user_get_repos', {'visibility': '*'}),
    ('issue_add_labels', {'repo': 'acme/*', 'issue_number': 1, 'labels': ['*']}),
    ('file_get', {'repo': 'acme/app', 'path': '../*'}),
    ('pr_request_reviewers', {'repo': 'acme/*', 'pr_number': 1, 'reviewers': ['*']}),
    ('pr_remove_requested_reviewers', {'repo': 'acme/*', 'pr_number': 1, 'reviewers': ['*']}),
    ('repo_tree', {'repo': 'acme/*'}),
    ('repo_tree', {'repo': 'acme/app', 'walk': True, 'max_requests': '*'}),
]


@pytest.mark.parametrize(('tool', 'args'), CALLS, ids=[f'{t}-{i}' for i, (t, _) in enumerate(CALLS)])
def test_no_credential_or_input_error_contains_an_asterisk(github, rsa_private_key_pem, tool, args):
    configs = [
        {'credentialMap': {'acme/*': 'tok-acme'}},
        app_config(rsa_private_key_pem),
        {'credentialMap': {'acme/*': app(rsa_private_key_pem, '1')}},
    ]
    for cfg in configs:
        with real_node(cfg) as inst:
            message = _outcome(inst, tool, args)
        assert '*' not in message, (cfg, message)


def test_credential_errors_from_github_answers_contain_no_asterisk(github, rsa_private_key_pem):
    github.installations = {'acme/api': 11}
    with real_node(app_config(rsa_private_key_pem)) as inst:
        messages = [_outcome(inst, 'label_list', {'repo': 'gamma/x'})]
        github.mint_missing = {'11'}
        messages.append(_outcome(inst, 'label_list', {'repo': 'acme/api'}))
        github.lookup_status = 500
        messages.append(_outcome(inst, 'label_list', {'repo': 'beta/y'}))
    assert all(messages)
    assert [m for m in messages if '*' in m] == []
