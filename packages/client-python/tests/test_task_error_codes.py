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


"""Task failures carry a machine-readable code (#2097).

``build_exception`` copies an exception's ``code`` onto the DAP error packet,
and ``DAPException`` exposes ``code`` / ``hint`` so a caller classifies a
failure without matching the English message, and ``names`` (the variables a
``TASK_ENV_CHANGED`` refusal lists) so it names them without parsing it; a
``TASK_AUTH_REQUIRED`` refusal's ``missing`` nodes, ``authUrl`` and
``pipelineKey`` likewise.
"""

import inspect
import os

from rocketride.core.dap_base import DAPBase
from rocketride.core.exceptions import DAPException, PipeException


class _Base(DAPBase):
    """DAPBase with the transport left out: only the packet builders are used."""

    def __init__(self):
        self._seq_counter = 0


class _Coded(RuntimeError):
    def __init__(self, code, message):
        super().__init__(message)
        self.code = code


REQUEST = {'seq': 1, 'command': 'rrext_process'}


def test_build_exception_carries_a_code_when_the_error_has_one():
    """A coded exception reaches the wire with its code beside the message."""
    packet = _Base().build_exception(REQUEST, _Coded('TASK_NOT_REGISTERED', 'Your pipeline is not running'))

    assert packet['success'] is False
    assert packet['message'] == 'Your pipeline is not running'
    assert packet['code'] == 'TASK_NOT_REGISTERED'


def test_build_exception_omits_the_code_for_a_plain_exception():
    """A plain exception still produces the packet it produced before."""
    packet = _Base().build_exception(REQUEST, RuntimeError('boom'))

    assert 'code' not in packet
    assert packet['message'] == 'boom'


def test_build_exception_ignores_a_non_string_code():
    """An unrelated attribute named code cannot inject a non-string into the packet."""
    packet = _Base().build_exception(REQUEST, _Coded(42, 'boom'))

    assert 'code' not in packet


def test_build_error_traces_the_line_that_called_it():
    """The trace names the caller's file and line, read from its frame alone."""
    line = inspect.currentframe().f_lineno + 1
    packet = _Base().build_error(REQUEST, 'command not allowed')

    assert packet['trace'] == {'file': os.path.basename(__file__), 'lineno': line}


def test_exception_exposes_code_and_hint():
    """The SDK exception surfaces both fields, and the message stays clean."""
    e = PipeException(
        {'message': 'Your pipeline is not running', 'code': 'TASK_NOT_REGISTERED', 'hint': 'Common causes:\n- ...'}
    )

    assert str(e) == 'Your pipeline is not running'
    assert e.code == 'TASK_NOT_REGISTERED'
    assert e.hint.startswith('Common causes:')


def test_exception_code_and_hint_default_to_none():
    """Neither field is required; both read as None when absent."""
    e = DAPException({'message': 'boom'})

    assert e.code is None
    assert e.hint is None


def test_exception_exposes_the_names_the_packet_lists():
    """``TASK_ENV_CHANGED`` lists the variables beside its code; the exception reads them in order."""
    from rocketride.core.exceptions import CommandException

    e = CommandException(
        {'message': 'other values', 'code': 'TASK_ENV_CHANGED', 'names': ['ROCKETRIDE_TONE', 'ROCKETRIDE_KEY']}
    )

    assert e.names == ('ROCKETRIDE_TONE', 'ROCKETRIDE_KEY')


def test_exception_names_default_to_an_empty_tuple():
    """Absent, not a list, or a list with no strings: the field reads empty, never None."""
    assert DAPException({'message': 'boom'}).names == ()
    assert DAPException({'message': 'boom', 'names': 'ROCKETRIDE_A'}).names == ()
    assert DAPException({'message': 'boom', 'names': ['ROCKETRIDE_A', 7, None]}).names == ('ROCKETRIDE_A',)


