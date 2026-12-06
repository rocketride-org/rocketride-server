# =============================================================================
# MIT License
# Copyright (c) 2026 Aparavi Software AG
#
# Permission is hereby granted, free of charge, to any person obtaining a copy
# of this software and associated documentation files (the "Software"), to deal
# in the Software without restriction, including without limitation the rights
# to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
# copies of the Software, and to permit persons to whom the Software is
# furnished to do so, subject to the following conditions:
#
# The above copyright notice and this permission notice shall be included in
# all copies or substantial portions of the Software.
#
# THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
# IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
# FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
# AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
# LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
# OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
# SOFTWARE.
# =============================================================================

"""
A process a node starts gets the OS basics and the node's own settings, nothing else of the engine's.

``child_environment`` copies only the names a process needs to start, sets
``PYTHONUNBUFFERED=1``, then applies the node's setting last, so it wins. The
task's database credential map, and a tooling name that looks like a secret,
never pass by their prefix.
"""

import pytest

import ai.common.child_environment as child_environment_module
from ai.common.child_environment import child_environment

# ==== Constants ==================================================================

#: An engine environment: the OS basics next to settings no child may see.
ENGINE = {
    'PATH': '/usr/local/bin:/usr/bin',
    'HOME': '/home/engine',
    'PYTHONPATH': '/opt/rocketride/lib',
    'LC_ALL': 'C.UTF-8',
    'OPENAI_API_KEY': 'sk-provider',
    'ANTHROPIC_API_KEY': 'sk-ant-provider',
    'RR_OAUTH_BROKER_URL': 'https://broker.example',
    'RR_ENCRYPTION_KEY': 'secret',
    'AWS_SECRET_ACCESS_KEY': 'aws-secret',
    'AWS_PROFILE': 'engine',
    'HF_TOKEN': 'hf-token',
    'ROCKETRIDE_APIKEY': 'rr-key',
}


# ==== What passes ================================================================


def test_only_the_os_basics_and_the_pipelines_namespace_pass():
    # ROCKETRIDE_* is what a pipe already reads as ${ROCKETRIDE_*}; the node's own default server needs it
    env = child_environment(environ=ENGINE)
    assert env == {
        'PATH': '/usr/local/bin:/usr/bin',
        'HOME': '/home/engine',
        'PYTHONPATH': '/opt/rocketride/lib',
        'LC_ALL': 'C.UTF-8',
        'ROCKETRIDE_APIKEY': 'rr-key',
        'PYTHONUNBUFFERED': '1',
    }


@pytest.mark.parametrize(
    'name',
    [
        'OPENAI_API_KEY',
        'ANTHROPIC_API_KEY',
        'RR_OAUTH_BROKER_URL',
        'RR_ENCRYPTION_KEY',
        'AWS_SECRET_ACCESS_KEY',
        'AWS_PROFILE',
        'HF_TOKEN',
    ],
)
def test_no_engine_setting_or_key_passes(name):
    assert name not in child_environment(environ=ENGINE)


def test_names_match_case_insensitively_and_keep_their_spelling():
    environ = {'Path': r'C:\Windows', 'SystemRoot': r'C:\Windows', 'https_proxy': 'http://proxy:3128', 'rr_mock': 'x'}
    env = child_environment(environ=environ)
    assert env == {
        'Path': r'C:\Windows',
        'SystemRoot': r'C:\Windows',
        'https_proxy': 'http://proxy:3128',
        'PYTHONUNBUFFERED': '1',
    }


def test_the_tasks_database_credential_map_never_passes_by_its_prefix():
    # ROCKETRIDE_DB_DSNS is the engine's per-task database credentials, not a value of the pipelines' namespace
    env = child_environment(environ={**ENGINE, 'ROCKETRIDE_DB_DSNS': '{"k": "postgres://u:p@h/db"}'})
    assert 'ROCKETRIDE_DB_DSNS' not in env and env['ROCKETRIDE_APIKEY'] == 'rr-key'


