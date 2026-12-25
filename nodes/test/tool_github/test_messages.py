# =============================================================================
# MIT License
# Copyright (c) 2026 Aparavi Software AG
# =============================================================================

"""No message text the node supplies contains '*': the engine splits error text on it.

The engine writes an error as ``code*message*location`` (engLib/monitor/App.hpp) and the
shell splits it with ``split('*')``, so an asterisk in a message cuts it short in the UI.
Every message the connection, configuration and new-tool paths actually produce is
checked, for inputs full of asterisks (``tools: ["*"]``, a connection's fields holding one).

GitHub's own error text is passed on as GitHub sent it and is not the node's to change.
Neither is the caller's input that two legacy messages repeat (``file_get`` and
``file_list`` name the path they were given), which is develop's code.
"""

import pytest

from ._fake_github import FakeGitHub, app_config, dispatch, install, real_node, response
from ._stubs import flat_config, scoped_stubs, to_conn_config, to_connection


def _start_error(cfg):
    """The start error and the validator's warnings for ``cfg``: the node's options on the flat config, the connection's fields."""
    with scoped_stubs(cfg):
        from rocketlib import warning
        from tool_github import node_config
        from tool_github.IValidator import IValidator

        view = flat_config(to_conn_config(cfg))
        with pytest.raises(ValueError) as error:
            node_config.read_options(view)
            node_config.read_connection(to_connection(cfg))
        validator = IValidator()
        # The restricted view for the gates, the full one for the options (params)
        validator._config_restricted = view
        validator._config_view = view
        validator.validateConfig()
        return [str(error.value), *(str(call.args[0]) for call in warning.call_args_list)]


START_CONFIGS = [
    {'pat': 'a*b c'},
    {'credentialMode': '*', 'pat': '*'},
    {'pat': '', 'installationId': ''},
    {'credentialMode': 'app', 'appId': '*'},
    {'credentialMode': 'app', 'appId': '1', 'privateKey': 'not a pem*'},
    {'credentialMode': 'app', 'appId': '1', 'privateKey': 'x', 'installationId': '1*2'},
    {'apiUrl': 'http://*.example.com/*', 'pat': 'tok'},
    {'pat': 'tok', 'defaultRepo': 'acme/*'},
]


@pytest.mark.parametrize('cfg', START_CONFIGS, ids=range(len(START_CONFIGS)))
def test_no_start_error_or_warning_contains_an_asterisk(cfg):
    for message in _start_error(cfg):
        assert '*' not in message, message


class _PlainNotFound(dict):
    """Routes that answer a request no test set up with GitHub's own 404, which names no path."""

    def get(self, key, default=None):
        return super().get(key, response({'message': 'Not Found'}, 404))


@pytest.fixture
def github(monkeypatch):
    # A token call is sent, so GitHub answers it; the fake's own miss text repeats the path,
    # which is the caller's input and not the node's message
    fake = FakeGitHub()
    fake.routes = _PlainNotFound()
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
        {'pat': 'tok-acme'},
        app_config(rsa_private_key_pem),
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