async def test_a_refused_command_keeps_the_servers_code():
    """call() raises a CommandException carrying the code, still a RuntimeError."""
    from rocketride import RocketRideClient
    from rocketride.core.exceptions import CommandException

    client = RocketRideClient(uri='http://localhost:1', auth='key')
    refused = {'success': False, 'message': 'acme.echo is not published to you', 'code': 'NODE_NOT_ENTITLED'}

    async def request(message, timeout=None):
        return refused

    client.request = request
    try:
        await client.call('execute', pipeline={})
    except CommandException as e:
        assert isinstance(e, RuntimeError)
        assert e.code == 'NODE_NOT_ENTITLED' and str(e) == 'acme.echo is not published to you'
    else:
        raise AssertionError('call() did not raise')


def _refusing_client(code='NODE_NOT_ENTITLED', message='acme.echo is not published to you'):
    from rocketride import RocketRideClient

    client = RocketRideClient(uri='http://localhost:1', auth='key')
    client.sent = []

    async def request(message_, timeout=None):
        client.sent.append(message_)
        return {'success': False, 'message': message, 'code': code}

    client.request = request
    return client


async def test_a_refused_validation_keeps_the_code():
    from rocketride.core.exceptions import CommandException

    try:
        await _refusing_client().validate({'schema': 2, 'components': []})
    except CommandException as e:
        assert e.code == 'NODE_NOT_ENTITLED'
        assert str(e) == 'Pipeline validation failed: acme.echo is not published to you'
    else:
        raise AssertionError('validate() did not raise')


async def test_a_refused_restart_keeps_the_code():
    from rocketride.core.exceptions import CommandException

    client = _refusing_client()
    try:
        await client.restart(token='tk', project_id='p', source='s', pipeline={})
    except CommandException as e:
        assert e.code == 'NODE_NOT_ENTITLED' and isinstance(e, RuntimeError)
    else:
        raise AssertionError('restart() did not raise')
    assert [m['command'] for m in client.sent] == ['restart']


async def test_a_use_refused_for_other_environment_values_keeps_the_env_changed_code():
    """``TASK_ENV_CHANGED`` reaches the caller as the code, the message naming the variable and the ways out."""
    from rocketride.core.exceptions import CommandException

    message = (
        'Task "acme.docBrain.webhook_1" is already running with other values of ROCKETRIDE_TONE: '
        'restart the task to apply the new ones, or pass useExisting to use it as it runs'
    )
    client = _refusing_client(code='TASK_ENV_CHANGED', message=message)
    try:
        await client.use(pipeline={'schema': 2, 'project_id': 'docBrain', 'source': 'webhook_1', 'components': []})
    except CommandException as e:
        assert e.code == 'TASK_ENV_CHANGED' and isinstance(e, RuntimeError)
        assert 'ROCKETRIDE_TONE' in str(e)
        # A server that predates the list sends none: the field reads empty
        assert e.names == ()
    else:
        raise AssertionError('use() did not raise')
    assert [m['command'] for m in client.sent] == ['execute']


async def test_a_use_refused_for_other_environment_values_carries_the_variable_names():
    """The refusal's ``names`` reach the caller beside its code, so the variables need no parsing."""
    from rocketride import RocketRideClient
    from rocketride.core.exceptions import CommandException

    client = RocketRideClient(uri='http://localhost:1', auth='key')
    refused = {
        'success': False,
        'message': 'Task "acme.docBrain.webhook_1" is already running with other values of ROCKETRIDE_TONE',
        'code': 'TASK_ENV_CHANGED',
        'names': ['ROCKETRIDE_MODEL', 'ROCKETRIDE_TONE'],
    }

    async def request(message, timeout=None):
        return refused

    client.request = request
    try:
        await client.use(pipeline={'schema': 2, 'project_id': 'docBrain', 'source': 'webhook_1', 'components': []})
    except CommandException as e:
        assert e.code == 'TASK_ENV_CHANGED'
        assert e.names == ('ROCKETRIDE_MODEL', 'ROCKETRIDE_TONE')
    else:
        raise AssertionError('use() did not raise')


async def test_a_restart_without_the_control_id_is_refused_before_anything_is_sent():
    """``token`` is optional in the signature (SDK 1.x code still calls) and required to run."""
    for missing in ({}, {'token': None}, {'token': ''}):
        client = _refusing_client()
        try:
            await client.restart(project_id='p', source='s', pipeline={}, **missing)
        except ValueError as e:
            assert 'get_task_token' in str(e)
        else:
            raise AssertionError(f'restart({missing}) did not raise')
        assert client.sent == []