def test_the_tasks_database_credential_map_passes_when_the_node_names_it():
    env = child_environment({'ROCKETRIDE_DB_DSNS': '{"k": "mine"}'}, {'ROCKETRIDE_DB_DSNS': '{"k": "engine"}'})
    assert env['ROCKETRIDE_DB_DSNS'] == '{"k": "mine"}'


@pytest.mark.parametrize(
    'name',
    ['UV_PUBLISH_TOKEN', 'UV_INDEX_PRIVATE_PASSWORD', 'UV_PUBLISH_PASSWORD', 'PIP_AUTH_TOKEN', 'PYTHON_API_KEY'],
)
def test_a_tooling_name_that_looks_like_a_secret_does_not_pass(name):
    # The same rule the hosted task filter uses (ai.common.secret_names)
    assert name not in child_environment(environ={name: 'x'})


@pytest.mark.parametrize(
    'name', ['UV_KEYRING_PROVIDER', 'PIP_KEYRING_PROVIDER', 'PYTHON_KEYRING_BACKEND', 'UV_CACHE_DIR', 'PIP_INDEX_URL']
)
def test_a_tooling_setting_that_is_no_secret_passes(name):
    assert child_environment(environ={name: 'x'})[name] == 'x'


def test_a_secret_shaped_rocketride_name_still_passes():
    # The default MCP server reads the pipelines' own ROCKETRIDE_ keys; only the DSN map is held back
    assert child_environment(environ={'ROCKETRIDE_OPENAI_KEY': 'sk'})['ROCKETRIDE_OPENAI_KEY'] == 'sk'


def test_the_default_environment_is_the_process_s(monkeypatch):
    monkeypatch.setenv('OPENAI_API_KEY', 'sk-provider')
    monkeypatch.setenv('PYTHONIOENCODING', 'utf-8')
    env = child_environment()
    assert 'OPENAI_API_KEY' not in env and env['PYTHONIOENCODING'] == 'utf-8'


# ==== The node's own setting =====================================================


def test_the_nodes_setting_is_applied_last_and_wins():
    env = child_environment({'AWS_PROFILE': 'mcp', 'PATH': '/opt/mcp/bin', 'PYTHONUNBUFFERED': '0'}, ENGINE)
    assert env['AWS_PROFILE'] == 'mcp'
    assert env['PATH'] == '/opt/mcp/bin'
    assert env['PYTHONUNBUFFERED'] == '0'
    assert 'AWS_SECRET_ACCESS_KEY' not in env


def test_on_windows_the_nodes_setting_replaces_an_inherited_name_of_any_case(monkeypatch):
    monkeypatch.setattr(child_environment_module, '_NAMES_IGNORE_CASE', True)
    env = child_environment({'Path': r'C:\mcp\bin'}, {'PATH': r'C:\Windows', 'HOME': r'C:\Users\engine'})
    assert env == {'Path': r'C:\mcp\bin', 'HOME': r'C:\Users\engine', 'PYTHONUNBUFFERED': '1'}


def test_on_posix_names_of_different_case_stay_two_variables(monkeypatch):
    monkeypatch.setattr(child_environment_module, '_NAMES_IGNORE_CASE', False)
    env = child_environment({'Path': '/opt/mcp/bin'}, {'PATH': '/usr/bin'})
    assert env == {'PATH': '/usr/bin', 'Path': '/opt/mcp/bin', 'PYTHONUNBUFFERED': '1'}


def test_the_nodes_values_pass_as_text():
    assert child_environment({'PORT': 8080}, {})['PORT'] == '8080'


def test_the_callers_mappings_are_not_changed():
    extra = {'TOKEN': 'abc'}
    environ = dict(ENGINE)
    child_environment(extra, environ)
    assert extra == {'TOKEN': 'abc'} and environ == ENGINE
