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
failure without matching the English message; a ``TASK_AUTH_REQUIRED``
refusal's ``missing`` nodes and ``authUrl`` likewise.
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


def test_exception_reads_no_names_from_the_packet():
    """A ``names`` list in a packet stays in ``dap_result`` only: the exception has no field for it."""
    from rocketride.core.exceptions import CommandException

    e = CommandException({'message': 'refused', 'code': 'TASK_STOPPED', 'names': ['ROCKETRIDE_A']})

    assert not hasattr(e, 'names')
    assert e.dap_result['names'] == ['ROCKETRIDE_A']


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
    import copy
    import pickle

    from rocketride.core.exceptions import CommandException

    refusal = CommandException({'message': 'acme.echo is not published to you', 'code': 'NODE_NOT_ENTITLED'})
    for e in (pickle.loads(pickle.dumps(refusal)), copy.copy(refusal)):
        assert type(e) is CommandException
        assert e.code == 'NODE_NOT_ENTITLED' and str(e) == 'acme.echo is not published to you'


AUTH_URL = 'https://app.example.com/?appid=rocketride.pipeBuilder&settings=agent-connections%3Aagents'
MISSING = [
    {
        'node': 'qdrant_1',
        'title': 'Product docs',
        'type': 'qdrant',
        'label': 'Qdrant',
        'reason': 'no_connection_name',
        'text': 'names no connection',
    },
    {
        'node': 'qdrant_2',
        'title': 'Qdrant',
        'type': 'qdrant',
        'label': 'Qdrant',
        'name': 'Vectors',
        'reason': 'not_allowed',
        'level': 'user',
        'scopes': [{'field': 'collection', 'value': 'docs'}],
        'credentialId': 'row-1',
        # The node's own sentence, carried through as the server sent it
        'text': 'Vectors (yours) does not allow docs',
    },
]


def _auth_refusal(**extra):
    """A ``TASK_AUTH_REQUIRED`` packet as the server sends it."""
    return {
        'success': False,
        'message': 'The pipeline cannot start',
        'code': 'TASK_AUTH_REQUIRED',
        'missing': MISSING,
        **extra,
    }


def test_exception_exposes_the_credential_refusal():
    """``missing`` and ``authUrl``: the names the TypeScript SDK reads."""
    from rocketride.core.exceptions import CommandException

    e = CommandException(_auth_refusal(authUrl=AUTH_URL))

    assert e.missing == tuple(MISSING)
    assert e.authUrl == AUTH_URL


def test_each_refused_node_carries_the_title_a_person_gave_it():
    """A screen names the node as its person does ("Product docs"), not by its id ("qdrant_1")."""
    from rocketride.core.exceptions import CommandException

    e = CommandException(_auth_refusal())

    assert [(entry['node'], entry['title']) for entry in e.missing] == [
        ('qdrant_1', 'Product docs'),
        ('qdrant_2', 'Qdrant'),
    ]


def test_the_credential_refusal_fields_default_to_empty():
    """Any other failure, or a server with no public origin: no nodes, no page."""
    e = DAPException({'message': 'boom'})

    assert e.missing == () and e.authUrl is None
    assert DAPException({'message': 'boom', 'missing': 'qdrant_1', 'authUrl': 7}).missing == ()


def test_a_refusal_no_node_is_to_blame_for_carries_its_reason_beside_an_empty_missing():
    """A departed publisher's personal schedule: ``reason`` ``publisher_left``, no ``missing`` entry; none otherwise."""
    from rocketride.core.exceptions import CommandException

    e = CommandException({**_auth_refusal(), 'missing': [], 'reason': 'publisher_left'})

    assert (getattr(e, 'reason', None), e.missing) == ('publisher_left', ())
    assert getattr(CommandException(_auth_refusal()), 'reason', 'absent') is None
    assert getattr(DAPException({'message': 'boom', 'reason': 7}), 'reason', 'absent') is None
    assert getattr(DAPException({'message': 'boom', 'reason': ''}), 'reason', 'absent') is None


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


def test_the_settings_section_an_auth_url_opens_is_the_servers():
    """The landing, exactly as the server writes it (``CONNECTIONS_LANDING_SECTION``)."""
    from rocketride.core import CONNECTIONS_LANDING_SECTION

    assert CONNECTIONS_LANDING_SECTION == 'agent-connections:agents'


