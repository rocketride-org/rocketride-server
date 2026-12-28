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

The converted LLM schemas refuse a config ``apikey`` and Ollama's refuses a
config ``serverbase``: the chat pipeline carries neither. ``connect_chat_llm``
makes a connection of the caller's own from the env key (Ollama's from the env
host, as its server address), under a name of its own, and the pipeline's LLM
node names it (``"connection": "<name>"``). The TypeScript side is
``tests/chat-pipeline-connection.test.ts``.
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

    def __init__(self, refuse_delete: bool = False) -> None:
        self.calls = []
        self.refuse_delete = refuse_delete

    async def create(self, **params):
        self.calls.append(('create', params))
        return {'id': 'cred-1', 'name': params['name']}

    async def delete(self, credential_id):
        self.calls.append(('delete', credential_id))
        if self.refuse_delete:
            raise RuntimeError('keyring unavailable')


class _Client:
    def __init__(self, refuse_delete: bool = False) -> None:
        self.credentials = _Credentials(refuse_delete)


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
    ],
)
def test_the_key_becomes_a_connection_the_node_names(only, variable, credential_type, node):
    only(variable)
    [plain] = [component for component in get_chat_pipeline()['components'] if component['id'] == node]
    assert 'apikey' not in plain['config']

    client = _Client()
    connection = asyncio.run(connect_chat_llm(client))
    [create] = client.credentials.calls
    assert create[0] == 'create'
    assert (create[1]['type'], create[1]['scope'], create[1]['name'], create[1]['secret_fields']) == (
        credential_type,
        'user',
        connection['name'],
        {'apikey': DUMMY},
    )
    assert 'fields' not in create[1]

    # The node names the connection; nothing else of the pipeline changes
    [llm] = [component for component in get_chat_pipeline(connection)['components'] if component['id'] == node]
    assert llm['config'] == {**plain['config'], 'connection': connection['name']}

    asyncio.run(disconnect_chat_llm(client, connection))
    assert client.credentials.calls[-1] == ('delete', 'cred-1')


def test_the_gemini_key_becomes_a_google_connection_in_its_api_key_mode(only):
    """Gemini's key is a Google connection in its ``apiKey`` mode: the mode stated, the key stored under it."""
    only('ROCKETRIDE_GEMINI_KEY')
    [plain] = [component for component in get_chat_pipeline()['components'] if component['id'] == 'llm_gemini_1']
    assert 'apikey' not in plain['config']

    client = _Client()
    connection = asyncio.run(connect_chat_llm(client))
    [create] = client.credentials.calls
    assert create == (
        'create',
        {
            'type': 'google',
            'scope': 'user',
            'name': connection['name'],
            'secret_fields': {'apiKey.apikey': DUMMY},
            'fields': {'credentialMode': 'apiKey'},
        },
    )

    [llm] = [
        component for component in get_chat_pipeline(connection)['components'] if component['id'] == 'llm_gemini_1'
    ]
    assert llm['config'] == {**plain['config'], 'connection': connection['name']}

    asyncio.run(disconnect_chat_llm(client, connection))
    assert client.credentials.calls[-1] == ('delete', 'cred-1')


def test_the_ollama_host_becomes_a_connection_the_node_names(only):
    """Ollama's server address is its connection's plain field; the connection holds no key."""
    only('ROCKETRIDE_OLLAMA_HOST', 'http://localhost:11434')
    [plain] = [component for component in get_chat_pipeline()['components'] if component['id'] == 'llm_ollama_1']
    assert 'serverbase' not in plain['config']

    client = _Client()
    connection = asyncio.run(connect_chat_llm(client))
    [create] = client.credentials.calls
    assert create == (
        'create',
        {
            'type': 'ollama',
            'scope': 'user',
            'name': connection['name'],
            'secret_fields': {},
            'fields': {'serverbase': 'http://localhost:11434'},
        },
    )

    [llm] = [
        component for component in get_chat_pipeline(connection)['components'] if component['id'] == 'llm_ollama_1'
    ]
    assert llm['config'] == {**plain['config'], 'connection': connection['name']}

    asyncio.run(disconnect_chat_llm(client, connection))
    assert client.credentials.calls[-1] == ('delete', 'cred-1')


def test_a_failed_removal_in_teardown_is_raised(only):
    """Normal teardown never hides a connection left behind."""
    only('ROCKETRIDE_OPENAI_KEY')
    client = _Client(refuse_delete=True)
    connection = asyncio.run(connect_chat_llm(client))
    with pytest.raises(RuntimeError, match='keyring unavailable'):
        asyncio.run(disconnect_chat_llm(client, connection))
