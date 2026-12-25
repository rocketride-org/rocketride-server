# =============================================================================
# MIT License
# Copyright (c) 2026 Aparavi Software AG
# =============================================================================

"""Real engine dispatch of the new tools, with the node's real IGlobal built from config.

The node is loaded from this checkout under the engine's rocketlib; only the node
config, its GitHub connection and HTTP are stood in. Run with ``engine -m pytest``, separately from the
stub-based unit tests or in the same directory run.
"""

import importlib.util
import json
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

pytest.importorskip('engLib', reason='Run with engine -m pytest for native tool dispatch')

from ._fake_github import FakeGitHub, connection_server, install, response  # noqa: E402
from ._stubs import connection, to_conn_config, to_connection  # noqa: E402

_PACKAGE = '_github_credentials_engine_test'
TOKEN = 'ghp_sentinel_engine_2592pr3'


@pytest.fixture
def node(monkeypatch):
    package = Path(__file__).resolve().parents[2] / 'src' / 'nodes' / 'tool_github'
    spec = importlib.util.spec_from_file_location(
        _PACKAGE, package / '__init__.py', submodule_search_locations=[str(package)]
    )
    module = importlib.util.module_from_spec(spec)
    sys.modules[_PACKAGE] = module
    github = FakeGitHub()
    install(monkeypatch, github)
    try:
        spec.loader.exec_module(module)
        # The package __init__ is empty: the classes live in their submodules
        iglobal = importlib.import_module(f'{_PACKAGE}.IGlobal')
        iinstance = importlib.import_module(f'{_PACKAGE}.IInstance')

        def build(cfg):
            # self.server is the engine's property: the node's class shadows it with the connection
            # the flat config names (its pat, or its App), TOKEN as its token on GitHub.com when it names none
            served = connection_server(to_connection(cfg) or connection(pat=TOKEN))
            monkeypatch.setattr(iglobal.IGlobal, 'server', served, raising=False)
            # The engine's own resolver reads the stored, path-addressed config
            glb = iglobal.IGlobal()
            glb.IEndpoint = SimpleNamespace(endpoint=SimpleNamespace(openMode='open'))
            glb.glb = SimpleNamespace(logicalType='rocketride.tool_github', connConfig=to_conn_config(cfg))
            glb.beginGlobal()
            inst = iinstance.IInstance()
            inst.IGlobal = glb
            return inst

        yield SimpleNamespace(build=build, github=github, IGlobal=iglobal.IGlobal, IInstance=iinstance.IInstance)
    finally:
        for key in list(sys.modules):
            if key == _PACKAGE or key.startswith(_PACKAGE + '.'):
                del sys.modules[key]


def _invoke(inst, tool, args):
    param = {'op': 'tool.invoke', 'tool_name': tool, 'input': json.dumps(args)}
    inst.invoke(param)
    return param['output']


def test_a_write_dispatches_with_json_input_and_the_matching_credential(node):
    node.github.routes[('POST', '/repos/acme/api/pulls/7/requested_reviewers')] = response(
        {'number': 7, 'requested_reviewers': [{'login': 'octocat'}], 'requested_teams': []}, 201
    )
    inst = node.build({'pat': TOKEN})
    output = _invoke(inst, 'pr_request_reviewers', {'repo': 'acme/api', 'pr_number': 7, 'reviewers': ['octocat']})
    assert output['status'] == 201
    assert output['data'] == {'number': 7, 'requested_reviewers': ['octocat'], 'requested_teams': []}
    assert 'rate_limit' in output
    [call] = node.github.calls
    assert (call.method, call.path, call.bearer) == ('POST', '/repos/acme/api/pulls/7/requested_reviewers', TOKEN)
    assert call.body == {'reviewers': ['octocat'], 'team_reviewers': []}


def test_a_legacy_error_is_redacted_through_dispatch(node):
    node.github.routes[('GET', '/repos/acme/api/issues/1')] = lambda call: response(
        {'message': f'token {call.bearer} is not allowed'}, 403
    )
    inst = node.build({'pat': TOKEN})
    with pytest.raises(ValueError) as error:
        inst.invoke({'op': 'tool.invoke', 'tool_name': 'issue_get', 'input': {'repo': 'acme/api', 'issue_number': 1}})
    assert TOKEN not in f'{error.value} {error.value!r}'
    assert '[REDACTED]' in str(error.value)
    assert node.github.bearer_for('/repos/acme/api/issues/1') == TOKEN


def test_a_call_cannot_lift_the_controls_read_only_mode(node):
    """The readOnly gate is the node's setting: a call of a read-only control cannot write, whatever it sends."""
    from rocketlib.config import ConfigError

    from ..framework.controls import bind_call, resolved_config

    reader = node.build({'pat': TOKEN, 'readOnly': True})
    node.github.routes[('POST', '/repos/acme/api/issues/7/labels')] = response([{'name': 'bug'}])
    args = {'repo': 'acme/api', 'issue_number': 7, 'labels': ['bug']}

    # A call that sends the old parameter is refused: readOnly is no longer one
    sent = bind_call(node.IInstance(), reader.IGlobal, {'readOnly': False})
    with pytest.raises(ConfigError, match='readOnly'):
        _ = sent.settings

    # A call whose settings say writes are on still reads the control's gate
    settled = node.IInstance()
    settled.IGlobal = reader.IGlobal
    settled._settings = resolved_config('rocketride.tool_github', to_conn_config({'pat': TOKEN, 'readOnly': False}))
    refused = _invoke(settled, 'issue_add_labels', args)

    assert refused['message'].startswith('issue_add_labels refused by readOnly')
    assert node.github.calls == []

    # A control configured to write does
    written = _invoke(node.build({'pat': TOKEN}), 'issue_add_labels', args)
    assert written['status'] == 200
    assert [call.path for call in node.github.calls] == ['/repos/acme/api/issues/7/labels']
