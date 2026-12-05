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
``PYTHONUNBUFFERED=1``, then applies the node's setting last, so it wins.
"""

import pytest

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


def test_the_nodes_values_pass_as_text():
    assert child_environment({'PORT': 8080}, {})['PORT'] == '8080'


def test_the_callers_mappings_are_not_changed():
    extra = {'TOKEN': 'abc'}
    environ = dict(ENGINE)
    child_environment(extra, environ)
    assert extra == {'TOKEN': 'abc'} and environ == ENGINE