def test_only_well_formed_missing_entries_are_kept_with_their_declared_fields():
    e = DAPException(
        {
            'message': 'refused',
            'missing': [
                {'node': 'a', 'type': 'qdrant', 'label': 'Qdrant', 'reason': 'no_connection_name', 'text': 't', 'x': 1},
                {'node': 'b', 'type': 'qdrant', 'label': 'Qdrant', 'reason': 'no_connection_name'},
                None,
                'c',
                {
                    'node': 'd',
                    'type': 'qdrant',
                    'label': 'Qdrant',
                    'name': 'Vectors',
                    'reason': 'not_allowed',
                    'level': 'org',
                    'scopes': [{'field': 'collection', 'value': 'x'}, 'x', 2],
                    'credentialId': 5,
                    'text': 'u',
                },
            ],
        }
    )

    # An entry without its sentence (text) is dropped; a field that is not its type is left out
    assert e.missing == (
        {'node': 'a', 'type': 'qdrant', 'label': 'Qdrant', 'reason': 'no_connection_name', 'text': 't'},
        {
            'node': 'd',
            'type': 'qdrant',
            'label': 'Qdrant',
            'name': 'Vectors',
            'reason': 'not_allowed',
            'level': 'org',
            'scopes': [{'field': 'collection', 'value': 'x'}],
            'text': 'u',
        },
    )


async def test_a_use_refused_for_credentials_carries_the_nodes_and_the_page():
    from rocketride import RocketRideClient
    from rocketride.core.exceptions import CommandException

    client = RocketRideClient(uri='http://localhost:1', auth='key')

    async def request(message, timeout=None):
        return _auth_refusal(authUrl=AUTH_URL)

    client.request = request
    try:
        await client.use(pipeline={'schema': 2, 'project_id': 'docBrain', 'source': 'webhook_1', 'components': []})
    except CommandException as e:
        assert e.code == 'TASK_AUTH_REQUIRED'
        assert e.missing == tuple(MISSING)
        assert e.authUrl == AUTH_URL
    else:
        raise AssertionError('use() did not raise')


async def test_a_validation_refused_for_credentials_keeps_the_nodes():
    from rocketride import RocketRideClient
    from rocketride.core.exceptions import CommandException

    client = RocketRideClient(uri='http://localhost:1', auth='key')

    async def request(message, timeout=None):
        return _auth_refusal()

    client.request = request
    try:
        await client.validate({'schema': 2, 'components': []})
    except CommandException as e:
        assert e.missing == tuple(MISSING)
        # A server with no public origin sends no page
        assert e.authUrl is None
    else:
        raise AssertionError('validate() did not raise')


def test_the_credential_refusal_crosses_a_process_boundary():
    import pickle

    from rocketride.core.exceptions import CommandException

    e = pickle.loads(pickle.dumps(CommandException(_auth_refusal(authUrl=AUTH_URL))))
    assert e.missing == tuple(MISSING) and e.authUrl == AUTH_URL
    left = pickle.loads(pickle.dumps(CommandException({**_auth_refusal(), 'missing': [], 'reason': 'publisher_left'})))
    assert getattr(left, 'reason', None) == 'publisher_left'


#: Two refused parameters as the server names them: the public name, and why in words that never quote the value.
REJECTIONS = [
    {'name': 'linkValidity', 'reason': '"linkValidity" must be one of [300, 900, 3600]'},
    {'name': 'zzbad', 'reason': 'not a parameter of this pipeline'},
]


def _param_refusal(**extra):
    """A ``TASK_PARAM_REJECTED`` packet as the server sends it."""
    return {
        'success': False,
        'message': "params rejected on 'acme.return_media.webhook_1' (your sent pipeline on @me): linkValidity, zzbad",
        'code': 'TASK_PARAM_REJECTED',
        'errors': REJECTIONS,
        **extra,
    }


def test_a_parameter_refusal_carries_each_reason_by_public_name():
    """``errors``: the name the TypeScript SDK reads, one entry per refused parameter, malformed ones left out."""
    e = PipeException(_param_refusal())

    assert getattr(e, 'errors', None) == tuple(REJECTIONS)
    noisy = PipeException(_param_refusal(errors=[*REJECTIONS, {'name': 'x'}, {'name': 7, 'reason': 'r'}, 'y', None]))
    assert getattr(noisy, 'errors', None) == tuple(REJECTIONS)


