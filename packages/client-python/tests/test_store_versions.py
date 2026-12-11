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

"""
Versioned JSON reads and conditional writes in the Python SDK, on the wire (no server).

``fs_read_json_versioned`` asks ``fs_get_json`` for the version and returns
it; ``fs_write_json`` / ``fs_write_json_versioned`` send ``ifVersion`` only
when one is given (None meaning "must be absent"); ``fs_delete`` sends it
only when given; a refusal raises the SDK's CommandException carrying
``STORE_VERSION_MISMATCH``; and an answer from a server that predates
versions (no ``version`` key) reads as no version.
"""

import asyncio

import pytest

from rocketride import ANY_VERSION, JsonWrite, RocketRideClient, VersionedJson
from rocketride.core.exceptions import CommandException


def _client(*answers):
    """A client whose requests are recorded and answered in turn, with no transport."""
    client = RocketRideClient(uri='http://localhost:1', auth='key')
    client.sent = []
    queue = list(answers)

    async def request(message, timeout=None):
        client.sent.append(message['arguments'])
        return queue.pop(0)

    client.request = request
    return client


def _ok(body):
    """A successful answer carrying ``body``."""
    return {'success': True, 'body': body}


def test_a_versioned_read_asks_for_the_version_and_passes_it_through():
    client = _client(_ok({'value': {'rev': 'r1'}, 'version': '"0x8D"'}))

    read = asyncio.run(client.fs_read_json_versioned('.staging/app/manifest.json'))

    assert read == VersionedJson({'rev': 'r1'}, '"0x8D"', True)
    value, version, versioned = read
    assert (value, version, versioned) == ({'rev': 'r1'}, '"0x8D"', True), 'unpacks as a tuple'
    assert client.sent == [{'subcommand': 'fs_get_json', 'path': '.staging/app/manifest.json', 'withVersion': True}]


def test_a_server_that_predates_versions_reads_as_no_version():
    client = _client(_ok({'value': {'rev': 'r1'}}), _ok({'bytesWritten': 12}))

    assert asyncio.run(client.fs_read_json_versioned('a.json')) == VersionedJson({'rev': 'r1'}, None, False)
    assert asyncio.run(client.fs_write_json_versioned('a.json', {}, if_version='v1')) == JsonWrite(None, False)


def test_a_null_version_from_a_server_with_versions_is_not_a_server_without_them():
    """The KEY carries the capability: a create whose bytes could not be read back answers null, never 'no versions'."""
    client = _client(_ok({'bytesWritten': 2, 'version': None}), _ok({'value': {}, 'version': None}))

    assert asyncio.run(client.fs_write_json_versioned('a.json', {}, if_version=None)) == JsonWrite(None, True)
    assert asyncio.run(client.fs_read_json_versioned('a.json')) == VersionedJson({}, None, True)


def test_a_write_sends_if_version_only_when_given():
    client = _client(*[_ok({'bytesWritten': 2, 'version': None})] * 2, *[_ok({'bytesWritten': 2, 'version': 'v2'})] * 2)

    asyncio.run(client.fs_write_json('a.json', {}))
    assert asyncio.run(client.fs_write_json_versioned('a.json', {})) == JsonWrite(None, True)
    assert asyncio.run(client.fs_write_json_versioned('a.json', {}, if_version='v1')) == JsonWrite('v2', True)
    assert asyncio.run(client.fs_write_json('a.json', {}, if_version=None)) is None

    assert client.sent == [
        {'subcommand': 'fs_put_json', 'path': 'a.json', 'value': {}},
        {'subcommand': 'fs_put_json', 'path': 'a.json', 'value': {}},
        {'subcommand': 'fs_put_json', 'path': 'a.json', 'value': {}, 'ifVersion': 'v1'},
        {'subcommand': 'fs_put_json', 'path': 'a.json', 'value': {}, 'ifVersion': None},
    ]


def test_a_delete_sends_if_version_only_when_given():
    client = _client(_ok({}), _ok({}))

    asyncio.run(client.fs_delete('a.json'))
    asyncio.run(client.fs_delete('a.json', if_version='v1'))

    assert client.sent == [
        {'subcommand': 'fs_delete', 'path': 'a.json'},
        {'subcommand': 'fs_delete', 'path': 'a.json', 'ifVersion': 'v1'},
    ]


def test_a_delete_refuses_none_which_for_a_write_means_must_be_absent():
    """One meaning per value: left out is unconditional for both calls; None means 'must be absent' for a write only."""
    client = _client()

    with pytest.raises(ValueError, match='leave it out for an unconditional delete'):
        asyncio.run(client.fs_delete('a.json', if_version=None))
    assert client.sent == [], 'nothing sent'
    assert repr(ANY_VERSION) == 'ANY_VERSION'


@pytest.mark.parametrize(
    'send',
    [
        lambda c: c.fs_write_json('a.json', {}, if_version='v1'),
        lambda c: c.fs_write_json_versioned('a.json', {}, if_version=None),
        lambda c: c.fs_delete('a.json', if_version='v1'),
    ],
)
def test_a_version_mismatch_raises_the_command_exception_with_its_code(send):
    refused = {
        'success': False,
        'message': 'a.json was not written: it changed since it was read',
        'code': 'STORE_VERSION_MISMATCH',
    }
    client = _client(refused)

    with pytest.raises(CommandException) as raised:
        asyncio.run(send(client))
    assert raised.value.code == 'STORE_VERSION_MISMATCH'


def test_cprofile_report_tree_sends_only_the_options_the_caller_set():
    client = _client(_ok({}), _ok({}))
    asyncio.run(client.cprofile_report_tree())
    asyncio.run(client.cprofile_report_tree(max_depth=0, min_pct=0, include_system=False))
    assert client.sent == [{}, {'max_depth': 0, 'min_pct': 0, 'include_system': False}]