def test_a_refusal_crosses_a_process_boundary():
    import pickle

    from rocketride.core.exceptions import CommandException

    e = pickle.loads(
        pickle.dumps(CommandException({'message': 'acme.echo is not published to you', 'code': 'NODE_NOT_ENTITLED'}))
    )
    assert (
        type(e) is CommandException and e.code == 'NODE_NOT_ENTITLED' and str(e) == 'acme.echo is not published to you'
    )


AUTH_URL = 'https://app.example.com/?appid=rocketride.pipeBuilder&settings=agent-connections%3Aagent%3Adev%253AdocBrain'
MISSING = [
    {'node': 'qdrant_1', 'type': 'qdrant', 'reason': 'no connection chosen'},
    {
        'node': 'qdrant_2',
        'type': 'qdrant',
        'reason': 'needs additional access',
        'scopes': ['docs'],
        'credentialId': 'row-1',
        # The node's own sentence, carried through as the server sent it
        'text': '"qdrant_2" (qdrant: your Qdrant connection chosen for it does not list collection docs; add it to it, '
        'or choose another connection)',
    },
]


def _auth_refusal(**extra):
    """A ``TASK_AUTH_REQUIRED`` packet as the server sends it."""
    return {
        'success': False,
        'message': 'The pipeline needs a credential',
        'code': 'TASK_AUTH_REQUIRED',
        'missing': MISSING,
        **extra,
    }


def test_exception_exposes_the_credential_refusal():
    """``missing``, ``authUrl`` and ``pipelineKey``: the names the TypeScript SDK reads."""
    from rocketride.core.exceptions import CommandException

    e = CommandException(_auth_refusal(authUrl=AUTH_URL, pipelineKey='dev:docBrain'))

    assert e.missing == tuple(MISSING)
    assert e.authUrl == AUTH_URL and e.pipelineKey == 'dev:docBrain'


def test_the_credential_refusal_fields_default_to_empty():
    """Any other failure, or a server with no public origin: no nodes, no page, no agent."""
    e = DAPException({'message': 'boom'})

    assert e.missing == () and e.authUrl is None and e.pipelineKey is None
    assert DAPException({'message': 'boom', 'missing': 'qdrant_1', 'authUrl': 7, 'pipelineKey': ''}).missing == ()


def test_an_invalid_argument_names_its_field():
    """R307: the argument a TASK_INVALID_ARGUMENT names, by its name; none for a packet without one, or not a string."""
    from rocketride.core.exceptions import CommandException

    e = CommandException({'message': 'taken', 'code': 'TASK_INVALID_ARGUMENT', 'field': 'name'})
    assert e.code == 'TASK_INVALID_ARGUMENT' and e.field == 'name'
    assert DAPException({'message': 'boom'}).field is None
    assert DAPException({'message': 'boom', 'field': 7}).field is None
    assert DAPException({'message': 'boom', 'field': ''}).field is None


def test_an_invalid_argument_names_the_argument_that_answers_it():
    """T1: requires names the argument a refusal is met by (secretFields); none when absent, empty or not a string."""
    from rocketride.core.exceptions import CommandException

    packet = {'message': 'moved', 'code': 'TASK_INVALID_ARGUMENT', 'field': 'fields.url', 'requires': 'secretFields'}
    e = CommandException(packet)
    assert (e.field, e.requires) == ('fields.url', 'secretFields')
    assert DAPException({'message': 'boom'}).requires is None
    assert DAPException({'message': 'boom', 'requires': 7}).requires is None
    assert DAPException({'message': 'boom', 'requires': ''}).requires is None
    moved = CommandException({**packet, 'fields': ['fields.url', 'fields.caCertificate', 7, '']})
    assert moved.fields == ['fields.url', 'fields.caCertificate']
    assert DAPException({'message': 'boom'}).fields is None
    assert DAPException({'message': 'boom', 'fields': 'fields.url'}).fields is None