def test_only_a_parameter_refusal_reads_its_errors():
    """Another packet's ``errors`` (a validation's ``{id, message}``) is not a parameter refusal; none, or not a list, is empty."""
    validation = {'message': 'invalid', 'code': 'NODE_NOT_ENTITLED', 'errors': [{'name': 'x', 'reason': 'y'}]}

    assert getattr(DAPException(validation), 'errors', None) == ()
    assert getattr(DAPException({'message': 'boom'}), 'errors', None) == ()
    assert getattr(PipeException(_param_refusal(errors='linkValidity')), 'errors', None) == ()


async def test_a_pipe_refused_for_its_params_tells_the_caller_why():
    """The open's refusal reaches the caller with every reason, as ``client.pipe(...).open()`` raises it."""
    from rocketride import RocketRideClient

    client = RocketRideClient(uri='http://localhost:1', auth='key')

    async def request(message, timeout=None):
        return _param_refusal()

    client.request = request
    pipe = await client.pipe('tk', params={'linkValidity': 7200, 'zzbad': 1})
    try:
        await pipe.open()
    except PipeException as e:
        assert e.code == 'TASK_PARAM_REJECTED'
        assert getattr(e, 'errors', None) == tuple(REJECTIONS)
    else:
        raise AssertionError('open() did not raise')


async def test_the_cli_prints_each_refused_parameter_with_its_reason(capsys):
    """Beneath the error, one line per refused parameter; a refusal of the params as a whole prints its reason alone."""
    import argparse
    import importlib

    cli_common = importlib.import_module('rocketride.cli.utils.common')
    refused = PipeException(_param_refusal(errors=[*REJECTIONS, {'name': '', 'reason': 'params is not a mapping'}]))

    async def action(out):
        raise refused

    code = await cli_common.run_cli_command(argparse.Namespace(json=None, uri=None), action)
    assert code == 1
    assert capsys.readouterr().err.splitlines() == [
        f'Error: {refused}',
        '  linkValidity: "linkValidity" must be one of [300, 900, 3600]',
        '  zzbad: not a parameter of this pipeline',
        '  params is not a mapping',
    ]


def test_an_empty_or_null_message_keeps_the_default_text(monkeypatch):
    """DAPException and get_web_response fall back to their default text when the message is empty or null."""
    import sys

    assert str(DAPException({'message': None, 'command': 'x'})) == 'Unknown DAP error'
    assert str(DAPException({'message': '', 'command': 'x'})) == 'Unknown DAP error'

    monkeypatch.setitem(sys.modules, 'ai.web', None)
    assert _Base().get_web_response({'success': False, 'message': ''})['message'] == 'Unknown error'


def test_command_exception_is_exported_from_the_package():
    from rocketride import CommandException
    from rocketride.core.exceptions import CommandException as Defined

    assert CommandException is Defined


async def test_refused_store_reads_keep_the_code():
    from rocketride.core.exceptions import CommandException

    client = _refusing_client(code='STORE_DENIED', message='denied')
    for read in (lambda: client.fs_read('h1'), lambda: client.fs_read_many(['a.txt'])):
        try:
            await read()
        except CommandException as e:
            assert e.code == 'STORE_DENIED' and str(e) == 'denied'
        else:
            raise AssertionError('the read did not raise')


def test_a_refused_store_command_keeps_the_code():
    from rocketride.core.exceptions import CommandException

    try:
        _refusing_client()._check_response({'success': False, 'message': 'denied', 'code': 'STORE_DENIED'})
    except CommandException as e:
        assert e.code == 'STORE_DENIED' and str(e) == 'denied'
    else:
        raise AssertionError('_check_response did not raise')


async def test_a_refused_server_info_probe_keeps_the_code(monkeypatch):
    from rocketride import RocketRideClient
    from rocketride.core.exceptions import CommandException

    async def request(self, message_, timeout=None):
        return {'success': False, 'message': 'probe refused', 'code': 'PROBE_DENIED'}

    async def noop(self, *a, **k):
        return None

    monkeypatch.setattr(RocketRideClient, 'connect', noop)
    monkeypatch.setattr(RocketRideClient, 'disconnect', noop)
    monkeypatch.setattr(RocketRideClient, 'request', request)
    try:
        await RocketRideClient.get_server_info('http://localhost:1')
    except CommandException as e:
        assert e.code == 'PROBE_DENIED' and str(e) == 'probe refused'
    else:
        raise AssertionError('get_server_info() did not raise')
