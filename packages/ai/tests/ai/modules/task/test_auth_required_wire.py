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

"""A run refused for credentials points at where connections are made.

``TASK_AUTH_REQUIRED`` carries, beside ``code`` and ``missing``, a ``reason``
when it has no entry (``publisher_left``) and, on a host with a public origin
(``RR_APP_URL``, SaaS only), ``authUrl``: the cloud's Settings at the Agent
Connections page, through the shell's ``settings`` deep link. OSS and desktop
engines send the refusal without a URL. No other code carries either field.
"""

from __future__ import annotations

from urllib.parse import parse_qs, urlsplit

from ai.modules.task.task_conn import TaskConn
from ai.modules.task.types import TaskError, connections_url

APP_URL = 'https://app.example.com'
MISSING = [
    {
        'node': 'qdrant_1',
        'type': 'qdrant',
        'label': 'Qdrant',
        'name': 'Docs',
        'reason': 'name_not_found',
        'text': 'no Qdrant connection called "Docs" is available to you',
    }
]


def _refusal(**fields) -> TaskError:
    """A ``TASK_AUTH_REQUIRED`` as the run's credential resolution raises it."""
    return TaskError(
        TaskError.AUTH_REQUIRED, 'The pipeline needs a credential for "qdrant_1"', missing=MISSING, **fields
    )


def _query(url: str) -> dict:
    """The decoded query of a URL, one value per key."""
    return {key: values[0] for key, values in parse_qs(urlsplit(url).query).items()}


def test_with_a_public_origin_the_refusal_points_at_the_agent_connections_page(monkeypatch):
    """``authUrl`` opens Rocket Builder with Settings at Agent Connections, as a whole: no agent is named."""
    monkeypatch.setenv('RR_APP_URL', APP_URL + '/')

    refusal = _refusal()

    assert refusal.authUrl == f'{APP_URL}/?appid=rocketride.pipeBuilder&settings=agent-connections%3Aagents'
    assert _query(refusal.authUrl) == {'appid': 'rocketride.pipeBuilder', 'settings': 'agent-connections:agents'}
    assert refusal.wire_fields() == {'missing': MISSING, 'authUrl': refusal.authUrl}


def test_without_a_public_origin_the_refusal_carries_no_url(monkeypatch):
    """OSS and desktop: ``missing`` only, so a client opens its own Settings."""
    monkeypatch.delenv('RR_APP_URL', raising=False)

    refusal = _refusal()

    assert not hasattr(refusal, 'authUrl')
    assert refusal.wire_fields() == {'missing': MISSING}
    assert connections_url() is None


def test_a_departed_publishers_refusal_carries_its_reason_and_no_entry(monkeypatch):
    """A personal publication's unattended run whose publisher left: ``reason`` beside an empty ``missing``."""
    monkeypatch.delenv('RR_APP_URL', raising=False)

    refusal = TaskError(TaskError.AUTH_REQUIRED, 'The publisher left', reason='publisher_left', missing=[])

    assert refusal.wire_fields() == {'missing': [], 'reason': 'publisher_left'}


def test_a_url_the_raise_names_is_kept(monkeypatch):
    """A raise that names its own ``authUrl`` is not overwritten by the derived one."""
    monkeypatch.setenv('RR_APP_URL', APP_URL)

    assert _refusal(authUrl='https://elsewhere.example/x').authUrl == 'https://elsewhere.example/x'


def test_no_other_code_carries_the_url(monkeypatch):
    """Only the credential refusal points at Agent Connections, and only it carries a reason on the wire."""
    monkeypatch.setenv('RR_APP_URL', APP_URL)

    error = TaskError(TaskError.INVALID_ARGUMENT, 'bad pipeline', field='pipeline', reason='publisher_left')

    assert not hasattr(error, 'authUrl')
    assert error.wire_fields() == {'field': 'pipeline'}


def test_the_error_packet_carries_the_fields(monkeypatch):
    """Through the connection's packet builder, as a client receives it."""
    monkeypatch.setenv('RR_APP_URL', APP_URL)
    conn = TaskConn.__new__(TaskConn)
    conn._continuum_monitors = set()

    packet = conn.build_exception({'seq': 7, 'command': 'execute'}, _refusal())

    assert packet['success'] is False and packet['code'] == TaskError.AUTH_REQUIRED
    assert packet['missing'] == MISSING and 'pipelineKey' not in packet
    assert _query(packet['authUrl'])['settings'] == 'agent-connections:agents'


def test_an_invalid_argument_names_its_field_on_the_wire_never_a_value():
    # R307: a form shows the refusal at the argument it names (a taken name, the scopes given)
    conn = TaskConn.__new__(TaskConn)
    conn._continuum_monitors = set()
    refused = TaskError(TaskError.INVALID_ARGUMENT, 'The keyring does not keep the name given', field='name')

    packet = conn.build_exception({'seq': 3, 'command': 'rrext_credentials'}, refused)

    assert packet['code'] == TaskError.INVALID_ARGUMENT and packet['field'] == 'name'
    # one with no field carries none; another code's field stays on the exception
    assert 'field' not in conn.build_exception({'seq': 4}, TaskError(TaskError.INVALID_ARGUMENT, 'bad'))
    assert 'field' not in conn.build_exception({'seq': 5}, TaskError(TaskError.SOURCE_REQUIRED, 'x', field='y'))