def test_the_settings_sections_an_auth_url_opens_are_the_servers():
    """The landing and an agent's section, exactly as the server writes them (``CONNECTIONS_LANDING_SECTION``, ``connections_url``)."""
    from rocketride.core import CONNECTIONS_LANDING_SECTION, agent_connections_section

    assert CONNECTIONS_LANDING_SECTION == 'agent-connections:agents'
    assert agent_connections_section('dev:docBrain') == 'agent-connections:agent:dev%3AdocBrain'
    assert agent_connections_section('acme.docBrain') == 'agent-connections:agent:acme.docBrain'
    assert (
        agent_connections_section("app:acme.docs/p_1-x.y!~*'() z")
        == "agent-connections:agent:app%3Aacme.docs%2Fp_1-x.y!~*'()%20z"
    )


def test_only_well_formed_missing_entries_are_kept_with_their_declared_fields():
    e = DAPException(
        {
            'message': 'refused',
            'missing': [
                {'node': 'a', 'type': 'qdrant', 'reason': 'r', 'extra': 1},
                {'node': 'b', 'type': 'qdrant'},
                None,
                'c',
                {'node': 'd', 'type': 'qdrant', 'reason': 'r', 'scopes': ['x', 2], 'credentialId': 5},
            ],
        }
    )

    assert e.missing == (
        {'node': 'a', 'type': 'qdrant', 'reason': 'r'},
        {'node': 'd', 'type': 'qdrant', 'reason': 'r', 'scopes': ['x']},
    )


async def test_a_use_refused_for_credentials_carries_the_nodes_the_page_and_the_agent():
    from rocketride import RocketRideClient
    from rocketride.core.exceptions import CommandException

    client = RocketRideClient(uri='http://localhost:1', auth='key')

    async def request(message, timeout=None):
        return _auth_refusal(authUrl=AUTH_URL, pipelineKey='dev:docBrain')

    client.request = request
    try:
        await client.use(pipeline={'schema': 2, 'project_id': 'docBrain', 'source': 'webhook_1', 'components': []})
    except CommandException as e:
        assert e.code == 'TASK_AUTH_REQUIRED'
        assert e.missing == tuple(MISSING)
        assert e.authUrl == AUTH_URL and e.pipelineKey == 'dev:docBrain'
    else:
        raise AssertionError('use() did not raise')


async def test_a_validation_refused_for_credentials_keeps_the_nodes():
    from rocketride import RocketRideClient
    from rocketride.core.exceptions import CommandException

    client = RocketRideClient(uri='http://localhost:1', auth='key')

    async def request(message, timeout=None):
        return _auth_refusal(pipelineKey='dev:p')

    client.request = request
    try:
        await client.validate({'schema': 2, 'components': []})
    except CommandException as e:
        assert e.missing == tuple(MISSING) and e.pipelineKey == 'dev:p'
        # A server with no public origin sends no page
        assert e.authUrl is None
    else:
        raise AssertionError('validate() did not raise')


def test_the_credential_refusal_crosses_a_process_boundary():
    import pickle

    from rocketride.core.exceptions import CommandException

    e = pickle.loads(pickle.dumps(CommandException(_auth_refusal(authUrl=AUTH_URL, pipelineKey='dev:docBrain'))))
    assert e.missing == tuple(MISSING) and e.authUrl == AUTH_URL and e.pipelineKey == 'dev:docBrain'


def test_the_names_cross_a_process_boundary():
    import pickle

    from rocketride.core.exceptions import CommandException

    e = pickle.loads(
        pickle.dumps(CommandException({'message': 'x', 'code': 'TASK_ENV_CHANGED', 'names': ['ROCKETRIDE_A']}))
    )
    assert e.names == ('ROCKETRIDE_A',)


def test_an_empty_or_null_message_keeps_the_default_text(monkeypatch):
    """DAPException and get_web_response fall back to their default text when the message is empty or null."""
    import sys

    assert str(DAPException({'message': None, 'command': 'x'})) == 'Unknown DAP error'
    assert str(DAPException({'message': '', 'command': 'x'})) == 'Unknown DAP error'

    monkeypatch.setitem(sys.modules, 'ai.web', None)
    assert _Base().get_web_response({'success': False, 'message': ''})['message'] == 'Unknown error'
