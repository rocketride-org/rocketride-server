# MIT License
#
# Copyright (c) 2026 Aparavi Software AG
#
# Permission is hereby granted, free of charge, to any person obtaining a copy
# of this software and associated documentation files (the "Software"), to deal
# in the Software without restriction, including without limitation the rights
# to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
# copies of the Software, and to permit persons to whom the Software is
# furnished to do so, subject to the following conditions:
#
# The above copyright notice and this permission notice shall be included in all
# copies or substantial portions of the Software.
#
# THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
# IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
# FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
# AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
# LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
# OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
# SOFTWARE.

"""The live chat tests' LLM node runs on a keyring connection, never a config key — no server required.

The converted LLM schemas refuse a config ``apikey``: the chat pipeline
carries none, and ``connect_chat_llm`` makes a connection from the env key
and chooses it for the node (``use``) under the run's ``<developerId>.<project id>`` key. The
TypeScript side is ``tests/chat-pipeline-connection.test.ts``.
"""

import asyncio
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).parent))

from chat_pipeline import connect_chat_llm, disconnect_chat_llm, get_chat_pipeline  # noqa: E402

#: A stand-in key: nothing is sent anywhere
DUMMY = 'sk-test-dummy'  # gitleaks:allow


class _Credentials:
    """Records what ``client.credentials`` was asked."""

    def __init__(self, refuse_use: bool = False, refuse_delete: bool = False) -> None:
        self.calls = []
        self.refuse_use = refuse_use
        self.refuse_delete = refuse_delete

    async def create(self, **params):
        self.calls.append(('create', params))
        return {'id': 'cred-1', 'name': params['name']}

    async def use(self, agent_key, node_id, credential_id):
        self.calls.append(('use', agent_key, node_id, credential_id))
        if self.refuse_use:
            raise RuntimeError('That connection is not yours to use')
        return {'agentKey': agent_key, 'nodeId': node_id, 'choice': credential_id}

    async def delete(self, credential_id):
        self.calls.append(('delete', credential_id))
        if self.refuse_delete:
            raise RuntimeError('keyring unavailable')


class _Client:
    def __init__(self, refuse_use: bool = False, refuse_delete: bool = False) -> None:
        self.credentials = _Credentials(refuse_use, refuse_delete)

    def get_account_info(self):
        # Signed in to an organization whose developer id is acme
        return {'organization': {'developerId': 'acme'}}


@pytest.fixture
def only(monkeypatch):
    """Set exactly one of the provider variables."""

    def set_only(name, value=DUMMY):
        for var in (
            'ROCKETRIDE_OPENAI_KEY',
            'ROCKETRIDE_ANTHROPIC_KEY',
            'ROCKETRIDE_GEMINI_KEY',
            'ROCKETRIDE_OLLAMA_HOST',
        ):
            monkeypatch.delenv(var, raising=False)
        monkeypatch.setenv(name, value)

    return set_only


@pytest.mark.parametrize(
    'variable, credential_type, node',
    [
        ('ROCKETRIDE_OPENAI_KEY', 'openai', 'llm_openai_1'),
        ('ROCKETRIDE_ANTHROPIC_KEY', 'anthropic', 'llm_anthropic_1'),
        ('ROCKETRIDE_GEMINI_KEY', 'gemini', 'llm_gemini_1'),
    ],
)
def test_the_key_becomes_a_connection_chosen_for_the_node(only, variable, credential_type, node):
    only(variable)
    pipeline = get_chat_pipeline()
    [llm] = [component for component in pipeline['components'] if component['id'] == node]
    assert 'apikey' not in llm['config']

    client = _Client()
    connection = asyncio.run(connect_chat_llm(client, 'py-chat-1234'))
    create, use = client.credentials.calls
    assert create[0] == 'create'
    assert (create[1]['type'], create[1]['scope'], create[1]['secret_fields']) == (
        credential_type,
        'user',
        {'apikey': DUMMY},
    )
    assert use == ('use', 'acme.py-chat-1234', node, 'cred-1')

    asyncio.run(disconnect_chat_llm(client, connection))
    assert client.credentials.calls[-1] == ('delete', 'cred-1')


def test_the_choice_is_kept_under_the_run_token_not_the_pipelines_own_project_id(only):
    """The live tests pass use() a token, which the server makes the spec's project_id: the key is <developerId>.<token>.

    The server's half is test_credentials.py's
    test_a_run_with_a_token_override_reads_its_choices_under_its_namespace_and_the_token.
    """
    only('ROCKETRIDE_OPENAI_KEY')
    client = _Client()
    asyncio.run(connect_chat_llm(client, 'py-chat-1234'))
    [use] = [call for call in client.credentials.calls if call[0] == 'use']
    assert use[1] == 'acme.py-chat-1234'
    assert use[1] != f'acme.{get_chat_pipeline()["project_id"]}'


def test_ollama_needs_no_connection(only):
    only('ROCKETRIDE_OLLAMA_HOST', 'http://localhost:11434')
    client = _Client()
    assert asyncio.run(connect_chat_llm(client, 'py-chat-1234')) is None
    asyncio.run(disconnect_chat_llm(client, None))
    assert client.credentials.calls == []


def test_a_connection_that_could_not_be_chosen_is_removed(only):
    """A connection made but never chosen (use failed) goes, and the failure reaches the test."""
    only('ROCKETRIDE_OPENAI_KEY')
    client = _Client(refuse_use=True)
    with pytest.raises(RuntimeError, match='not yours to use'):
        asyncio.run(connect_chat_llm(client, 'py-chat-1234'))
    assert [call[0] for call in client.credentials.calls] == ['create', 'use', 'delete']
    assert client.credentials.calls[-1] == ('delete', 'cred-1')


def test_a_failed_removal_in_teardown_is_raised(only):
    """Normal teardown never hides a connection left behind."""
    only('ROCKETRIDE_OPENAI_KEY')
    client = _Client(refuse_delete=True)
    connection = asyncio.run(connect_chat_llm(client, 'py-chat-1234'))
    with pytest.raises(RuntimeError, match='keyring unavailable'):
        asyncio.run(disconnect_chat_llm(client, connection))


def test_a_failed_rollback_keeps_the_use_error_and_names_the_connection_left(only, capsys):
    """Setup rollback: the use failure is the one raised; the connection left is reported by id, never the key."""
    only('ROCKETRIDE_OPENAI_KEY')
    client = _Client(refuse_use=True, refuse_delete=True)
    with pytest.raises(RuntimeError, match='not yours to use'):
        asyncio.run(connect_chat_llm(client, 'py-chat-1234'))
    reported = capsys.readouterr().err
    assert 'cred-1' in reported and 'delete it by hand' in reported and DUMMY not in reported
