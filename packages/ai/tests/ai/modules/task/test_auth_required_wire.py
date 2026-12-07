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

"""A run refused for credentials points at where they are chosen (R104-R5).

``TASK_AUTH_REQUIRED`` carries, beside ``code`` and ``missing``, the agent's
``pipelineKey`` and, on a host with a public origin (``RR_APP_URL``, SaaS
only), ``authUrl``: the cloud's Settings at that agent's Agent Connections
page, through the shell's ``settings`` deep link. OSS and desktop engines
send the refusal without a URL. No other code carries either field.
"""

from __future__ import annotations

from urllib.parse import parse_qs, urlsplit

from ai.modules.task.task_conn import TaskConn
from ai.modules.task.types import TaskError, connections_url

APP_URL = 'https://app.example.com'
MISSING = [{'node': 'qdrant_1', 'type': 'qdrant', 'reason': 'no connection chosen'}]


def _refusal(**fields) -> TaskError:
    """A ``TASK_AUTH_REQUIRED`` as the run's credential resolution raises it."""
    return TaskError(
        TaskError.AUTH_REQUIRED, 'The pipeline needs a credential for "qdrant_1"', missing=MISSING, **fields
    )


def _query(url: str) -> dict:
    """The decoded query of a URL, one value per key."""
    return {key: values[0] for key, values in parse_qs(urlsplit(url).query).items()}


def test_with_a_public_origin_the_refusal_points_at_the_agents_page(monkeypatch):
    """``authUrl`` opens Rocket Builder with Settings at the agent's section, its key escaped once more for the URL."""
    monkeypatch.setenv('RR_APP_URL', APP_URL + '/')

    refusal = _refusal(pipelineKey='dev:docBrain')

    expected = f'{APP_URL}/?appid=rocketride.pipeBuilder&settings=agent-connections%3Aagent%3Adev%253AdocBrain'
    assert refusal.authUrl == expected
    # What the shell reads back: the section id agentConnectionsSection('dev:docBrain') builds
    query = _query(refusal.authUrl)
    assert query == {'appid': 'rocketride.pipeBuilder', 'settings': 'agent-connections:agent:dev%3AdocBrain'}
    assert refusal.wire_fields() == {'missing': MISSING, 'pipelineKey': 'dev:docBrain', 'authUrl': refusal.authUrl}


def test_without_a_public_origin_the_refusal_carries_no_url(monkeypatch):
    """OSS and desktop: ``missing`` and ``pipelineKey`` only, so a client opens its own Settings."""
    monkeypatch.delenv('RR_APP_URL', raising=False)

    refusal = _refusal(pipelineKey='dev:docBrain')

    assert not hasattr(refusal, 'authUrl')
    assert refusal.wire_fields() == {'missing': MISSING, 'pipelineKey': 'dev:docBrain'}
    assert connections_url('dev:docBrain') is None


def test_a_refusal_without_a_pipeline_key_points_at_the_agents_list(monkeypatch):
    """No key to open: the link lands on the group's Agents page, and no ``pipelineKey`` rides."""
    monkeypatch.setenv('RR_APP_URL', APP_URL)

    refusal = _refusal()

    assert _query(refusal.authUrl)['settings'] == 'agent-connections:agents'
    assert 'pipelineKey' not in refusal.wire_fields()


def test_a_key_is_escaped_as_the_ui_escapes_it(monkeypatch):
    """Every character ``encodeURIComponent`` leaves alone stays, every other is escaped, so the section ids match."""
    monkeypatch.setenv('RR_APP_URL', APP_URL)

    section = _query(connections_url("app:acme.docs/p_1-x.y!~*'() z"))['settings']

    assert section == "agent-connections:agent:app%3Aacme.docs%2Fp_1-x.y!~*'()%20z"


def test_a_url_the_raise_names_is_kept(monkeypatch):
    """A raise that names its own ``authUrl`` is not overwritten by the derived one."""
    monkeypatch.setenv('RR_APP_URL', APP_URL)

    assert _refusal(pipelineKey='k', authUrl='https://elsewhere.example/x').authUrl == 'https://elsewhere.example/x'


def test_no_other_code_carries_the_url(monkeypatch):
    """Only the credential refusal points at Agent Connections."""
    monkeypatch.setenv('RR_APP_URL', APP_URL)

    error = TaskError(TaskError.ENV_CHANGED, 'other values', names=['ROCKETRIDE_A'], pipelineKey='k')

    assert not hasattr(error, 'authUrl')
    assert error.wire_fields() == {'names': ['ROCKETRIDE_A']}


def test_the_error_packet_carries_the_fields(monkeypatch):
    """Through the connection's packet builder, as a client receives it."""
    monkeypatch.setenv('RR_APP_URL', APP_URL)
    conn = TaskConn.__new__(TaskConn)

    packet = conn.build_exception({'seq': 7, 'command': 'execute'}, _refusal(pipelineKey='acme.docBrain'))

    assert packet['success'] is False and packet['code'] == TaskError.AUTH_REQUIRED
    assert packet['missing'] == MISSING and packet['pipelineKey'] == 'acme.docBrain'
    assert _query(packet['authUrl'])['settings'] == 'agent-connections:agent:acme.docBrain'


def test_an_invalid_argument_names_its_field_on_the_wire_never_a_value():
    # R307: a form shows the refusal at the argument it names (a taken name, the scopes given)
    conn = TaskConn.__new__(TaskConn)
    refused = TaskError(TaskError.INVALID_ARGUMENT, 'The keyring does not keep the name given', field='name')

    packet = conn.build_exception({'seq': 3, 'command': 'rrext_credentials'}, refused)

    assert packet['code'] == TaskError.INVALID_ARGUMENT and packet['field'] == 'name'
    # one with no field carries none; another code's field stays on the exception
    assert 'field' not in conn.build_exception({'seq': 4}, TaskError(TaskError.INVALID_ARGUMENT, 'bad'))
    assert 'field' not in conn.build_exception({'seq': 5}, TaskError(TaskError.SOURCE_REQUIRED, 'x', field='y'))
