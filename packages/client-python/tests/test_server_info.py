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

"""``get_server_info``'s ``version``, which the server sends as an object.

``ServerInfoResult`` documents ``version`` as a string, and the TypeScript SDK's
released floors declare it as one, while the engine's probe puts
``rocketlib.getVersion()`` there -- ``{version, hash, stamp}``. So the value was
wrong rather than the type: the string comes out of the object and the object is
kept whole under ``build``.

No server is needed. The probe is driven with the client's own connect, request
and disconnect replaced, which is also the first test this method has had in
either SDK.
"""

from typing import Any, Dict

import pytest

from rocketride import RocketRideClient


@pytest.fixture
def probe(monkeypatch):
    """Answer the probe with one body, however this method asks for it."""

    def answering(body: Any) -> None:
        async def connect(self, *args: Any, **kwargs: Any) -> Dict[str, Any]:
            return {}

        async def request(self, message: Any, timeout: Any = None) -> Dict[str, Any]:
            return {'success': True, 'body': body}

        async def disconnect(self, *args: Any, **kwargs: Any) -> None:
            return None

        monkeypatch.setattr(RocketRideClient, 'connect', connect)
        monkeypatch.setattr(RocketRideClient, 'request', request)
        monkeypatch.setattr(RocketRideClient, 'disconnect', disconnect)
        monkeypatch.setattr(RocketRideClient, 'did_fail', lambda self, response: False)

    return answering


@pytest.mark.asyncio
async def test_the_engine_sends_an_object_so_version_is_its_string_and_build_holds_it(probe):
    """The string the type promises, and the rest of the build beside it."""
    probe(
        {
            'version': {'version': '4.0.1', 'hash': 'abc123', 'stamp': '2026-12-08T12:00:00Z'},
            'capabilities': ['saas'],
        }
    )

    info = await RocketRideClient.get_server_info('http://127.0.0.1:9')

    assert info['version'] == '4.0.1'
    assert isinstance(info['version'], str)
    assert info['build'] == {'version': '4.0.1', 'hash': 'abc123', 'stamp': '2026-12-08T12:00:00Z'}


@pytest.mark.asyncio
async def test_an_older_server_sends_a_plain_string_and_gets_no_build(probe):
    """A server from before the object is left exactly as it answered."""
    probe({'version': '3.9.0', 'capabilities': ['oss']})

    info = await RocketRideClient.get_server_info('http://127.0.0.1:9')

    assert info['version'] == '3.9.0'
    assert 'build' not in info


@pytest.mark.asyncio
async def test_a_probe_with_no_version_is_not_given_one(probe):
    """Absence stays absence.

    Reporting '' would read as "the server answered, with nothing", which is a different thing
    from "the server did not say".
    """
    probe({'capabilities': ['oss']})

    info = await RocketRideClient.get_server_info('http://127.0.0.1:9')

    assert 'version' not in info
    assert 'build' not in info


@pytest.mark.asyncio
async def test_an_object_with_no_version_member_keeps_the_build_and_reports_no_string(probe):
    """The hash and the stamp still identify the build; there is just no string to report."""
    probe({'version': {'hash': 'abc123', 'stamp': '2026-12-08T12:00:00Z'}, 'capabilities': ['oss']})

    info = await RocketRideClient.get_server_info('http://127.0.0.1:9')

    assert 'version' not in info
    assert info['build'] == {'hash': 'abc123', 'stamp': '2026-12-08T12:00:00Z'}


@pytest.mark.asyncio
async def test_the_endpoints_are_still_resolved_against_the_probed_address(probe):
    """The control: the version work goes in front of the endpoint resolution, so this is the
    case that would fail if it had displaced it.
    """
    probe({'version': {'version': '4.0.1', 'hash': 'h', 'stamp': 's'}, 'capabilities': ['oss']})

    info = await RocketRideClient.get_server_info('http://127.0.0.1:9')

    assert isinstance(info['endpoints']['api'], str)
    assert '127.0.0.1:9' in info['endpoints']['ui'], info['endpoints']['ui']
